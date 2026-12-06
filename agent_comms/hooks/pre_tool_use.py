from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node, Parser

WORKER_POLICY = "worker_dispatch_readwrite_bounded"
OPERATOR_MAILBOX_POLICY = "operator_mailbox"

MCP_DENIED_TOOLS = {
    "dispatch_agent",
    "mcp__agent_comms__dispatch_agent",
    "mcp__agent-comms__dispatch_agent",
    "cancel_dispatch",
    "mcp__agent_comms__cancel_dispatch",
    "mcp__agent-comms__cancel_dispatch",
    "register_actor",
    "mcp__agent_comms__register_actor",
    "mcp__agent-comms__register_actor",
    "register_agent",
    "mcp__agent_comms__register_agent",
    "mcp__agent-comms__register_agent",
}

FILE_TOOLS = {"Read", "Edit", "MultiEdit", "Write"}
NETWORK_WRITE_PATTERNS = [
    re.compile(r"\bgh\s+pr\s+create\b"),
    re.compile(r"\bgh\s+release\s+create\b"),
    re.compile(r"\bgit\s+push\b"),
    re.compile(r"\b(curl|http|httpie)\b.*(?:-X|--request)\s+(POST|PUT|PATCH|DELETE)\b", re.IGNORECASE),
    re.compile(r"\b(ssh|scp|sftp|rsync)\b"),
]


def decision(value: str, reason: str = "") -> dict:
    output = {"hookEventName": "PreToolUse", "permissionDecision": value}
    if reason:
        output["permissionDecisionReason"] = reason
    return {"hookSpecificOutput": output}


def deny(reason: str) -> dict:
    return decision("deny", reason)


def allow() -> dict:
    return decision("allow")


def self_check(expected: str | None = None) -> str | None:
    if expected is None:
        expected = os.environ.get("AGENT_COMMS_POLICY_HOOK_SHA256", "")
    expected = expected.strip()
    if not expected:
        return None
    actual = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if actual != expected:
        return "WakePolicy hook fingerprint mismatch"
    return None


def path_from_input(tool_input: dict) -> str | None:
    for key in ("file_path", "path"):
        value = tool_input.get(key)
        if isinstance(value, str):
            return value
    return None


def is_inside_project(path_value: str, project_root: str, base: str | None = None) -> bool:
    """Whether ``path_value`` lies in ``project_root``; a relative path is
    taken from ``base`` (default: the root)."""
    if not project_root:
        return False
    try:
        path = Path(path_value).expanduser()
        if not path.is_absolute():
            path = Path(base or project_root) / path
        path = path.resolve()
        root = Path(project_root).expanduser().resolve()
        return path == root or root in path.parents
    except OSError:
        return False


def bash_command(input_payload: dict) -> str:
    tool_input = input_payload.get("tool_input") or input_payload.get("input") or {}
    if not isinstance(tool_input, dict):
        return ""
    command = tool_input.get("command", "")
    return command if isinstance(command, str) else ""


def blocks_network_write(command: str) -> bool:
    if not command:
        return False
    return any(pattern.search(command) for pattern in NETWORK_WRITE_PATTERNS)


# Only literal command positions are classified. A NUL cannot be part of a
# shell argument, so it can stand for a fragment requiring expansion without
# being mistaken for a literal name (or turning two literal fragments into one).
_DYNAMIC = "\0"
_MAX_SHELL_DEPTH = 16
_RUNTIME_TOOLS = {"launchctl", "systemctl", "supervisorctl"}
_RUNTIME_DENIAL = "runtime control command is forbidden for a worker"
_SERVICE_ACTIONS = {"install", "start", "stop", "uninstall"}
_WRAPPER_OPERANDS = {
    "command": (),
    "env": ("-u", "--unset", "-C", "--chdir"),
    "exec": ("-a",),
    "nohup": (),
    "sudo": ("-u", "--user", "-g", "--group", "-C", "--close-from", "-D", "--chdir",
             "-h", "--host", "-p", "--prompt", "-r", "--role", "-t", "--type"),
    "time": ("-f", "--format", "-o", "--output"),
    "xargs": ("-a", "--arg-file", "-d", "--delimiter", "-E", "-I", "-L", "-n",
              "--max-args", "-P", "--max-procs", "-s", "--max-chars"),
}
_UV_OPERANDS = ("--project", "--directory", "--python", "-p", "--with", "--with-editable",
                "--with-requirements", "--group", "--extra", "--package", "--index", "--config-file", "--env-file")


