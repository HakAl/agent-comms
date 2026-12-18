"""The pre-push hook, installed by ``make hooks`` and run by real pushes.

Each test builds a scratch repository with a bare local remote, copies the
tracked hook and the Makefile into it, installs the hook with ``make hooks``
(the symlink an existing checkout has) and pushes. Nothing exists under
``scripts/gates`` in these repositories: the hook reaches the gates through
``make hygiene`` and ``make lint`` only.
"""

from __future__ import annotations

import tests.isolation  # noqa: F401  # scratch-home guard; keep above agent_comms imports

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK = REPO_ROOT / "scripts" / "hooks" / "pre-push"

# Stand-ins for the two gates: each records its call and whatever it could
# read from stdin, and hygiene fails while a file named fail-hygiene exists.
STUB_MAKEFILE = """\
hygiene:
	@printf 'hygiene base=%s\\n' "$$GATES_BASE" >> "$(GATE_LOG)"
	@cat >> "$(GATE_STDIN)"
	@test ! -e fail-hygiene

lint:
	@printf 'lint\\n' >> "$(GATE_LOG)"
	@cat >> "$(GATE_STDIN)"

hooks:
	hooks_dir="$$(git rev-parse --git-common-dir)/hooks"; mkdir -p "$$hooks_dir" \\
	  && ln -sfn "$$(pwd)/scripts/hooks/pre-push" "$$hooks_dir/pre-push"
"""

FAKE_RUFF = "#!/bin/sh\nprintf 'ruff\\n' >> \"$FAKE_RUFF_LOG\"\necho '[]'\n"


