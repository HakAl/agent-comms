"""``make certify`` as an entry point: the recipe and release/certify.py together.

The real Makefile and release/certify.py are copied into a synthetic checkout
whose path has a space. Its ``agent_comms`` and ``tests.cells.certify_run`` are
small stand-ins that write down which interpreter ran them, from which package
directory, in which working directory and with which environment. ``uv`` is a
fake that records how the recipe called it and then starts a real virtual
environment's interpreter, so no project environment is built and no runtime
or login is involved. What a real ``uv`` does with ``--project`` and a fresh
environment is outside this file.
"""

from __future__ import annotations

import tests.isolation  # noqa: F401  # scratch-home guard; keep above agent_comms imports

import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import venv
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TRACE_ENV = "AGENT_COMMS_TEST_FIXTURE_TRACE"
UV_OVERRIDES = ("UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV", "UV_WORKING_DIR")
PYTHON_OVERRIDES = ("PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH")
DIGEST = "a" * 64
PLATFORM = f"{sys.platform}-{platform.machine().lower()}"

FAKE_UV = """#!/bin/sh
# Record the call, then run what follows `python` with the prepared interpreter.
{
  printf 'cwd=%s\\n' "$(pwd)"
  for name in UV_PROJECT_ENVIRONMENT VIRTUAL_ENV UV_WORKING_DIR PYTHONPATH PYTHONHOME PYTHONSAFEPATH; do
    eval "value=\\${$name-<unset>}"
    printf 'env=%s=%s\\n' "$name" "$value"
  done
  for arg in "$@"; do printf 'arg=%s\\n' "$arg"; done
} >> "$FAKE_UV_LOG"
[ "$1" = run ] || exit 64
shift
while [ $# -gt 0 ]; do
  case "$1" in
    --project|--extra|--python) shift 2 ;;
    --frozen) shift ;;
    python) shift; break ;;
    *) exit 64 ;;
  esac
done
exec "$FAKE_UV_PYTHON" "$@"
"""

PACKAGE = {
    "__init__.py": "",
    "_trace.py": f"""
        import json, os, stat, sys

        def note(role, **extra):
            path = os.environ.get({TRACE_ENV!r})
            if not path:
                return
            record = {{
                "role": role,
                "executable": sys.executable,
                "package": os.path.dirname(os.path.realpath(__file__)),
                "cwd": os.getcwd(),
                "isolated": sys.flags.isolated,
                "safe_path": sys.flags.safe_path,
                "path0": sys.path[0],
                "stdout_is_pipe": stat.S_ISFIFO(os.fstat(1).st_mode),
                "env": {{name: os.environ.get(name) for name in {PYTHON_OVERRIDES!r}}},
            }}
            record.update(extra)
            with open(path, "a") as handle:
                handle.write(json.dumps(record) + "\\n")
        """,
    "custody.py": """
        import shutil
        from . import _trace

        class CustodyError(Exception):
            pass

        def locate_native_bundle():
            raise CustodyError("no codex on PATH")

        def bundle_version(bundle):
            _trace.note("parent")
            if not (bundle / "bin" / "codex").is_file():
                raise CustodyError(f"{bundle} holds no bin/codex")
            return (bundle / "VERSION").read_text().strip()

        def copy_bundle(bundle, dest):
            shutil.copytree(bundle, dest)
            return "c" * 64
        """,
    "paths.py": """
        import os
        from pathlib import Path

        def runtime_root():
            return Path(os.environ["AGENT_COMMS_HOME"])
        """,
    "schema.py": """
        class ValidationError(Exception):
            pass
        """,
    "code_identity.py": f"""
        from . import _trace

        CONTRACT_SURFACE_DIGEST = (
            "{DIGEST}"
        )

        def contract_surface_digest():
            _trace.note("digest")
            return "{DIGEST}"
        """,
    "runtime_pins.json": json.dumps({"runtimes": {"codex": {"platforms": {}}}}, indent=2) + "\n",
}

CELL_RUNNER = """
    import json, os, sys
    from agent_comms import _trace

    with open("agent_comms/runtime_pins.json") as handle:
        pinned = json.load(handle)["runtimes"]["codex"]["platforms"]
    _trace.note(
        "cells",
        targets=sys.argv[1:],
        pinned=pinned,
        journal=os.path.exists("local/certifications/pending-restore.json"),
        cert={name: value for name, value in os.environ.items() if name.startswith("AGENT_COMMS_TEST_")},
    )
    outcome = "failed" if os.path.exists("fail-cells") else "passed"
    with open(os.environ["AGENT_COMMS_TEST_CERT_RESULT"], "w") as handle:
        json.dump({"tests": [{"id": target, "outcome": outcome} for target in sys.argv[1:]]}, handle)
    """