def _literal(node: Node) -> str:
    """Remove shell quoting from a syntax node without performing expansions."""
    kind = node.type
    if kind in {"command_name", "concatenation", "string"}:
        return "".join(_literal(part) for part in node.named_children)
    if kind not in {"raw_string", "ansi_c_string", "word", "number", "string_content"}:
        return _DYNAMIC
    text = node.text.decode("utf-8")
    if kind == "raw_string":
        return text[1:-1]
    if kind == "ansi_c_string" and "\\" not in text:
        return text[2:-1]
    if kind in {"word", "number", "string_content"}:
        escapes = r'\\(["$`\\\n])' if kind == "string_content" else r"\\(.)"
        return re.sub(escapes, lambda m: "" if m[1] == "\n" else m[1], text, flags=re.DOTALL)
    return _DYNAMIC


def _command_words(node: Node, source: bytes) -> list[str]:
    words = [node.child_by_field_name("name"), *node.children_by_field_name("argument")]
    parent = node.parent
    if parent.type == "redirected_statement" and parent.child_by_field_name("body") == node:
        # The Bash grammar attaches trailing arguments to the redirect. The
        # first destination is the file, subsequent ones are command arguments.
        for redirect in parent.children_by_field_name("redirect"):
            if redirect.type == "file_redirect":
                words.extend(redirect.children_by_field_name("destination")[1:])
    argv = []
    end = 0
    for word in words:
        value = _literal(word)
        if argv and re.fullmatch(rb"(?:\\\n)+", source[end:word.start_byte]):
            argv[-1] += value
        else:
            argv.append(value)
        end = word.end_byte
    return argv


def _options(words: list[str], index: int, takes_value: tuple[str, ...]) -> tuple[int, set[str]]:
    """Return the operand index and flags, excluding option arguments."""
    flags = set()
    while index < len(words):
        option = words[index]
        if option == "--":
            return index + 1, flags
        if option == "-" or not option.startswith("-"):
            break
        flags.add(option.partition("=")[0])
        index += 2 if option in takes_value else 1
    return index, flags


def _agent_control(words: list[str], index: int) -> str | None:
    index, flags = _options(words, index, ("--db", "--d"))
    if flags & {"-h", "--help"} or index >= len(words):
        return None
    if words[index] == "converge":
        return _RUNTIME_DENIAL
    if words[index] == "service":
        index, flags = _options(words, index + 1, ("--human-actor-id",))
        if index < len(words) and not flags & {"-h", "--help"}:
            action = words[index]
            if action in _SERVICE_ACTIONS or _DYNAMIC in action:
                return _RUNTIME_DENIAL
    return None


