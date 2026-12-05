"""The Claude runtime: template, rerender migration, setup and doctor."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from functools import partial
from collections.abc import Callable
from pathlib import Path

from ..checks import FAIL, OK, SKIP, WARN, Runner, check, run_quietly, sh, version_from, version_matches
from ..policies import WORKER_DISPATCH_POLICY_VERSION
from ..runtime_pins import CLAUDE_PINNED_SHA256_ENV, RuntimePin, claude_versions_dir, custody_binary_sha256
from ..spawn import _escaped_json
from ..store import WORKER_DISPATCH_POLICY
from . import LoginObservation, Rerender

# Args the template gained after rows were stored, which rerender adds:
# Claude 2.1.300 refuses -p with stream-json unless --verbose is set.
ARGS_INTRODUCED = ("--verbose",)


def render_spawn() -> dict:
    return {
        "command": "{claude_binary}",
        "args": [
            "-p",
            "--no-session-persistence",
            "--output-format",
            "stream-json",
            "--verbose",
            "--strict-mcp-config",
            "--mcp-config",
            _claude_mcp_config(),
            "--settings",
            "{claude_settings}",
            "--permission-mode",
            "dontAsk",
            "{worker_prompt}",
        ],
    }


def _claude_mcp_config() -> str:
    return _escaped_json(
        {
            "mcpServers": {
                "agent-comms": {
                    "alwaysLoad": True,
                    "args": ["--db", "{db_path}", "--actor-id", "{actor_id}"],
                    "command": "{mcp_command}",
                    "env": {
                        "AGENT_COMMS_ACTOR_ID": "{actor_id}",
                        "AGENT_COMMS_HOME": "{agent_comms_home}",
                        "AGENT_COMMS_PROJECT_ROOT": "{project_root}",
                        "WAKE_POLICY": WORKER_DISPATCH_POLICY,
                        "WAKE_POLICY_VERSION": WORKER_DISPATCH_POLICY_VERSION,
                    },
                }
            }
        }
    )


def _custody_issue(pin: RuntimePin, binary: Path, run: Runner) -> dict | None:
    check_id = "runtime:claude"
    recover = "or re-certify and bump the pin"
    install = f"install Claude Code {pin.version} at {binary}, {recover}"
    if not binary.is_file():
        return check(
            check_id,
            FAIL,
            f"pinned Claude binary is missing; expected claude {pin.version}; path={binary}",
            f"download Claude Code {pin.version} and place the executable at {binary}, {recover}",
        )
    expected = os.environ.get(CLAUDE_PINNED_SHA256_ENV) or pin.sha256 or ""
    try:
        actual = custody_binary_sha256(binary)
    except OSError as exc:
        return check(check_id, FAIL, f"pinned Claude binary at {binary} cannot be read: {exc}", sh("chmod", "u+rx", binary))
    if actual != expected:
        return check(
            check_id,
            FAIL,
            f"pinned Claude digest mismatch: expected sha256 {expected}, got {actual}; path={binary}",
            f"populate runtime custody at {binary} with the certified Claude {pin.version} binary, {recover}",
        )
    result = run_quietly(run, [str(binary), "--version"])
    if isinstance(result, Exception):
        return check(check_id, FAIL, f"could not execute {binary} --version: {result}", install)
    installed, output = version_from(result)
    if result.returncode != 0 or installed is None:
        return check(check_id, FAIL, f"{binary} --version exited {result.returncode}: {output!r}", install)
    if not version_matches(installed, pin):
        return check(check_id, FAIL, f"pinned Claude version drifted: expected {pin.version}, got {installed}; path={binary}", install)
    return None


def _login_observation(pin, *, run, binary=None, which, config_dir: Path | None = None) -> LoginObservation:
    check_id = "runtime:claude"
    if pin is None:
        return LoginObservation(check(check_id, SKIP, "platform is not certified for claude (see platform)"))
    binary = binary or claude_versions_dir() / pin.version
    from ..adapters._base import ALLOWED_BASE_ENV_NAMES

    env = {key: os.environ[key] for key in ALLOWED_BASE_ENV_NAMES if key in os.environ}
    if config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    run = partial(run, env=env, cwd=Path.home())
    issue = _custody_issue(pin, binary, run)
    if issue is not None:
        return LoginObservation(issue)
    result = run_quietly(run, [str(binary), "auth", "status"])
    logged_in = None
    if not isinstance(result, Exception):
        try:
            logged_in = json.loads(result.stdout).get("loggedIn")
        except (ValueError, AttributeError):
            pass
    scope = str((config_dir or Path.home() / ".claude").resolve())
    if logged_in is True and result.returncode == 0:
        return LoginObservation(check(check_id, OK, f"claude {pin.version} at {binary}, digest certified, logged in"), "healthy", scope)
    if logged_in is False and result.returncode == 1:
        login = sh("claude" if which("claude") else binary, "auth", "login")
        inbox_remedy = "claude auth login" if login == "claude auth login" else "Run agent-comms doctor for the Claude login command."
        if config_dir is not None or os.environ.get("CLAUDE_CONFIG_DIR"):
            login = f"CLAUDE_CONFIG_DIR={sh(scope)} {login}"
            inbox_remedy = "Run agent-comms doctor for this Claude profile's login command."
        row = check(check_id, FAIL,
                    f"claude {pin.version} at {binary} is not logged in (the custody copy shares your Claude Code login)", login)
        return LoginObservation(row, "needs_sign_in", scope, inbox_remedy=inbox_remedy)
    return LoginObservation(check(check_id, FAIL, "could not determine Claude login status", sh(binary, "auth", "status")))


def check_claude(
    pin: RuntimePin | None,
    *,
    run: Runner = subprocess.run,
    binary: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> dict:
    return _login_observation(pin, run=run, binary=binary, which=which).row


class ClaudeRuntime:
    name = "claude"
    capabilities = ("implementation",)
    pinned = True
    fallback = False
    monitored = True
    rerender = Rerender(ARGS_INTRODUCED)

    @property
    def adapter_class(self) -> type:
        from ..adapters.claude import ClaudeAdapter

        return ClaudeAdapter

    def adapter(self):  # type: ignore[no-untyped-def]
        return self.adapter_class()

    def detect(self, which: Callable[[str], str | None], pin: RuntimePin | None) -> bool:
        """The pinned binary is in custody (Claude is not run from PATH)."""
        return pin is not None and (claude_versions_dir() / pin.version).is_file()

    def render_spawn(self, actor_id: str, *, codex_home: str | None = None) -> dict:
        return render_spawn()

    def provision(self, worker_id, *, pin, pin_error, which, run) -> dict:  # type: ignore[no-untyped-def]
        if pin is None:
            return {"claude_custody": {"version": None, "path": None, "present": False, "detail": pin_error}}
        binary = claude_versions_dir() / pin.version
        return {"claude_custody": {"version": pin.version, "path": str(binary), "present": binary.is_file()}}

    def setup_refusal(self) -> str | None:
        return None

    def provision_absent(self) -> dict:
        return {"claude_custody": None}

    def login_check(self, pin, workers, dead_credentials, *, run, which) -> list[LoginObservation]:
        # Dispatch inherits HOME but not ambient provider keys or CLAUDE_CONFIG_DIR.
        # Only inspect profiles belonging to this operator. A registered
        # worker's arbitrary config may contain executable credential helpers.
        profiles = set()
        observations = []
        operator_config = os.environ.get("CLAUDE_CONFIG_DIR")
        for worker in workers:
            try:
                env = json.loads(worker.get("spawn_json") or "{}").get("env", {})
                profile = env.get("CLAUDE_CONFIG_DIR")
                if not (env.get("HOME", str(Path.home())) == str(Path.home())
                        and profile in (None, operator_config)
                        and not any(key.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_TOKEN"))
                                    for key in env)):
                    raise ValueError
                profiles.add(profile)
            except (AttributeError, ValueError, TypeError):
                observations.append(LoginObservation(check(
                    f"runtime:claude:login:{worker['id']}", WARN,
                    "could not determine login for this worker's custom environment")))
        if not workers:
            profiles.add(None)
        for profile in sorted(profiles, key=lambda value: value or ""):
            directory = Path(profile).expanduser().resolve() if profile else None
            observations.append(_login_observation(pin, run=run, which=which, config_dir=directory))
        return observations

    def doctor_checks(self, pin, snapshot, *, run, now, ledger, which=shutil.which) -> list[dict]:  # type: ignore[no-untyped-def]
        workers = snapshot.workers(self.name) if snapshot else []
        return [item.row for item in self.login_check(pin, workers, [], run=run, which=which)]

    def doctor_skip(self) -> dict | None:
        return check("runtime:claude", SKIP, "no claude worker registered")


RUNTIME = ClaudeRuntime()