def _write(path: Path, text: str, *, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n"))
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _bundle(path: Path, version: str) -> Path:
    _write(path / "bin" / "codex", "#!/bin/sh\n", executable=True)
    (path / "VERSION").write_text(version + "\n")
    return path


def _cert_home(path: Path) -> Path:
    _write(path / "auth.json", "{}\n")
    return path


@unittest.skipUnless(shutil.which("make"), "make is not on PATH")
class MakeCertifyTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="certmake-")
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.checkout = self.base / "check out"
        self.elsewhere = self.base / "else where"
        self.home = self.base / "home"
        self.trace_path = self.base / "trace.jsonl"
        self.uv_log = self.base / "uv.log"
        for directory in (self.checkout, self.elsewhere, self.home):
            directory.mkdir()

        shutil.copy2(REPO_ROOT / "Makefile", self.checkout / "Makefile")
        (self.checkout / "release").mkdir()
        shutil.copy2(REPO_ROOT / "release" / "certify.py", self.checkout / "release" / "certify.py")
        for name, text in PACKAGE.items():
            _write(self.checkout / "agent_comms" / name, text)
        _write(self.checkout / "tests" / "__init__.py", "")
        _write(self.checkout / "tests" / "cells" / "__init__.py", "")
        _write(self.checkout / "tests" / "cells" / "certify_run.py", CELL_RUNNER)
        self.pins = self.checkout / "agent_comms" / "runtime_pins.json"
        self.identity = self.checkout / "agent_comms" / "code_identity.py"
        self.before = (self.pins.read_bytes(), self.identity.read_bytes())

        # The inputs a relative argument must reach, and same-named decoys in
        # the directory make is started from.
        _bundle(self.checkout / "bundles" / "codex", "9.9.9")
        _cert_home(self.checkout / "certs" / "codex")
        _bundle(self.elsewhere / "bundles" / "codex", "6.6.6")
        _cert_home(self.elsewhere / "certs" / "codex")

        # What must never be imported: a package and a cell runner of the same
        # names, reachable only through PYTHONPATH.
        self.shadow = self.base / "shadow"
        self.shadow_marker = self.base / "shadow-ran"
        marker = f"open({str(self.shadow_marker)!r}, 'a').write('ran\\n')\n"
        _write(self.shadow / "agent_comms" / "__init__.py", marker)
        _write(self.shadow / "tests" / "__init__.py", marker)
        _write(self.shadow / "tests" / "cells" / "__init__.py", marker)
        _write(self.shadow / "tests" / "cells" / "certify_run.py", marker)

        self.bin = self.base / "bin"
        _write(self.bin / "uv", FAKE_UV, executable=True)
        self.python = self.environment("prepared", self.checkout)

    def environment(self, name: str, installed_from: Path | None) -> Path:
        """A virtual environment whose ``agent_comms`` comes from ``installed_from``.

        Like the project's editable install, it exposes that one package and
        nothing else of the checkout: ``tests`` is importable only from the
        working directory.
        """
        root = self.base / "envs" / name
        venv.create(root, with_pip=False, symlinks=True)
        if installed_from is not None:
            editable = root / "editable"
            editable.mkdir()
            (editable / "agent_comms").symlink_to(installed_from / "agent_comms", target_is_directory=True)
            (site_packages,) = root.glob("lib/python*/site-packages")
            (site_packages / "editable-agent-comms.pth").write_text(f"{editable}\n")
        return root / "bin" / "python"

    def env(self, python: Path, **extra: str) -> dict[str, str]:
        env = {
            "PATH": os.pathsep.join([str(self.bin), os.environ.get("PATH", "")]),
            "HOME": str(self.home),
            "AGENT_COMMS_HOME": str(self.base / "runtime"),
            "FAKE_UV_LOG": str(self.uv_log),
            "FAKE_UV_PYTHON": str(python),
            TRACE_ENV: str(self.trace_path),
        }
        if "TMPDIR" in os.environ:
            env["TMPDIR"] = os.environ["TMPDIR"]
        env.update(extra)
        return env

    def hostile(self) -> dict[str, str]:
        """The six settings of a foreign project and interpreter the recipe must drop."""
        foreign = self.base / "foreign"
        foreign.mkdir(exist_ok=True)
        return {
            "UV_PROJECT_ENVIRONMENT": str(foreign / "env"),
            "VIRTUAL_ENV": str(foreign / "venv"),
            "UV_WORKING_DIR": str(foreign),
            "PYTHONPATH": str(self.shadow),
            "PYTHONHOME": str(foreign / "no-python-here"),
            "PYTHONSAFEPATH": "1",
        }

    def make(self, *variables: str, python: Path | None = None, **extra: str) -> subprocess.CompletedProcess[str]:
        """``make -C <checkout> certify`` from another directory, stdout to a file."""
        out = self.base / "make.out"
        with open(out, "w") as handle:
            result = subprocess.run(
                ["make", "-C", str(self.checkout), "certify", *variables],
                cwd=self.elsewhere,
                env=self.env(python or self.python, **extra),
                stdout=handle,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                timeout=120,
            )
        result.stdout = out.read_text()
        return result

    def trace(self, role: str) -> list[dict]:
        if not self.trace_path.exists():
            return []
        records = [json.loads(line) for line in self.trace_path.read_text().splitlines()]
        return [record for record in records if record["role"] == role]

    def uv_calls(self, kind: str) -> list[str]:
        prefix = kind + "="
        return [line[len(prefix):] for line in self.uv_log.read_text().splitlines() if line.startswith(prefix)]

    def pinned(self) -> dict:
        return json.loads(self.pins.read_text())["runtimes"]["codex"]["platforms"]

    def record(self, version: str) -> dict:
        path = self.checkout / "local" / "certifications" / f"codex-{version}-{PLATFORM}.json"
        return json.loads(path.read_text())

    def assert_untouched(self) -> None:
        self.assertEqual((self.pins.read_bytes(), self.identity.read_bytes()), self.before)
        self.assertFalse((self.checkout / "local" / "certifications" / "pending-restore.json").exists())

    def assert_ran_from_the_checkout(self, records: list[dict], python: Path) -> None:
        for record in records:
            with self.subTest(role=record["role"]):
                self.assertEqual(record["executable"], str(python))
                self.assertEqual(record["package"], str(self.checkout / "agent_comms"))
        self.assertFalse(self.shadow_marker.exists(), "the shadow package was imported")

    def assert_children_import_from_the_checkout(self, records: list[dict]) -> None:
        """Each child runs in the checkout and takes its imports from there."""
        for record in records:
            with self.subTest(role=record["role"]):
                self.assertEqual(record["cwd"], str(self.checkout))
                self.assertEqual(record["env"], dict.fromkeys(PYTHON_OVERRIDES))
                self.assertEqual((record["isolated"], record["safe_path"]), (0, False))
                self.assertIn(record["path0"], ("", str(self.checkout)))

    def test_make_from_another_directory_certifies_the_checkout(self) -> None:
        result = self.make(
            "RUNTIME=codex", "CERTIFY_ARGS=--cert-home certs/codex --bundle bundles/codex", **self.hostile()
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"certify: codex 9.9.9 certified on {PLATFORM}", result.stdout)
        # The recipe: uv starts in the checkout with none of the six settings,
        # and is given the checkout as its project and the driver by full path.
        self.assertEqual(self.uv_calls("cwd"), [str(self.checkout)])
        self.assertEqual(
            self.uv_calls("env"), [f"{name}=<unset>" for name in (*UV_OVERRIDES, *PYTHON_OVERRIDES)]
        )
        self.assertEqual(
            self.uv_calls("arg"),
            [
                "run", "--project", str(self.checkout), "--frozen", "--extra", "test",
                "python", "-I", str(self.checkout / "release" / "certify.py"),
                "--runtime", "codex", "--cert-home", "certs/codex", "--bundle", "bundles/codex",
            ],
        )
        # The parent, both cell runs and all three digest runs: one
        # interpreter, the checkout's package.
        parent, cells, digests = self.trace("parent"), self.trace("cells"), self.trace("digest")
        self.assertEqual((len(parent), len(cells), len(digests)), (1, 2, 3))
        self.assert_ran_from_the_checkout([*parent, *cells, *digests], self.python)
        self.assertEqual(parent[0]["isolated"], 1)
        # The digest is computed once (its output captured) and checked twice.
        self.assertEqual(sorted(record["stdout_is_pipe"] for record in digests), [False, False, True])
        self.assert_children_import_from_the_checkout([*cells, *digests])
        for record in cells:
            self.assertEqual(record["pinned"][PLATFORM]["version"], "9.9.9")
            self.assertTrue(record["journal"])
            self.assertEqual(record["cert"]["AGENT_COMMS_TEST_CERT"], "1")
            # Relative inputs are the checkout's, not the caller's decoys.
            self.assertEqual(
                record["cert"]["AGENT_COMMS_TEST_CODEX_CERT_HOME"], str(self.checkout / "certs" / "codex")
            )
        self.assertEqual(
            [record["targets"] for record in cells],
            [
                ["tests.cells.test_cell_codex", "tests.cells.test_adapter_codex"],
                ["tests.cells.test_cell_version_drift.CellVersionDriftTest.test_codex_version_has_not_drifted"],
            ],
        )
        self.assertEqual(self.pinned()[PLATFORM]["version"], "9.9.9")
        self.assertEqual(self.record("9.9.9")["cert_home"], str(self.checkout / "certs" / "codex"))
        self.assertFalse((self.checkout / "local" / "certifications" / "pending-restore.json").exists())
        self.assertFalse((self.elsewhere / "local").exists())

    def test_absolute_inputs_elsewhere_and_the_interpreter_choice_are_passed_on(self) -> None:
        bundle = _bundle(self.elsewhere / "other bundle", "7.7.7")
        cert_home = _cert_home(self.elsewhere / "other cert")

        result = self.make(
            "RUNTIME=codex", "PYTHON=/opt/py thon/3.99", f'CERTIFY_ARGS=--cert-home "{cert_home}" --bundle "{bundle}"'
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.uv_calls("arg"),
            [
                "run", "--project", str(self.checkout), "--python", "/opt/py thon/3.99", "--frozen", "--extra", "test",
                "python", "-I", str(self.checkout / "release" / "certify.py"),
                "--runtime", "codex", "--cert-home", str(cert_home), "--bundle", str(bundle),
            ],
        )
        self.assertEqual(self.pinned()[PLATFORM]["version"], "7.7.7")
        self.assertEqual(self.record("7.7.7")["cert_home"], str(cert_home))

    def test_a_failed_cell_restores_both_files(self) -> None:
        (self.checkout / "fail-cells").write_text("")

        result = self.make("RUNTIME=codex", "CERTIFY_ARGS=--cert-home certs/codex --bundle bundles/codex")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("certify: REFUSED: cells did not all pass; pin restored", result.stderr)
        # The cells did run against the candidate pin, from the checkout.
        (cells,) = self.trace("cells")
        self.assertEqual(cells["pinned"][PLATFORM]["version"], "9.9.9")
        self.assert_ran_from_the_checkout([cells], self.python)
        self.assert_untouched()

    def test_an_install_from_elsewhere_is_refused_before_anything_is_touched(self) -> None:
        stale = self.base / "old checkout"
        shutil.copytree(self.checkout / "agent_comms", stale / "agent_comms")
        stale_ran = self.base / "stale-ran"
        (stale / "agent_comms" / "__init__.py").write_text(f"open({str(stale_ran)!r}, 'a').write('ran\\n')\n")
        cases = {
            "stale": (self.environment("stale", stale), str(stale / "agent_comms")),
            "none": (self.environment("bare", None), "nowhere"),
        }
        for name, (python, found) in cases.items():
            with self.subTest(install=name):
                result = self.make(
                    "RUNTIME=codex", "CERTIFY_ARGS=--cert-home certs/codex --bundle bundles/codex", python=python
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    f"certify: REFUSED: this interpreter ({python}) would import agent_comms from {found}, "
                    f"not from {self.checkout / 'agent_comms'}",
                    result.stderr,
                )
                self.assertIn(f"remove {self.checkout / '.venv'} and run it again", result.stderr)
                # Refused before the lock, the journal, the cert home or any package code.
                self.assertFalse((self.checkout / "local").exists())
                self.assertFalse(self.trace_path.exists())
                self.assertFalse(stale_ran.exists(), "the stale package was imported")
                self.assert_untouched()

    def test_the_driver_itself_ignores_python_overrides_and_keeps_them_from_its_children(self) -> None:
        # Without the recipe's unset: the driver under -I, started elsewhere.
        overrides = {name: value for name, value in self.hostile().items() if name in PYTHON_OVERRIDES}
        result = subprocess.run(
            [
                str(self.python), "-I", str(self.checkout / "release" / "certify.py"),
                "--runtime", "codex", "--cert-home", "certs/codex", "--bundle", "bundles/codex",
            ],
            cwd=self.elsewhere,
            env=self.env(self.python, **overrides),
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        parent, cells, digests = self.trace("parent"), self.trace("cells"), self.trace("digest")
        self.assertEqual((len(parent), len(cells), len(digests)), (1, 2, 3))
        self.assert_ran_from_the_checkout([*parent, *cells, *digests], self.python)
        self.assert_children_import_from_the_checkout([*cells, *digests])
        self.assertEqual(self.pinned()[PLATFORM]["version"], "9.9.9")
        self.assertEqual(self.record("9.9.9")["cert_home"], str(self.checkout / "certs" / "codex"))


if __name__ == "__main__":
    unittest.main()
