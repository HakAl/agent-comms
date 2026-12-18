"""The pre-push hook, installed by ``make hooks`` and run by real pushes.

Each test builds a scratch repository with a bare local remote, copies the
tracked hook files and the Makefile into it, installs the hook with ``make
hooks`` and pushes. Nothing exists under ``scripts/gates`` in these
repositories: the hook reaches the gates through ``make hygiene`` and ``make
lint`` only.

``HookUpgradeTest`` starts from what an existing clone has, a symlink into
one checkout's ``scripts/hooks/pre-push``, and covers the move to
``.githooks``: the forwarder left at the old path, the installed entry that
names no checkout, and revisions from before the move.
"""

from __future__ import annotations

import tests.isolation  # noqa: F401  # scratch-home guard; keep above agent_comms imports

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GITHOOKS = REPO_ROOT / ".githooks"
HOOK = GITHOOKS / "pre-push"
FORWARDER = REPO_ROOT / "scripts" / "hooks" / "pre-push"

# Stand-ins for the two gates: each records its call and whatever it could
# read from stdin. Hygiene fails once when a file named fail-hygiene exists
# (it removes the file, so the next ref passes); lint fails while fail-lint does.
STUB_MAKEFILE = """\
hygiene:
	@printf 'hygiene base=%s\\n' "$$GATES_BASE" >> "$(GATE_LOG)"
	@cat >> "$(GATE_STDIN)"
	@if test -e fail-hygiene; then rm fail-hygiene; exit 1; fi

lint:
	@printf 'lint\\n' >> "$(GATE_LOG)"
	@cat >> "$(GATE_STDIN)"
	@test ! -e fail-lint

hooks:
	@sh .githooks/install
"""

# Reports no findings, or one while the file named by FAKE_RUFF_FINDING exists.
FAKE_RUFF = """#!/bin/sh
printf 'ruff\\n' >> "$FAKE_RUFF_LOG"
if [ -e "$FAKE_RUFF_FINDING" ]; then
  printf '[{"filename": "%s/notes.py", "code": "F401", "message": "unused", "location": {"row": 1}}]\\n' "$PWD"
else
  echo '[]'
fi
"""

# A push started by a make that was given its own GATES_BASE.
OUTER_MAKEFILE = """\
push:
	git -C "$(WORK)" push origin $(REFSPECS)
"""


def copy_hook_files(checkout: Path) -> None:
    """The tracked hook files, where the current tree has them."""
    (checkout / ".githooks").mkdir(parents=True)
    for name in ("pre-push", "dispatch-pre-push", "install"):
        shutil.copy2(GITHOOKS / name, checkout / ".githooks" / name)
    (checkout / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy2(FORWARDER, checkout / "scripts" / "hooks" / "pre-push")


class HookFixture(unittest.TestCase):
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
            "RUFF": shlex.quote(str(ruff)),
            "FAKE_RUFF_LOG": str(self.ruff_log),
            "FAKE_RUFF_FINDING": str(self.base / "ruff-finding"),
        }

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd or self.work), *args], env=self.env, capture_output=True, text=True, check=True
        ).stdout.strip()

    def push(self, *refspecs: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd or self.work), "push", "origin", *refspecs],
            env=self.env, capture_output=True, text=True, check=False, timeout=120,
        )

    def make_hooks(self, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["make", "hooks"], cwd=cwd or self.work, env=self.env, capture_output=True, text=True, check=False
        )

    @property
    def installed(self) -> Path:
        return self.work / ".git" / "hooks" / "pre-push"

    def assert_installed_entry(self) -> None:
        """A regular executable copy of the dispatcher that names no checkout."""
        self.assertFalse(self.installed.is_symlink())
        self.assertTrue(self.installed.is_file())
        self.assertTrue(os.access(self.installed, os.X_OK))
        self.assertEqual(self.installed.read_bytes(), (GITHOOKS / "dispatch-pre-push").read_bytes())
        self.assertNotIn(str(self.base), self.installed.read_text())

    def remote_refs(self) -> dict[str, str]:
        out = subprocess.run(
            ["git", "-C", str(self.origin), "for-each-ref", "--format=%(refname) %(objectname)"],
            env=self.env, capture_output=True, text=True, check=True,
        ).stdout
        return dict(line.split() for line in out.splitlines())

    def lines(self, path: Path) -> list[str]:
        return path.read_text().splitlines() if path.exists() else []


