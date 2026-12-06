import tests.isolation  # noqa: F401

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv


ROOT = Path(__file__).resolve().parents[2]


class CheckoutToolTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.checkout = self.base / "tool checkout"
        self.caller = self.base / "caller repo"
        self.caller.mkdir()
        scripts = self.checkout / "scripts"
        scripts.mkdir(parents=True)
        for name in ("guarded-push", "certify.py", "_checkout_tool.py"):
            shutil.copy2(ROOT / "scripts" / name, scripts / name)
        package = self.checkout / "agent_comms"
        shutil.copytree(ROOT / "agent_comms", package, ignore=shutil.ignore_patterns("__pycache__"))
        # Record which package and interpreter the actual command loaded.
        with (package / "__init__.py").open("a") as f:
            f.write("\nimport os, sys, json\nfrom pathlib import Path\n"
                    "Path(os.environ['CHECKOUT_TRACE']).write_text(json.dumps([__file__, sys.executable]))\n")

        self.python = self.make_env(self.checkout / ".venv", self.checkout)
        self.foreign_python = self.make_env(self.caller / ".venv", self.caller)
        foreign_package = self.caller / "agent_comms"
        foreign_package.mkdir()
        (foreign_package / "__init__.py").write_text('raise AssertionError("loaded foreign package")\n')
        self.trace = self.base / "trace.json"
        self.env = dict(os.environ, CHECKOUT_TRACE=str(self.trace), PYTHONPATH=str(self.caller),
                        VIRTUAL_ENV=str(self.foreign_python.parent.parent),
                        UV_PROJECT_ENVIRONMENT=str(self.foreign_python.parent.parent))

    def make_env(self, directory, source):
        venv.EnvBuilder(with_pip=False, symlinks=True).create(directory)
        python = directory / "bin" / "python"
        site = subprocess.check_output(
            [python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True
        ).strip()
        (Path(site) / "checkout.pth").write_text(f"{source}\n")
        return python

    def invoke(self, *args):
        return subprocess.run(args, cwd=self.caller, env=self.env, text=True,
                              capture_output=True, timeout=30)

    def assert_binding(self, python):
        self.assertEqual(json.loads(self.trace.read_text()),
                         [str(self.checkout / "agent_comms" / "__init__.py"), str(python)])

    def test_direct_guarded_push_preserves_caller_repo_and_refuses_without_approval(self):
        subprocess.run(["git", "init", "-q", self.caller], check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "-q", "--allow-empty", "-m", "fixture"], cwd=self.caller, check=True)
        subprocess.run(["git", "remote", "add", "origin", str(self.base / "local-remote")],
                       cwd=self.caller, check=True)
        self.env["PATH"] = str(self.foreign_python.parent) + os.pathsep + self.env["PATH"]
        reply = self.invoke(self.checkout / "scripts" / "guarded-push")
        self.assertEqual(reply.returncode, 1, reply.stderr)
        self.assertIn("guarded-push: refused: no matching push approval record", reply.stderr)
        self.assert_binding(self.python)

    def test_certify_keeps_relative_cert_home_and_compatible_interpreter(self):
        other = self.make_env(self.base / "selected env", self.checkout)
        reply = self.invoke(other, self.checkout / "scripts/certify.py",
                            "--runtime", "codex", "--cert-home", "missing login")
        self.assertEqual(reply.returncode, 1, reply.stderr)
        self.assertIn(f"{self.caller / 'missing login'} has no auth.json", reply.stderr)
        self.assertTrue((self.checkout / "local/certifications/certify.lock").is_file())
        self.assert_binding(other)

    def test_stale_checkout_environment_is_refused_once(self):
        self.python.parent.parent.rename(self.base / "old-env")
        self.foreign_python.parent.parent.rename(self.checkout / ".venv")
        reply = self.invoke(sys.executable, self.checkout / "scripts/guarded-push", "--help")
        self.assertNotEqual(reply.returncode, 0)
        self.assertIn("Run uv sync", reply.stderr)
        self.assertFalse(self.trace.exists())

    def test_unprepared_checkout_scopes_uv_to_the_script(self):
        prepared = self.base / "prepared"
        self.python.parent.parent.rename(prepared)
        uv = self.base / "uv"
        uv.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\nfrom pathlib import Path\n"
            "if 'UV_WORKING_DIR' in os.environ: os.chdir(os.environ['UV_WORKING_DIR'])\n"
            "Path('uv-call.json').write_text(json.dumps([sys.argv[1:], os.environ.get('UV_PROJECT_ENVIRONMENT'), "
            "os.environ.get('VIRTUAL_ENV')]))\n"
            f"python = {str(prepared / 'bin/python')!r}\n"
            "os.execv(python, [python, *sys.argv[sys.argv.index('python') + 1:]])\n"
        )
        uv.chmod(0o755)
        self.env["PATH"] = os.pathsep.join((str(self.base), str(self.foreign_python.parent)))
        self.env["UV_WORKING_DIR"] = str(self.base)
        relative_script = os.path.relpath(self.checkout / "scripts/certify.py", self.caller)
        reply = self.invoke(self.foreign_python, relative_script, "--help")
        self.assertEqual(reply.returncode, 0, reply.stderr)
        args, project_env, active_env = json.loads((self.caller / "uv-call.json").read_text())
        self.assertEqual(args[:7], ["run", "--project", str(self.checkout), "--frozen", "--extra", "test", "python"])
        self.assertIsNone(project_env)
        self.assertIsNone(active_env)
        self.assert_binding(prepared / "bin/python")
