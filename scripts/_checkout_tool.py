"""Run a checkout-only script with the editable package belonging to this checkout."""

import importlib.util
import os
from pathlib import Path
import runpy
import shutil
import sys


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    selected = sys.argv[1] == "--selected"
    if selected:
        del sys.argv[1]
    script = sys.argv[1]
    spec = importlib.util.find_spec("agent_comms")
    if spec and spec.origin and Path(spec.origin).resolve() == root / "agent_comms" / "__init__.py":
        # Digest and cell subprocesses must also start in this interpreter's environment.
        for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH"):
            os.environ.pop(name, None)
        del sys.argv[0]
        return runpy.run_path(script)["main"]()

    if selected:
        raise SystemExit(f"Checkout environment does not import agent_comms from {root}. "
                         "Run uv sync --extra test --reinstall-package agent-comms there.")

    python = root / ".venv" / "bin" / "python"
    args = ["-I", __file__, "--selected", *sys.argv[1:]]
    if python.is_file():
        os.execv(python, [str(python), *args])

    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit(f"Cannot find the checkout environment at {python}. Run uv sync --extra test in {root}.")
    env = os.environ.copy()
    for name in ("UV_PROJECT_ENVIRONMENT", "UV_WORKING_DIR", "VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    os.execve(uv, [uv, "run", "--project", str(root), "--frozen", "--extra", "test", "python", *args], env)


if __name__ == "__main__":
    raise SystemExit(main())
