from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Callable

from . import DispatchContext
from .. import claude_startup
from ._base import ProcessSpawnAdapter
from ..runtime_pins import (
    claude_binary_path,
    claude_pin,
    claude_pinned_sha256,
    custody_binary_digest_matches,
    custody_binary_sha256,
)

SEMVER_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")


class RuntimePinUnavailable(RuntimeError):
    """The pinned Claude runtime cannot be used for worker spawn."""


class RuntimePinDrift(RuntimeError):
    """The pinned Claude runtime resolved to an unexpected version."""


class RuntimePinDigestMismatch(RuntimeError):
    """The pinned Claude runtime bytes do not match the certified digest."""


class ClaudeSpawnRowNotPinnedError(RuntimeError):
    """A Claude actor spawn row rendered a command outside runtime custody."""


class ClaudeSpawnArgsStaleError(RuntimeError):
    """Stored arguments conflict with the required Claude worker launch options."""


class ClaudeShellStartupUnpinned(RuntimeError):
    """A stored spawn row would let operator startup files reach worker commands."""


class ClaudeAdapter(ProcessSpawnAdapter):
    """Claude-runtime command-template adapter.

    This shells out to the configured command. It is not named after
    Claude Agent Teams because it does not use those platform primitives.
    """

    runtime_label = "claude"
    supported_runtimes = ("claude",)

    def __init__(
        self,
        version_runner: Callable[[Path], subprocess.CompletedProcess[str]] | None = None,
        expected_sha256: str | None = None,
    ) -> None:
        super().__init__()
        self._version_runner = version_runner or self._run_version
        self._expected_sha256 = expected_sha256

    def _preflight(self, context: DispatchContext) -> None:
        if context.recipient.get("runtime") not in self.supported_runtimes:
            return

        binary = claude_binary_path()
        if not binary.exists():
            raise self._pin_unavailable(binary, "pinned Claude binary is missing")

        expected_sha256 = self._expected_sha256 or claude_pinned_sha256()
        if not custody_binary_digest_matches(binary, expected_sha256):
            actual_sha256 = custody_binary_sha256(binary)
            raise self._pin_digest_mismatch(binary, expected_sha256, actual_sha256)

        try:
            result = self._version_runner(binary)
        except RuntimePinUnavailable:
            raise
        except RuntimePinDrift:
            raise
        except RuntimePinDigestMismatch:
            raise
        except Exception as exc:
            raise self._pin_unavailable(binary, f"could not execute pinned Claude --version: {exc}") from exc

        output = "\n".join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
        match = SEMVER_RE.search(output)
        if result.returncode != 0:
            raise self._pin_unavailable(binary, f"pinned Claude --version exited {result.returncode}: {output!r}")
        if match is None:
            raise self._pin_unavailable(binary, f"could not parse pinned Claude --version output: {output!r}")
        installed = match.group(1)
        if installed != claude_pin().version:
            raise self._pin_drift(binary, installed)

    def _validate_rendered_command(self, command: str, context: DispatchContext) -> None:
        if context.recipient.get("runtime") not in self.supported_runtimes:
            return
        # Launch uses the worker's cwd. Check the command string that will be passed to it.
        if command != str(claude_binary_path()):
            raise ClaudeSpawnRowNotPinnedError(
                "Claude spawn command is not the pinned runtime custody binary; "
                f"rendered command={command!r}; actor_id={context.recipient.get('id')!r}; "
                "recover with: re-register the actor using render_spawn('claude', actor_id)"
            )

    def _binding_preflight(
        self, context: DispatchContext, command: str, prefix: list[str], stored: list[str], env: dict[str, str]
    ) -> dict | None:
        # Claude 2.1.300 exits at once on -p with stream-json output unless
        # --verbose is set; refusing here keeps the dispatch retryable.
        if context.recipient.get("runtime") not in self.supported_runtimes:
            return None
        args = [*prefix, *stored]
        managed = {
            "--setting-sources", "--append-system-prompt-file", "--system-prompt-file",
            "--append-system-prompt", "--system-prompt", "--add-dir", "--bare", "--safe-mode", "--",
        }
        for arg in args:
            option = arg.partition("=")[0]
            if option in managed:
                raise ClaudeSpawnArgsStaleError(
                    f"Claude worker startup is managed by the adapter; remove {option} from the spawn block"
                )
        # The shell startup pins ride the one settings value the adapter
        # renders; any other settings option would be one it did not.
        problem = claude_startup.settings_option_problem(args)
        if problem is not None:
            actor_id = context.recipient.get("id")
            raise ClaudeShellStartupUnpinned(
                f"the stored spawn args for {actor_id} carry {problem}; the adapter renders one settings "
                "option per run, which keeps operator shell startup files out of worker commands; "
                f"recover with: agent-comms rerender-spawn {actor_id} --apply"
            )
        stream_json = "--output-format=stream-json" in args or any(
            arg == "--output-format" and value == "stream-json" for arg, value in zip(args, args[1:])
        )
        if stream_json and "--verbose" not in args:
            actor_id = context.recipient.get("id")
            raise ClaudeSpawnArgsStaleError(
                "Claude spawn asks for stream-json output without --verbose; "
                f"actor_id={actor_id!r}; recover with: agent-comms rerender-spawn {actor_id} --apply"
            )
        return None

    def _spawn_env(self, spawn: dict, context: DispatchContext, policy) -> dict[str, str]:  # type: ignore[no-untyped-def]
        raw_env = spawn.get("env", {}) or {}
        if isinstance(raw_env, dict) and context.recipient.get("runtime") in self.supported_runtimes:
            named = sorted(str(key) for key in raw_env if str(key) in claude_startup.PINNED_ENV)
            if named:
                raise ClaudeShellStartupUnpinned(
                    f"spawn.env for {context.recipient['id']} sets {', '.join(named)}, which the adapter pins "
                    "for Claude worker startup; remove it from the spawn block"
                )
        return super()._spawn_env(spawn, context, policy)

    def _build_env(self, context: DispatchContext, policy, spawn: dict, *, zdotdir: Path | None = None) -> dict[str, str]:  # type: ignore[no-untyped-def]
        env = super()._build_env(context, policy, spawn, zdotdir=zdotdir)
        if context.recipient.get("runtime") in self.supported_runtimes:
            env.update(claude_startup.PINNED_ENV)
        return env

    def _args_for_env(self, args: list[str], env: dict[str, str], context: DispatchContext) -> list[str]:
        if context.recipient.get("runtime") not in self.supported_runtimes:
            return args
        # The binding preflight has established exactly one settings option.
        at = args.index(claude_startup.SETTINGS_OPTION) + 1
        settings = claude_startup.with_run_env(args[at], env["ZDOTDIR"])
        options = ["--setting-sources", ""]
        snapshot = claude_startup.snapshot_instructions(
            Path(context.recipient["project_root"]), Path(env["ZDOTDIR"]).parent / "worker-instructions.md"
        )
        if snapshot is not None:
            options.extend(["--append-system-prompt-file", str(snapshot)])
        return [*args[:at], settings, *options, *args[at + 1:]]

    @staticmethod
    def _run_version(binary: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(binary), "--version"],
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )

    @staticmethod
    def _pin_unavailable(binary: Path, reason: str) -> RuntimePinUnavailable:
        return RuntimePinUnavailable(
            f"{reason}; expected claude {claude_pin().version}; path={binary}; "
            "recover with: install that Claude version at the resolved path, or re-certify and bump the pin"
        )

    @staticmethod
    def _pin_drift(binary: Path, installed: str) -> RuntimePinDrift:
        return RuntimePinDrift(
            f"pinned Claude version drifted: expected {claude_pin().version}, got {installed}; "
            f"path={binary}; recover with: install that Claude version at the resolved path, "
            "or re-certify and bump the pin"
        )

    @staticmethod
    def _pin_digest_mismatch(binary: Path, expected: str, actual: str) -> RuntimePinDigestMismatch:
        return RuntimePinDigestMismatch(
            f"pinned Claude digest mismatch: expected sha256 {expected}, got {actual}; "
            f"path={binary}; recover with: populate runtime custody with the certified Claude binary, "
            "or re-certify and bump the pin"
        )