def _check_invocation(words: list[str], parser: Parser, depth: int) -> str | None:
    index = 0
    while index < len(words):
        name = words[index].rsplit("/", 1)[-1]
        index += 1
        if name in _RUNTIME_TOOLS:
            return _RUNTIME_DENIAL
        if name in _WRAPPER_OPERANDS:
            index, flags = _options(words, index, _WRAPPER_OPERANDS[name])
            if name == "env" and any(flag == "--split-string" or flag.startswith("-S") for flag in flags):
                return "cannot inspect env split-string mode in a worker shell command"
            if name == "command" and any(re.fullmatch(r"-[pvV]*[vV][pvV]*", flag) for flag in flags):
                return None
            if name in {"env", "sudo"}:
                while index < len(words) and re.match(r"[a-zA-Z_][a-zA-Z_0-9]*=", words[index]):
                    index += 1
            continue
        if name in {"uv", "agent-comms-uv"}:
            index, _ = _options(words, index, _UV_OPERANDS)
            if index >= len(words) or words[index] != "run":
                return None
            index, flags = _options(words, index + 1, _UV_OPERANDS)
            if flags & {"-s", "--script", "--gui-script"}:
                return None
            if flags & {"-m", "--module"}:
                if index < len(words) and words[index] == "agent_comms.cli":
                    return _agent_control(words, index + 1)
                return None
            continue
        if name in {"sh", "bash", "zsh", "ksh", "dash"}:
            while index < len(words) and words[index].startswith("-") and words[index] != "--":
                flag = words[index]
                index += 1
                if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", flag) and index < len(words):
                    script = words[index]
                    if _DYNAMIC in script:
                        return "cannot inspect a dynamically constructed shell -c program"
                    return _check_shell(script, parser, depth + 1)
                if flag in {"-o", "-O", "--rcfile", "--init-file"}:
                    index += 1
            return None
        if re.fullmatch(r"python(?:[23](?:\.\d+)?)?", name):
            while index < len(words) and words[index].startswith("-"):
                option = words[index]
                index += 1
                if option.startswith("-m"):
                    module = option[2:]
                    if not module and index < len(words):
                        module = words[index]
                        index += 1
                    return _agent_control(words, index) if module == "agent_comms.cli" else None
                if option in {"-c", "-", "--"} or option.startswith("-c"):
                    return None
                if option in {"-X", "-W"}:
                    index += 1
        if name == "agent-comms":
            return _agent_control(words, index)
        return None
    return None


def _check_shell(command: str, parser: Parser, depth: int) -> str | None:
    if depth > _MAX_SHELL_DEPTH:
        return "worker shell command exceeds the nested shell inspection limit"
    source = command.encode("utf-8")
    if len(source) > 1024 * 1024 or b"\0" in source:
        return "worker shell command exceeds the parser's input limits"
    root = parser.parse(source).root_node
    if root.has_error:
        # An unfinished final quote historically reaches the shell for its own
        # syntax diagnostic. Inspect the completed tree first, including any
        # earlier commands. The original input is never changed or executed.
        for quote in (b"'", b'"'):
            root = parser.parse(source + quote).root_node
            if not root.has_error:
                break
        else:
            return "worker shell command could not be parsed as Bash"
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "command":
            reason = _check_invocation(_command_words(node, source), parser, depth)
            if reason:
                return reason
        pending.extend(node.named_children)
    return None


def runtime_control_problem(command: str) -> str | None:
    # Import inside the checked worker path. main() reports an unavailable
    # parser as a structured hook denial for either runtime.
    from tree_sitter import Language, Parser
    import tree_sitter_bash

    return _check_shell(command, Parser(Language(tree_sitter_bash.language())), 0)


PATCH_FILE_HEADERS = ("*** Add File:", "*** Update File:", "*** Delete File:", "*** Move to:")
# Selects another environment, whose working directory the hook is not told.
PATCH_ENVIRONMENT_HEADER = "*** Environment ID:"


def patch_paths(tool_input: dict) -> list[str] | None:
    """Every path a Codex ``apply_patch`` names (the move source is its
    ``Update File``); None when the patch names none, a header names an
    empty path, or the patch is not text."""
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    found = []
    for line in command.splitlines():
        line = line.strip()
        for header in PATCH_FILE_HEADERS:
            if line.startswith(header):
                found.append(line[len(header):].strip())
    if any(not path for path in found):
        return None
    return found or None


