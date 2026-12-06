"""Keeping what operator shell startup files export out of a Claude worker's commands.

A Claude worker keeps the operator's ``HOME``. Claude Code starts three kinds
of shell there (observed with 2.1.310):

- a probe, ``<shell> -c env``, and one shell per Bash command. Both get a
  socket on stdin. bash loads ``.bashrc`` for a plain ``bash -c`` whose stdin
  is a socket while the shell level is below 2 (its remote-shell rule), and
  the worker environment carries no ``SHLVL``, so without a pin every command
  ran ``.bashrc`` and inherited what it exports;
- a snapshot, ``<shell> -c -l`` with an explicit ``source`` of
  ``$HOME/.bashrc`` (``.zshrc`` for zsh), taken once per run. It records
  functions, aliases and shell options, which Claude replays ahead of every
  command. No setting turns it off and it does not consult ``ZDOTDIR``.

The snapshot is Claude Code's own and is left alone: shell configuration is
wanted, the exported environment is not. A worker launch therefore pins

- ``SHLVL`` = ``1``: the shells Claude starts are at level 2, so bash's
  remote-shell rule does not apply;
- ``BASH_ENV`` and ``ENV`` empty: no file is named for a non-login shell to
  load;

and keeps the worker's own empty ``ZDOTDIR``, which is what stops zsh reading
``.zshenv`` for those shells.

Claude applies the ``env`` of its settings layers after the launch
environment, so a project ``.claude/settings.json`` could replace any of
these. The pins and the ``ZDOTDIR`` therefore ride twice: in the launch
environment, and as ``env`` in the ``--settings`` value the adapter renders
for every run, which outranks user, project and local settings files. Managed
settings outrank it and are outside this.

This is launch hygiene for the shells the runtime creates, not a read
boundary. A shell the worker starts itself as ``bash -l`` or ``bash -i``
still reads the files in ``HOME``. Certification rechecks the behavior
against the pinned build (``tests/cells/test_cell_claude.py``).
"""

from __future__ import annotations

import json
import os
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

# These pins apply both during Claude startup and to the shells it starts.
PINNED_ENV = {"BASH_ENV": "", "ENV": "", "SHLVL": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
SETTINGS_OPTION = "--settings"
# Bound the local copy made before the supervised worker and its TTL start.
MAX_INSTRUCTION_BYTES = 1024 * 1024


def settings_option_problem(args: list[str]) -> str | None:
    """Why ``args`` do not carry exactly one adapter-owned settings value.

    The adapter renders the value after the one ``--settings`` token. A second
    token or the joined ``--settings=`` form would hand Claude a settings
    value the adapter did not render."""
    joined = [arg for arg in args if arg.startswith(SETTINGS_OPTION + "=")]
    if joined:
        return f"the joined form {SETTINGS_OPTION}=..."
    count = args.count(SETTINGS_OPTION)
    if count != 1:
        return f"{count} {SETTINGS_OPTION} options, expected exactly one"
    if args.index(SETTINGS_OPTION) + 1 >= len(args):
        return f"no value after {SETTINGS_OPTION}"
    return None


def with_run_env(settings: str, zdotdir: str) -> str:
    """``settings`` (the rendered ``--settings`` JSON) with the pins and this
    run's own ``ZDOTDIR`` as its ``env``."""
    value = json.loads(settings)
    value["env"] = {**PINNED_ENV, "ZDOTDIR": zdotdir}
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def snapshot_instructions(project: Path, destination: Path) -> Path | None:
    """Copy the first root instruction file using the opened project's directory fd.

    Registered project roots are canonical absolute paths. Opening each component
    relative to its parent also keeps a renamed ancestor from redirecting a read.
    """
    if not project.is_absolute() or ".." in project.parts:
        raise ValueError("Claude worker project root must be a canonical absolute path")
    # Traverse known names without requesting permission to list the directory.
    if sys.platform == "darwin":
        # Darwin's sys/fcntl.h defines O_SEARCH as O_EXEC (0x40000000) | O_DIRECTORY.
        # Python builds targeting an older SDK may omit the name.
        search = getattr(os, "O_SEARCH", 0x40000000 | os.O_DIRECTORY)
    else:
        search = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))
    dir_flags = search | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as opened:
        parent = os.open(project.anchor, dir_flags)
        opened.callback(os.close, parent)
        for part in project.parts[1:]:
            parent = os.open(part, dir_flags, dir_fd=parent)
            opened.callback(os.close, parent)
        for name in ("CLAUDE.md", "AGENTS.md"):
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            except FileNotFoundError:
                continue
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f"Claude worker instructions {name} must be a single-link regular file")
                if info.st_size > MAX_INSTRUCTION_BYTES:
                    raise ValueError(f"Claude worker instructions {name} exceed {MAX_INSTRUCTION_BYTES} bytes")
                with os.fdopen(fd, "rb", closefd=False) as source:
                    content = source.read(info.st_size + 1)
                if len(content) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
                    raise ValueError(f"Claude worker instructions {name} changed during dispatch; retry")
                with destination.open("xb") as snapshot:
                    snapshot.write(content)
            finally:
                os.close(fd)
            return destination
    return None
