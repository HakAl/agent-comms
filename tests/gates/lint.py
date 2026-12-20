#!/usr/bin/env python3
"""Lint gate: ruff must report no findings.

Ruff runs at a pinned version (through ``uvx``; ``RUFF`` names another
command) over the whole checkout with the rules selected in pyproject.toml.
Any finding fails the gate.

The gate also requires every GitHub Action used by the workflows to be
pinned to a full commit SHA with a trailing version comment, so a moved or
missing tag can neither break nor silently change CI.

Run through ``make lint``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
RUFF_VERSION = "0.16.8"
RUFF_ENV = "RUFF"
WORKFLOWS_DIR = Path(".github") / "workflows"
# ``uses: owner/repo[/path]@<40-hex>  # vN[.N.N]``; local ``./`` actions are exempt.
USES_LINE = re.compile(r"^\s*-?\s*uses:\s*(?P<ref>\S+)(?P<rest>.*)$")
PINNED_REF = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s*#\s*v\d+(?:\.\d+)*\s*$")


def workflow_pin_findings(repo: Path) -> list[str]:
    """Every ``uses:`` in the workflows must be ``@<sha>`` with a ``# vN`` comment."""
    findings = []
    workflows = repo / WORKFLOWS_DIR
    if not workflows.is_dir():
        return findings
    for path in sorted(list(workflows.glob("*.yml")) + list(workflows.glob("*.yaml"))):
        rel = path.relative_to(repo).as_posix()
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            match = USES_LINE.match(line)
            if match is None:
                continue
            ref = match.group("ref").strip("'\"")
            if ref.startswith("./"):
                continue
            if not PINNED_REF.match(ref):
                findings.append(f"{rel}:{number}: not pinned to a commit SHA: {ref}")
            elif not VERSION_COMMENT.match(match.group("rest")):
                findings.append(f"{rel}:{number}: SHA pin lacks a `# vN` version comment: {ref}")
    return findings


def ruff_command() -> list[str]:
    override = os.environ.get(RUFF_ENV)
    if override:
        return shlex.split(override)
    return ["uvx", f"ruff@{RUFF_VERSION}"]


def run_ruff(repo: Path) -> list[dict]:
    result = subprocess.run(
        [*ruff_command(), "check", "--output-format", "json", "--exit-zero", "."],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ruff failed: {result.stderr.strip()}")
    return json.loads(result.stdout or "[]")


def describe(findings: Sequence[dict], *, repo: Path) -> list[str]:
    """One ``path:line: rule message`` line per finding, in path and line order."""
    lines = []
    for finding in findings:
        path = os.path.relpath(finding["filename"], repo).replace(os.sep, "/")
        row = (finding.get("location") or {}).get("row", 0)
        lines.append((path, row, f"{path}:{row}: {finding['code']} {finding.get('message', '')}".rstrip()))
    return [line for _, _, line in sorted(lines)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=str(REPO_ROOT))
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    pins = workflow_pin_findings(repo)
    if pins:
        print(f"FAIL lint: {len(pins)} unpinned GitHub Action(s)")
        for line in pins:
            print(f"  {line}")
        return 1

    findings = describe(run_ruff(repo), repo=repo)
    if findings:
        print(f"FAIL lint: {len(findings)} ruff finding(s)")
        for line in findings:
            print(f"  {line}")
        return 1
    print("PASS lint (0 findings; actions pinned)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"FAIL lint: {exc}", file=sys.stderr)
        raise SystemExit(1)