def evaluate(
    input_payload: dict,
    *,
    policy_name: str | None = None,
    project_root: str | None = None,
    expected_sha256: str | None = None,
) -> dict:
    if policy_name is None:
        policy_name = os.environ.get("WAKE_POLICY", "")
    if project_root is None:
        project_root = os.environ.get("AGENT_COMMS_PROJECT_ROOT", "")
    if policy_name not in {WORKER_POLICY, OPERATOR_MAILBOX_POLICY}:
        # Interactive architect sessions are not hook-restricted unless a spawn sets WAKE_POLICY.
        return allow()

    fingerprint_error = self_check(expected_sha256)
    if fingerprint_error:
        return deny(fingerprint_error)

    tool_name = input_payload.get("tool_name") or input_payload.get("toolName") or ""
    tool_input = input_payload.get("tool_input") or input_payload.get("input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}

    if (
        tool_name in MCP_DENIED_TOOLS
        or str(tool_name).endswith("__dispatch_agent")
    ):
        return deny(f"{policy_name} forbids dispatch authority from this session")

    if policy_name != WORKER_POLICY:
        return allow()

    if tool_name in FILE_TOOLS:
        path_value = path_from_input(tool_input)
        if path_value and not is_inside_project(path_value, project_root):
            return deny(f"{WORKER_POLICY} forbids file access outside AGENT_COMMS_PROJECT_ROOT")

    if tool_name == "apply_patch":
        # Codex resolves a relative patch path against the turn's cwd, which
        # the -C a worker starts in can move away from the project root.
        cwd = input_payload.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return deny(f"{WORKER_POLICY} denies an apply_patch from an unknown working directory")
        command = tool_input.get("command")
        if isinstance(command, str) and any(
            line.strip().startswith(PATCH_ENVIRONMENT_HEADER) for line in command.splitlines()
        ):
            return deny(f"{WORKER_POLICY} denies an apply_patch that selects another environment")
        patched = patch_paths(tool_input)
        if patched is None:
            return deny(f"{WORKER_POLICY} denies an apply_patch that names no file")
        if not all(is_inside_project(path, project_root, cwd) for path in patched):
            return deny(f"{WORKER_POLICY} forbids file access outside AGENT_COMMS_PROJECT_ROOT")

    if tool_name == "Bash":
        command = bash_command(input_payload)
        if blocks_network_write(command):
            return deny(f"{WORKER_POLICY} forbids network/external write commands")
        reason = runtime_control_problem(command)
        if reason:
            return deny(reason)

    return allow()


# Codex runs a hook as ``$SHELL -lc <command>`` with its own environment, so a
# Codex worker's hook takes the policy, project root and fingerprint as
# arguments. Codex reports a bare allow as a failed hook and runs the tool,
# so in Codex mode an allowed call prints nothing.
ARGUMENTS = ("--runtime", "--policy", "--project-root", "--sha256")
RUNTIMES = ("claude", "codex")


def parse_arguments(argv: list[str]) -> dict[str, str]:
    if len(argv) % 2:
        raise ValueError("arguments come in --name value pairs")
    values = dict(zip(argv[::2], argv[1::2]))
    unknown = sorted(set(values) - set(ARGUMENTS))
    if unknown or len(values) * 2 != len(argv):
        raise ValueError(f"unknown or repeated argument: {', '.join(unknown) or 'repeated'}")
    if values.get("--runtime", "claude") not in RUNTIMES:
        raise ValueError(f"unknown runtime {values['--runtime']!r}")
    if values.get("--runtime") == "codex":
        # Codex hands the hook no policy env to fall back on.
        missing = [name for name in ARGUMENTS[1:] if name not in values]
        if missing:
            raise ValueError(f"codex mode requires {', '.join(missing)}")
    if "--policy" in values and values["--policy"] not in {WORKER_POLICY, OPERATOR_MAILBOX_POLICY}:
        raise ValueError(f"unknown policy {values['--policy']!r}")
    return values


def main(argv: list[str] | None = None) -> int:
    try:
        arguments = parse_arguments(sys.argv[1:] if argv is None else argv)
        input_payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(input_payload, dict):
            raise ValueError("hook input is not an object")
        result = evaluate(
            input_payload,
            policy_name=arguments.get("--policy"),
            project_root=arguments.get("--project-root"),
            expected_sha256=arguments.get("--sha256"),
        )
        if arguments.get("--runtime") == "codex" and result["hookSpecificOutput"]["permissionDecision"] == "allow":
            return 0
        print(json.dumps(result, sort_keys=True))
    except Exception as exc:
        print(json.dumps(deny(f"WakePolicy hook failed closed: {exc}"), sort_keys=True))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