@unittest.skipUnless(shutil.which("make") and shutil.which("git"), "make and git are needed on PATH")
class PrePushHookTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="prepush-")
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.work = self.base / "work"
        self.origin = self.base / "origin.git"
        self.gate_log = self.base / "gate.log"
        self.gate_stdin = self.base / "gate.stdin"
        self.ruff_log = self.base / "ruff.log"
        ruff = self.base / "fake-ruff"
        ruff.write_text(FAKE_RUFF)
        ruff.chmod(0o755)
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ["HOME"],
            "GIT_AUTHOR_NAME": "Example Author",
            "GIT_AUTHOR_EMAIL": "author@example.com",
            "GIT_COMMITTER_NAME": "Example Author",
            "GIT_COMMITTER_EMAIL": "author@example.com",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GATE_LOG": str(self.gate_log),
            "GATE_STDIN": str(self.gate_stdin),
            "RUFF": str(ruff),
            "FAKE_RUFF_LOG": str(self.ruff_log),
        }

    def build(self, *, real_gates: bool) -> None:
        """A checkout with the tracked hook installed, and its bare origin."""
        (self.work / "scripts" / "hooks").mkdir(parents=True)
        shutil.copy2(HOOK, self.work / "scripts" / "hooks" / "pre-push")
        if real_gates:
            shutil.copy2(REPO_ROOT / "Makefile", self.work / "Makefile")
            (self.work / "tests" / "gates").mkdir(parents=True)
            for name in ("hygiene.py", "lint.py"):
                shutil.copy2(REPO_ROOT / "tests" / "gates" / name, self.work / "tests" / "gates" / name)
        else:
            (self.work / "Makefile").write_text(STUB_MAKEFILE)
        (self.work / "README.md").write_text("# Example\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "initial commit")
        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], env=self.env, check=True)
        self.git("remote", "add", "origin", str(self.origin))
        subprocess.run(["make", "hooks"], cwd=self.work, env=self.env, check=True, capture_output=True)
        installed = self.work / ".git" / "hooks" / "pre-push"
        self.assertTrue(installed.is_symlink())
        self.assertEqual(os.path.realpath(installed), str(self.work / "scripts" / "hooks" / "pre-push"))
        self.assertFalse((self.work / "scripts" / "gates").exists())

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.work), *args], env=self.env, capture_output=True, text=True, check=True
        ).stdout.strip()

    def push(self, *refspecs: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.work), "push", "origin", *refspecs],
            env=self.env, capture_output=True, text=True, check=False, timeout=120,
        )

    def commit(self, name: str, text: str) -> str:
        (self.work / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"add {name}")
        return self.git("rev-parse", "HEAD")

    def remote_refs(self) -> dict[str, str]:
        out = subprocess.run(
            ["git", "-C", str(self.origin), "for-each-ref", "--format=%(refname) %(objectname)"],
            env=self.env, capture_output=True, text=True, check=True,
        ).stdout
        return dict(line.split() for line in out.splitlines())

    def lines(self, path: Path) -> list[str]:
        return path.read_text().splitlines() if path.exists() else []

    def test_the_installed_hook_runs_the_real_gates_and_lets_a_clean_push_through(self) -> None:
        self.build(real_gates=True)
        head = self.git("rev-parse", "HEAD")

        result = self.push("main")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs(), {"refs/heads/main": head})
        self.assertIn("PASS contents", result.stdout + result.stderr)
        self.assertIn("PASS lint (0 findings; actions pinned)", result.stdout + result.stderr)
        self.assertEqual(self.lines(self.ruff_log), ["ruff"])

    def test_the_installed_hook_refuses_a_push_the_real_hygiene_gate_fails(self) -> None:
        self.build(real_gates=True)
        self.assertEqual(self.push("main").returncode, 0)
        before = self.remote_refs()
        self.ruff_log.unlink()
        # Assembled here so this tracked file holds nothing the gate flags.
        self.commit("notes.txt", "contact " + "somebody@" + "gmail.com" + "\n")

        result = self.push("main")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL pre-push: refused", result.stderr)
        self.assertIn("notes.txt", result.stdout + result.stderr)
        self.assertEqual(self.remote_refs(), before)
        # Lint runs only after every ref passed hygiene.
        self.assertEqual(self.lines(self.ruff_log), [])

    def test_each_pushed_branch_is_scanned_from_its_own_remote_commit_and_lint_runs_once(self) -> None:
        self.build(real_gates=False)
        first = self.git("rev-parse", "HEAD")

        created = self.push("HEAD:refs/heads/a", "HEAD:refs/heads/b")

        self.assertEqual(created.returncode, 0, created.stderr)
        # New branches: no remote commit, so the gate's default base applies.
        self.assertEqual(self.lines(self.gate_log), ["hygiene base=", "hygiene base=", "lint"])
        self.gate_log.unlink()
        second = self.commit("more.txt", "more\n")
        self.assertEqual(self.push("HEAD:refs/heads/a").returncode, 0)
        self.assertEqual(self.lines(self.gate_log), [f"hygiene base={first}", "lint"])
        self.gate_log.unlink()
        third = self.commit("most.txt", "most\n")

        updated = self.push("HEAD:refs/heads/a", "HEAD:refs/heads/b")

        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertEqual(
            sorted(self.lines(self.gate_log)), sorted([f"hygiene base={second}", f"hygiene base={first}", "lint"])
        )
        self.assertEqual(self.lines(self.gate_log)[-1], "lint")
        self.assertEqual(self.remote_refs(), {"refs/heads/a": third, "refs/heads/b": third})
        # No gate saw the ref lines Git wrote to the hook.
        self.assertEqual(self.gate_stdin.read_text(), "")

    def test_one_failing_gate_among_several_refs_refuses_the_whole_push(self) -> None:
        self.build(real_gates=False)
        self.assertEqual(self.push("HEAD:refs/heads/a", "HEAD:refs/heads/b").returncode, 0)
        before = self.remote_refs()
        self.gate_log.unlink()
        self.commit("more.txt", "more\n")
        (self.work / "fail-hygiene").write_text("")

        result = self.push("HEAD:refs/heads/a", "HEAD:refs/heads/b")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL pre-push: refused", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(len(self.lines(self.gate_log)), 2)
        self.assertNotIn("lint", self.lines(self.gate_log))

    def test_another_branch_is_refused_and_tags_and_deletions_are_not_scanned(self) -> None:
        self.build(real_gates=False)
        self.assertEqual(self.push("main", "HEAD:refs/heads/old").returncode, 0)
        self.git("branch", "side")
        self.commit("more.txt", "more\n")
        self.gate_log.unlink()
        before = self.remote_refs()

        other = self.push("side")

        self.assertNotEqual(other.returncode, 0)
        self.assertIn("refs/heads/side", other.stderr)
        self.assertIn("is not the checked-out HEAD (main)", other.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.lines(self.gate_log), [])

        self.git("tag", "v1")
        unscanned = self.push("refs/tags/v1", ":refs/heads/old")

        self.assertEqual(unscanned.returncode, 0, unscanned.stderr)
        self.assertEqual(self.lines(self.gate_log), [])
        refs = self.remote_refs()
        self.assertIn("refs/tags/v1", refs)
        self.assertNotIn("refs/heads/old", refs)


if __name__ == "__main__":
    unittest.main()