@unittest.skipUnless(shutil.which("make") and shutil.which("git"), "make and git are needed on PATH")
class PrePushHookTest(HookFixture):
    def build(self, *, real_gates: bool) -> None:
        """A checkout with the tracked hook installed, and its bare origin."""
        self.work.mkdir()
        copy_hook_files(self.work)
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
        installed = self.make_hooks()
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assert_installed_entry()
        self.assertFalse((self.work / "scripts" / "gates").exists())

    def push_from_make(self, *refspecs: str, gates_base: str) -> subprocess.CompletedProcess[str]:
        """The same push, from a recipe of a make run with ``GATES_BASE=<gates_base>``."""
        outer = self.base / "outer.mk"
        outer.write_text(OUTER_MAKEFILE)
        return subprocess.run(
            ["make", "-f", str(outer), "push", f"WORK={self.work}", f"REFSPECS={' '.join(refspecs)}",
             f"GATES_BASE={gates_base}"],
            cwd=self.base, env=self.env, capture_output=True, text=True, check=False, timeout=120,
        )

    def commit(self, name: str, text: str) -> str:
        (self.work / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"add {name}")
        return self.git("rev-parse", "HEAD")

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

    def test_the_installed_hook_refuses_a_push_the_real_lint_gate_fails(self) -> None:
        self.build(real_gates=True)
        self.assertEqual(self.push("main").returncode, 0)
        before = self.remote_refs()
        self.commit("notes.py", "import os\n")
        (self.base / "ruff-finding").write_text("")

        result = self.push("main")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL lint: 1 ruff finding(s)", result.stdout + result.stderr)
        self.assertIn("notes.py:1: F401", result.stdout + result.stderr)
        self.assertIn("FAIL pre-push: refused", result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_a_base_inherited_from_an_outer_make_does_not_hide_the_pushed_commits(self) -> None:
        self.build(real_gates=True)
        self.assertEqual(self.push("main").returncode, 0)
        before = self.remote_refs()
        # Only the commit message is at fault, so only the commit scan can
        # refuse it; with GATES_BASE=HEAD that scan would cover nothing.
        (self.work / "notes.txt").write_text("notes\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "notes from " + "somebody@" + "gmail.com")

        result = self.push_from_make("main", gates_base="HEAD")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL commits", result.stdout + result.stderr)
        self.assertIn("FAIL pre-push: refused", result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_an_outer_make_does_not_replace_the_per_ref_base(self) -> None:
        self.build(real_gates=False)
        first = self.git("rev-parse", "HEAD")
        self.assertEqual(self.push("HEAD:refs/heads/a").returncode, 0)
        self.gate_log.unlink()
        second = self.commit("more.txt", "more\n")

        result = self.push_from_make("HEAD:refs/heads/a", gates_base="HEAD")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lines(self.gate_log), [f"hygiene base={first}", "lint"])
        self.assertEqual(self.remote_refs(), {"refs/heads/a": second})

    def test_a_failing_lint_stand_in_refuses_the_push(self) -> None:
        self.build(real_gates=False)
        (self.work / "fail-lint").write_text("")

        result = self.push("HEAD:refs/heads/a")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL pre-push: refused", result.stderr)
        self.assertEqual(self.lines(self.gate_log), ["hygiene base=", "lint"])
        self.assertEqual(self.remote_refs(), {})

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
        # The first ref failed and the second passed: both ran, the failure
        # stood, and lint did not run.
        self.assertFalse((self.work / "fail-hygiene").exists())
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


LEGACY_MAKEFILE = STUB_MAKEFILE.replace(
    "\t@sh .githooks/install\n",
    "\thooks_dir=\"$$(git rev-parse --git-common-dir)/hooks\"; mkdir -p \"$$hooks_dir\" \\\n"
    "\t  && ln -sfn \"$$(pwd)/scripts/hooks/pre-push\" \"$$hooks_dir/pre-push\"\n",
)


@unittest.skipUnless(shutil.which("make") and shutil.which("git"), "make and git are needed on PATH")
class HookUpgradeTest(HookFixture):
    """From the symlink an existing clone has to the entry ``make hooks`` installs now.

    The repository's history has three revisions: ``nohook`` (no hook file),
    ``legacy`` (the hook itself at scripts/hooks/pre-push, installed as a
    symlink by that revision's ``make hooks``) and ``main`` (the hook at
    .githooks/pre-push, a forwarder at the old path). The gates are stand-ins.
    """

    def setUp(self) -> None:
        super().setUp()
        self.work.mkdir()
        (self.work / "README.md").write_text("# Example\n")
        (self.work / "Makefile").write_text(LEGACY_MAKEFILE)
        self.git("init", "-q", "-b", "main")
        self.commit_all("no hook yet")
        self.git("tag", "nohook")
        (self.work / "scripts" / "hooks").mkdir(parents=True)
        shutil.copy2(HOOK, self.work / "scripts" / "hooks" / "pre-push")
        self.commit_all("the hook at its first path")
        self.git("tag", "legacy")
        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], env=self.env, check=True)
        self.git("remote", "add", "origin", str(self.origin))
        # What a clone made at that revision has installed.
        legacy = self.make_hooks()
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertTrue(self.installed.is_symlink())
        shutil.rmtree(self.work / "scripts")
        copy_hook_files(self.work)
        (self.work / "Makefile").write_text(STUB_MAKEFILE)
        self.commit_all("the hook moves to .githooks")
        self.forwarder = self.work / "scripts" / "hooks" / "pre-push"
        self.forwarder_bytes = self.forwarder.read_bytes()

    def commit_all(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def worktree(self, name: str, revision: str) -> Path:
        path = self.base / name
        self.git("worktree", "add", "-q", "--detach", str(path), revision)
        return path

    def assert_gated(self, checkout: Path, branch: str) -> None:
        """A failing gate refuses the push from ``checkout``; a passing one lets it through."""
        ref = f"refs/heads/{branch}"
        before = self.remote_refs()
        self.gate_log.unlink(missing_ok=True)
        (checkout / "fail-hygiene").write_text("")
        refused = self.push(f"HEAD:{ref}", cwd=checkout)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("FAIL pre-push: refused", refused.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.lines(self.gate_log), ["hygiene base="])
        allowed = self.push(f"HEAD:{ref}", cwd=checkout)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(self.remote_refs().get(ref), self.git("rev-parse", "HEAD", cwd=checkout))
        self.assertEqual(self.lines(self.gate_log), ["hygiene base=", "hygiene base=", "lint"])

    def test_the_symlink_of_an_existing_clone_still_gates_through_the_forwarder(self) -> None:
        self.assertTrue(self.installed.is_symlink())
        self.assertEqual(os.path.realpath(self.installed), str(self.forwarder))
        self.assert_gated(self.work, "main")

    def test_make_hooks_from_a_linked_worktree_replaces_the_symlink_and_outlives_that_worktree(self) -> None:
        other_hook = self.work / ".git" / "hooks" / "pre-commit"
        other_hook.write_text("#!/bin/sh\n# someone's own hook\n")
        installer = self.worktree("installer", "main")

        result = self.make_hooks(cwd=installer)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_installed_entry()
        # The link was replaced, not written through; other hooks are untouched.
        self.assertEqual(self.forwarder.read_bytes(), self.forwarder_bytes)
        self.assertEqual(other_hook.read_text(), "#!/bin/sh\n# someone's own hook\n")
        self.assertEqual(
            sorted(path.name for path in (self.work / ".git" / "hooks").iterdir() if "agent-comms" in path.name), []
        )
        self.git("worktree", "remove", "--force", str(installer))
        self.assertFalse(installer.exists())

        self.assert_gated(self.work, "main")
        self.assert_gated(self.worktree("second", "main"), "second")

    def test_the_installed_entry_does_not_need_the_forwarder(self) -> None:
        self.assertEqual(self.make_hooks().returncode, 0)
        self.git("rm", "-q", "-r", "scripts")
        self.commit_all("the old path is gone")

        self.assert_gated(self.work, "main")

    def test_a_worktree_at_a_revision_from_before_the_move_runs_its_own_hook(self) -> None:
        self.assertEqual(self.make_hooks().returncode, 0)
        old = self.worktree("old", "legacy")
        self.assertFalse((old / ".githooks").exists())

        self.assert_gated(old, "old")

    def test_a_worktree_with_no_hook_file_is_refused_visibly(self) -> None:
        self.assertEqual(self.make_hooks().returncode, 0)
        bare = self.worktree("bare", "nohook")

        result = self.push("HEAD:refs/heads/bare", cwd=bare)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"FAIL pre-push: {bare} has no executable .githooks/pre-push or scripts/hooks/pre-push", result.stderr)
        self.assertEqual(self.remote_refs(), {})
        self.assertEqual(self.lines(self.gate_log), [])

    def test_a_pre_push_hook_this_project_did_not_install_is_left_alone(self) -> None:
        self.installed.unlink()
        self.installed.write_text("#!/bin/sh\n# someone's own pre-push\n")

        result = self.make_hooks()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is a hook this project did not install", result.stderr)
        self.assertEqual(self.installed.read_text(), "#!/bin/sh\n# someone's own pre-push\n")

    def test_a_symlink_to_a_hook_this_project_did_not_install_is_left_alone(self) -> None:
        policy = "#!/bin/sh\n# someone's shared policy\n"
        foreign = self.base / "shared policy" / "pre-push"
        # The same layout as this project's old hook, in a place that is not this repository.
        lookalike = self.base / "their tools" / "scripts" / "hooks" / "pre-push"
        other_repo = self.base / "other repo"
        in_other_repo = other_repo / "scripts" / "hooks" / "pre-push"
        # Inside this repository, but not the old hook's place at a worktree's top.
        nested = self.work / "local" / "shared policy" / "scripts" / "hooks" / "pre-push"
        in_git_dir = self.work / ".git" / "scripts" / "hooks" / "pre-push"
        files = (foreign, lookalike, in_other_repo, nested, in_git_dir)
        for path in files:
            path.parent.mkdir(parents=True)
            path.write_text(policy)
            path.chmod(0o755)
        subprocess.run(["git", "init", "-q", str(other_repo)], env=self.env, check=True)
        lookalike_dir = self.base / "their dirs" / "scripts" / "hooks" / "pre-push"
        lookalike_dir.mkdir(parents=True)
        targets = {
            "a file": foreign,
            "a directory": foreign.parent,
            "nothing, elsewhere": self.base / "gone" / "pre-push",
            "a file at a path shaped like the old hook's": lookalike,
            "such a file in another repository": in_other_repo,
            "a directory at such a path": lookalike_dir,
            "such a file deeper in this repository": nested,
            "such a file in this repository's Git directory": in_git_dir,
            # Ours by content, but the link is theirs: it is not read through.
            "this project's entry": self.work / ".githooks" / "dispatch-pre-push",
        }
        before = sorted(str(path) for path in self.base.rglob("*") if ".git/objects" not in str(path))
        for name, target in targets.items():
            with self.subTest(link_to=name):
                self.installed.unlink()
                self.installed.symlink_to(target)

                result = self.make_hooks()

                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("is a hook this project did not install", result.stderr)
                self.assertTrue(self.installed.is_symlink())
                self.assertEqual(os.readlink(self.installed), str(target))
                for path in files:
                    self.assertEqual(path.read_text(), policy)
                # Nothing was staged, moved into a linked directory, or left behind.
                self.assertEqual(
                    sorted(str(path) for path in self.base.rglob("*") if ".git/objects" not in str(path)), before
                )

    def test_the_callers_git_and_cd_settings_do_not_change_whose_hook_it_is(self) -> None:
        lookalike = self.base / "their tools" / "scripts" / "hooks" / "pre-push"
        lookalike.parent.mkdir(parents=True)
        lookalike.write_text("#!/bin/sh\n# someone's shared policy\n")
        legacy_link = os.readlink(self.installed)
        git_dir = str(self.work / ".git")
        # Settings under which Git would answer for this repository wherever it is asked.
        claimed = (
            {"GIT_DIR": git_dir},
            {"GIT_COMMON_DIR": git_dir},
            {"GIT_DIR": git_dir, "GIT_WORK_TREE": str(self.base / "their tools")},
        )
        for exported in claimed:
            with self.subTest(refused_with=sorted(exported)):
                self.installed.unlink()
                self.installed.symlink_to(lookalike)

                self.env.update(exported)
                result = self.make_hooks()
                for name in exported:
                    del self.env[name]

                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("is a hook this project did not install", result.stderr)
                self.assertEqual(os.readlink(self.installed), str(lookalike))
        with self.subTest(upgraded_with="GIT_DIR"):
            self.installed.unlink()
            self.installed.symlink_to(legacy_link)

            self.env["GIT_DIR"] = git_dir
            result = self.make_hooks()
            del self.env["GIT_DIR"]

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_installed_entry()
        for cdpath in (".", f".:{self.base}", str(self.base / "their tools")):
            with self.subTest(CDPATH=cdpath):
                self.installed.unlink()
                self.installed.symlink_to(legacy_link)
                self.env["CDPATH"] = cdpath

                result = self.make_hooks()

                del self.env["CDPATH"]
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_installed_entry()

    def test_the_symlink_of_a_checkout_that_is_gone_is_replaced(self) -> None:
        self.installed.unlink()
        self.installed.symlink_to(self.base / "removed checkout" / "scripts" / "hooks" / "pre-push")

        result = self.make_hooks()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_installed_entry()
        self.assert_gated(self.work, "main")

    def test_the_old_symlink_still_gates_a_worktree_from_before_the_move(self) -> None:
        self.assertTrue(self.installed.is_symlink())
        old = self.worktree("old", "legacy")
        self.assertFalse((old / ".githooks").exists())

        self.assert_gated(old, "old")

    def test_the_forwarder_refuses_visibly_where_there_is_no_hook_to_run(self) -> None:
        self.assertTrue(self.installed.is_symlink())
        bare = self.worktree("bare", "nohook")
        # A tree whose old path holds only the forwarder must not run itself forever.
        broken = self.worktree("broken", "main")
        (broken / ".githooks" / "pre-push").unlink()

        for checkout in (bare, broken):
            with self.subTest(checkout=checkout.name):
                result = self.push(f"HEAD:refs/heads/{checkout.name}", cwd=checkout)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"FAIL pre-push: {checkout} has no executable .githooks/pre-push", result.stderr)
                self.assertIn("git push --no-verify", result.stderr)
                self.assertEqual(self.remote_refs(), {})
                self.assertEqual(self.lines(self.gate_log), [])

    def test_installing_again_is_harmless_and_a_hooks_path_setting_is_pointed_out(self) -> None:
        first = self.make_hooks()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertNotIn("core.hooksPath", first.stdout)
        self.git("config", "core.hooksPath", str(self.base / "shared hooks"))

        again = self.make_hooks()

        self.assertEqual(again.returncode, 0, again.stderr)
        self.assert_installed_entry()
        self.assertIn(f"NOTE hooks: core.hooksPath is {self.base / 'shared hooks'}", again.stdout)


if __name__ == "__main__":
    unittest.main()
