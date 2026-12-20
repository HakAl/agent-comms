from __future__ import annotations

import sys
from pathlib import Path

from ... import push_approval
from ...review import ReviewError
from ...schema import ValidationError
from .._helpers import CommandStatus

NAME = "guarded-push"
NEEDS_STORE = False
NEEDS_DB_PATH = False


def register(subparsers) -> None:
    parser = subparsers.add_parser(NAME, help="Push a Git ref with a matching signed approval")
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--ref", help="Full Git ref to push (defaults to the current branch)")
    parser.add_argument("--record", type=Path, help="Verify this approval record instead of searching")


def handle(_store, args) -> CommandStatus:
    try:
        return CommandStatus(push_approval.guarded_push(args.repo.resolve(), args.remote, args.ref, args.record))
    except (ReviewError, ValidationError) as exc:
        print(f"guarded-push: refused: {exc}", file=sys.stderr)
        return CommandStatus(1)
