import tests.isolation  # noqa: F401  # scratch-home guard; keep above agent_comms imports

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_comms.hooks import pre_tool_use
from agent_comms.policies import OPERATOR_MAILBOX_POLICY, compile_policy
from agent_comms.store import WORKER_DISPATCH_POLICY


class PolicyEnforcementTest(unittest.TestCase):
    def run_hook(self, payload: dict, env: dict[str, str]) -> dict:
        result = subprocess.run(
            [sys.executable, "-m", "agent_comms.hooks.pre_tool_use"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )
        return json.loads(result.stdout)

    def policy_env(self, project_root: str) -> dict[str, str]:
        policy = compile_policy(WORKER_DISPATCH_POLICY)
        env = os.environ.copy()
        env.update(policy.env)
        env["AGENT_COMMS_PROJECT_ROOT"] = project_root
        return env

    def operator_policy_env(self, project_root: str) -> dict[str, str]:
        policy = compile_policy(OPERATOR_MAILBOX_POLICY)
        env = os.environ.copy()
        env.update(policy.env)
        env["AGENT_COMMS_PROJECT_ROOT"] = project_root
        return env

    def assert_denied(self, output: dict) -> None:
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def assert_allowed(self, output: dict) -> None:
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "allow")

    def test_hook_denies_worker_dispatch_tool(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            for tool_name in (
                "mcp__agent_comms__dispatch_agent",
                "mcp__agent-comms__dispatch_agent",
                "mcp__agent_comms__register_actor",
                "mcp__agent-comms__register_actor",
                "mcp__agent_comms__register_agent",
                "mcp__agent-comms__register_agent",
            ):
                with self.subTest(tool_name=tool_name):
                    output = self.run_hook(
                        {"tool_name": tool_name, "tool_input": {}},
                        self.policy_env(temp_dir),
                    )

                    self.assert_denied(output)
                    self.assertIn("forbids dispatch", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_hook_denies_operator_mailbox_dispatch_tool(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = self.run_hook(
                {"tool_name": "mcp__agent-comms__dispatch_agent", "tool_input": {}},
                self.operator_policy_env(temp_dir),
            )

            self.assert_denied(output)
            self.assertIn("operator_mailbox forbids dispatch", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_hook_bounds_file_tools_to_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            inside = root / "src" / "x.py"
            outside = root.parent / "outside.py"

            for tool_name in ("Read", "Edit", "MultiEdit", "Write"):
                with self.subTest(tool_name=tool_name, path="inside"):
                    self.assert_allowed(
                        self.run_hook(
                            {"tool_name": tool_name, "tool_input": {"file_path": str(inside)}},
                            self.policy_env(str(root)),
                        )
                    )
                with self.subTest(tool_name=tool_name, path="outside"):
                    output = self.run_hook(
                        {"tool_name": tool_name, "tool_input": {"file_path": str(outside)}},
                        self.policy_env(str(root)),
                    )
                    self.assert_denied(output)
                    self.assertIn(
                        "forbids file access outside",
                        output["hookSpecificOutput"]["permissionDecisionReason"],
                    )

    def test_hook_bounds_file_tools_with_path_input_to_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            inside = root / "src"
            outside = root.parent / "outside"

            for tool_name in ("Read", "Edit", "MultiEdit"):
                with self.subTest(tool_name=tool_name, path_key="path", path="inside"):
                    self.assert_allowed(
                        self.run_hook(
                            {"tool_name": tool_name, "tool_input": {"path": str(inside)}},
                            self.policy_env(str(root)),
                        )
                    )
                with self.subTest(tool_name=tool_name, path_key="path", path="outside"):
                    self.assert_denied(
                        self.run_hook(
                            {"tool_name": tool_name, "tool_input": {"path": str(outside)}},
                            self.policy_env(str(root)),
                        )
                    )

    def test_worker_bash_runtime_controls(self) -> None:
        with tempfile.TemporaryDirectory() as project:
            env = self.policy_env(project)
            for command in (
                "/bin/launchctl help", "systemctl --version", "supervisorctl help",
                "agent-comms --db example.sqlite converge", "agent-comms service start",
                "agent-comms service stop", "agent-comms service --replace install",
                "agent-comms service --human-actor-id example uninstall", "uv run -m agent_comms.cli service stop", "agent-comms service uninstall",
                "env EXAMPLE=1 uv run -- python3 -B -m agent_comms.cli service stop",
                "sh -lc 'agent-comms service stop'", "command launchctl help",
                "true; (supervisorctl help)", 'printf "%s" "$(systemctl --version)"',
            ):
                with self.subTest(command=command):
                    result = self.run_hook({"tool_name": "Bash", "tool_input": {"command": command}}, env)
                    self.assert_denied(result)
                    self.assertIn("runtime control", result["hookSpecificOutput"]["permissionDecisionReason"])

    def test_worker_bash_keeps_ordinary_commands_and_mentions(self) -> None:
        with tempfile.TemporaryDirectory() as project:
            env = self.policy_env(project)
            for command in (
                "agent-comms service status", "agent-comms --db example.sqlite doctor", "uv run pytest",
                "printf '%s' launchctl 'agent-comms converge'", "command -v launchctl",
                "rg 'systemctl' docs/ # supervisorctl", "cat <<'DOC'\nagent-comms service stop\nDOC",
                "python -c 'print(1)' -m agent_comms.cli converge", "git status && (printf ok | cat)",
            ):
                with self.subTest(command=command):
                    self.assert_allowed(self.run_hook({"tool_name": "Bash", "tool_input": {"command": command}}, env))

    def test_runtime_guard_distinguishes_executables_from_shell_data(self) -> None:
        # Exercise shell structure against an invented executable. The hook only parses text.
        commands = (
            "true && sample-tool", "false || sample-tool", "true; sample-tool", "true & sample-tool",
            "true\nsample-tool", "true | sample-tool", "(sample-tool)", "{ sample-tool; }",
            "if true; then sample-tool; fi", 'echo "$(printf x; sample-tool)"',
            "echo `sample-tool`", "cat <(sample-tool)", "cat <<END\n$(sample-tool)\nEND",
            "TRACE=1 /usr/bin/'sample-'tool", r"sample\-tool", "sam\\\nple-tool",
            "env -u HOME TAG=\"$var\" time -p sample-tool", "exec -a alias sample-tool",
            "sudo -u tester nohup sample-tool", "xargs -n 1 -- sample-tool",
            "uv --directory folder run --with example -- sample-tool", "bash -lc 'sample-tool'",
            "env - sample-tool", "env -iu TAG sample-tool", "env -P bin sample-tool",
            "exec -ca alias sample-tool", "xargs -0n 2 sample-tool", "sudo -Hu tester sample-tool",
            "uv run --cache-dir cache sample-tool", "bash -c -- 'sample-tool'",
            "bash +o errexit -c -e 'sample-tool'", "bash -eo errexit -c 'sample-tool'",
            "bash -oc errexit 'sample-tool'", "env --uns TAG sample-tool",
            r"$'sample\x2dtool'",
            ">log sample-tool", "command >log sample-tool", "sample-tool; echo 'unfinished",
        )
        data = (
            "echo sample-tool", "command -pv sample-tool", "sudo -u sample-tool printf ok",
            "env -u sample-tool printf ok", "exec -a sample-tool printf ok", "xargs -I sample-tool printf ok",
            "uv run --with sample-tool printf ok", "printf ok > sample-tool",
            "uv run --cache-dir sample-tool printf ok", "env -iu sample-tool printf ok",
            "env --chd sample-tool printf ok", "bash -oc errexit 'printf sample-tool'",
            r"printf '%s' $'sample\x2dtool'",
            "cat <<'END'\n$(sample-tool)\nEND", "printf '%s' '$(sample-tool)'",
            "printf ok # sample-tool", 'git commit -m"a; sample-tool"', "sh example.sh -c sample-tool",
        )
        with mock.patch.object(pre_tool_use, "_RUNTIME_TOOLS", {"sample-tool"}):
            for command in commands:
                with self.subTest(command=command):
                    self.assertIn("runtime control", pre_tool_use.runtime_control_problem(command) or "")
            for command in data:
                with self.subTest(command=command):
                    self.assertIsNone(pre_tool_use.runtime_control_problem(command))

    def test_runtime_guard_finds_module_and_service_operands(self) -> None:
        with mock.patch.object(pre_tool_use, "_SERVICE_ACTIONS", {"sample-action"}):
            for command in (
                "python -Bm agent_comms.cli service --hum example sample-action",
                "python -IW default -Bmagent_comms.cli.__main__ service sample-action",
                "uv run -qm agent_comms.cli.__main__ service sample-action",
            ):
                with self.subTest(command=command):
                    self.assertIn("runtime control", pre_tool_use.runtime_control_problem(command) or "")
            for command in (
                "python example.py -Bm agent_comms.cli service sample-action",
                "python -- example.py -m agent_comms.cli service sample-action",
                "agent-comms service --hum sample-action status",
            ):
                with self.subTest(command=command):
                    self.assertIsNone(pre_tool_use.runtime_control_problem(command))

    def test_worker_shell_analysis_errors_are_denials(self) -> None:
        for command in ("true &&", 'sh -c "$program"', "env -S 'printf ok'", "env -iS 'printf ok'",
                        "env --split 'printf ok'"):
            with self.subTest(command=command):
                self.assertIsNotNone(pre_tool_use.runtime_control_problem(command))
        nested = "sh -c " + shlex.quote("sh -c true")
        with mock.patch.object(pre_tool_use, "_MAX_SHELL_DEPTH", 1):
            self.assertIn("nested shell", pre_tool_use.runtime_control_problem(nested) or "")

    def test_runtime_control_check_is_worker_only(self) -> None:
        with tempfile.TemporaryDirectory() as project:
            payload = {"tool_name": "Bash", "tool_input": {"command": "launchctl help"}}
            env = self.operator_policy_env(project)
            self.assert_allowed(self.run_hook(payload, env))
            env.pop("WAKE_POLICY")
            self.assert_allowed(self.run_hook(payload, env))

    def test_hook_denies_network_write_bash_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assert_denied(
                self.run_hook(
                    {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}},
                    self.policy_env(temp_dir),
                )
            )
            self.assert_denied(
                self.run_hook(
                    {"tool_name": "Bash", "tool_input": {"command": "curl -X POST https://example.test"}},
                    self.policy_env(temp_dir),
                )
            )
            self.assert_allowed(
                self.run_hook(
                    {"tool_name": "Bash", "tool_input": {"command": "git status --short"}},
                    self.policy_env(temp_dir),
                )
            )

    def test_t1_hook_allows_heredoc_with_apostrophe(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assert_allowed(
                self.run_hook(
                    {
                        "tool_name": "Bash",
                        "tool_input": {
                            "command": "cat > notes.py <<'EOF'\n# key order: it's fixed\nEOF"
                        },
                    },
                    self.policy_env(temp_dir),
                )
            )

    def test_t2_hook_allows_unbalanced_quote_without_network_pattern(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assert_allowed(
                self.run_hook(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": 'echo "unterminated'},
                    },
                    self.policy_env(temp_dir),
                )
            )

    def test_t3_hook_denies_network_patterns_in_unparseable_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            for command in (
                "cat > notes.py <<'EOF'\n# key order: it's fixed\nEOF\ngit push origin main",
                "curl -X POST https://example.test -d 'it",
            ):
                with self.subTest(command=command):
                    self.assert_denied(
                        self.run_hook(
                            {"tool_name": "Bash", "tool_input": {"command": command}},
                            self.policy_env(temp_dir),
                        )
                    )

    def test_t4_hook_denies_existing_network_write_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            for command in (
                "gh pr create",
                "gh release create --draft v1",
                "git push",
                "curl --request PUT https://example.test",
                "rsync -a . host:/x",
            ):
                with self.subTest(command=command):
                    self.assert_denied(
                        self.run_hook(
                            {"tool_name": "Bash", "tool_input": {"command": command}},
                            self.policy_env(temp_dir),
                        )
                    )

    def test_hook_fails_closed_on_fingerprint_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env = self.policy_env(temp_dir)
            env["AGENT_COMMS_POLICY_HOOK_SHA256"] = "not-the-hook"

            output = self.run_hook({"tool_name": "Read", "tool_input": {}}, env)

            self.assert_denied(output)
            self.assertIn("fingerprint mismatch", output["hookSpecificOutput"]["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
