# Contributing

The goal is a system an agent can set up and operate for its user, with useful
failure reports and little maintainer intervention. [The README](README.md)
describes what the checkout does today, [the roadmap](docs/ROADMAP.md) what
remains before a release, and [AGENTS.md](AGENTS.md) how to work on it.

Contributions can be small: a reproducible failure, a Linux test result, a
better agent instruction, or one reviewed implementation slice. Nothing
outside this repository is a prerequisite.

## Development setup and tests

Use CPython 3.11 or 3.14 (the tested interpreters; other versions below),
Git, and `uv`. From a development checkout:

```sh
uv sync --extra test
make test
make hooks
```

`make test` runs the whole isolated suite with the pinned test dependencies;
the direct form is `uv run --frozen --extra test python -m unittest discover
-s tests -t .`.

CI and `make preverify` run the full suite on CPython 3.11 and 3.14. CI
also checks the frozen checkout install on macOS with CPython 3.15. To run
the suite with a CI-tested interpreter on a machine that lacks one, use
`uv sync --python 3.14 --extra test`. uv downloads that interpreter.

Importing the `tests` package moves the process into a scratch home before
any `agent_comms` module loads. It points `HOME` and
`AGENT_COMMS_SUPERVISOR_ROOT` at fresh temporary directories, drops every
ambient `AGENT_COMMS_*` override plus `CODEX_HOME`, `CLAUDE_CONFIG_DIR` and
the XDG variables, and refuses to run if a home-derived path still resolves
into the real `~/.agent-comms`. The scratch directories are removed at exit.
This holds for every invocation: discovery with `tests` or `tests/substrate`
as the top-level directory, a single module such as
`python -m unittest tests.substrate.test_store`, or a run started by an
agent. Every test module starts with `import tests.isolation`, which imports
the `tests` package (and so runs the guard) first even when discovery would
not load that package itself; a test that enforces this line is in
`tests/substrate/test_isolation.py`, next to the guard's other tests. Running a test file directly as a script fails loudly instead
of running unisolated. The guard is `tests/isolation.py`.

The guard also replaces a terminal on stdin with the null device, so a
command that prompts when stdin is a terminal takes its non-interactive path
under test and no test waits on a keyboard. A stdin that is not a terminal is
left as given.

Four switches exist. `AGENT_COMMS_TEST_KEEP_SCRATCH=1` keeps the scratch
directories and prints their paths, which shows what a run would have written
under a real home. `AGENT_COMMS_TEST_KEEP_STDIN=1` leaves a terminal on stdin,
for a debugger. `AGENT_COMMS_TEST_CERT=1` is certification mode, set by
`make certify` (see "Runtime pins"): isolation stays on, the scratch home
sits under a directory short enough for a control socket, and the cert login
and cert custody copy reach the cells as `AGENT_COMMS_TEST_<RUNTIME>_CERT_HOME`
and `AGENT_COMMS_TEST_<RUNTIME>_VERSIONS_DIR` (`CODEX` or `CLAUDE`).
`AGENT_COMMS_TEST_LIVE_HOME=1` disables isolation. It is for cell runs that
must use the real home, such as the probe of the real protected supervisor
root. Set it from your own shell, never from an agent.
The guard refuses either of the last two unless every target on the command
line is under `tests/cells`, so the substrate suite never runs against a
real home. Without a login the cell tests skip. Other skip reasons include
a missing certified pin for the platform, no `git`, `codex` or `bash` on
`PATH`, no `/bin/zsh`, no passwd database, an old SQLite, an `AF_UNIX` bind the OS
sandbox denies, or running as root; the skip message names the cause. A
skip is reported as a skip, never as a pass.

The full suite exercises an MCP client subprocess; it does not require a
Claude/Codex account. Do not delete or reset live data to make tests pass.

The docs are under test too. `tests/substrate/test_docs_commands.py` reads
every fenced `sh` or `bash` block in README.md, CONTRIBUTING.md, AGENTS.md and
`docs/*.md`, parses each `agent-comms`, `agent-comms-mcp`,
`agent-comms-monitor` and `agent-comms-seat` command against the real
parser (and the command's preflight rules), and requires its command path
(`admin <verb>` included) to be exercised: run by a test (a `cli.run`,
`main` or `python -m agent_comms.<module>` call found in the test's AST,
with the argv it passes; a string that merely mentions the subcommand is not
evidence) or by `tests/integration/install-smoke.sh`. `make <target>` must name
a Makefile target. When a doc change fails it, add the test or walkthrough
step that exercises the command, or correct the doc; the test has no
exception list.

## Gates

Run `make gate` before any push. It runs, in order, the five checks that a
public push must pass; each can also run on its own. `make help` lists them.
The checks exist to keep personal data and secrets out of a public
repository, so they have to run before a push, not after: once a commit is
on GitHub, a finding is a leak report, not a block.

| Target | What it checks | Needs |
|---|---|---|
| `make hygiene` | Every tracked file, and every commit beyond `origin/main` (message, author and committer identities, added diff lines, files added or changed), for personal paths, email addresses, machine hostnames, key and token material, and the tracked layout (nothing under `data/`, `logs/`, `local/`, only `*.example*` under `config/`, no `.env` files, no binaries outside the allowlist). Nothing new may be tracked under `scripts/` either; that is checked on the tracked files only, so moving a misplaced script is enough. Commit identities must use an `example.*`, `noreply` or reserved-domain address. | git |
| `make lint` | ruff (pinned through `uvx`; `RUFF=<command>` names another) over the checkout; any finding fails. Also fails when a GitHub Action in `.github/workflows/` is not pinned to a full commit SHA with a `# vN` version comment. | uv |
| `make test` | The isolated suite with the pinned test extra. `PYTHON=3.11` selects an interpreter. | uv |
| `make preverify` | A fresh clone of HEAD under `local/preverify/`, the suite on Python 3.11 and 3.14, then lint and hygiene inside the clone. Refuses a dirty tree unless `PREVERIFY_ARGS=--allow-dirty`. | uv, network for missing interpreters |
| `make install-smoke` | Exports HEAD under `local/install-smoke/`, builds a wheel with `uv build`, deletes the export, installs the wheel with `uv tool install` into a tool directory and `HOME` whose paths contain a space, then from a directory outside the checkout: `agent-comms setup` with the fake runtime and no client seats, `agent-comms doctor` exiting 0 with no fixes, `agent-comms demo` ending closed/satisfied with a threaded reply and a clean `doctor` after it, a mailbox exchange through `agent-comms-mcp` over stdio, a dispatch to the fake worker, `agent-comms-monitor --once`, `agent-comms wait` for the reply, `dispatch-status` showing the closed row, and a final `agent-comms doctor` that must exit 3 with the exited once-only monitor as its only failing check. `agent-comms version` must report git fields `unknown`. The scratch root is removed unless `INSTALL_SMOKE_KEEP=1`. | uv, git |
| `make claude-seat` | Not part of `make gate`. Under a scratch `HOME` and runtime root (`local/claude-seat/`, or `CLAUDE_SEAT_SCRATCH`), builds an integration checkout with a linked worktree, then from the worktree: `agent-comms setup` with the fake runtime and the claude client, `doctor` exiting 0 with the Claude seat check ok, `bind-seat` again rewriting nothing, `agent-comms-seat` starting its command without a warning, and `claude mcp get agent-comms` resolving the server. This is the check the 0.2.0 walkthrough could not get clean (ac-6k7); it runs the checkout's `.venv` against the real `claude` on `PATH` and needs no login. `CLAUDE_SEAT_REQUIRE_PIN=1` (set in CI) refuses a `claude` whose version or digest is not the pin's. The scratch directory is removed on pass and kept on failure. | uv, git, claude |
| `make service-live` | Not part of `make gate`, because it loads a real user service: a launchd agent in your login session on macOS, a systemd user unit on Linux. Under a throwaway runtime root in `local/sl/` (so the service's name carries that root's suffix and cannot collide with an install you use), whose directory name holds a space, a percent sign and a dollar sign, it runs `agent-comms service install`, waits for a fresh heartbeat from the service's own pid, reads the argv and environment the process actually got, reinstalls with a program that first starts a detached stand-in for a worker supervisor, kills the monitor with SIGKILL and sees it restarted, then `stop` (stays stopped), `start`, `install` again and `uninstall`, checking after each that the stand-in is still alive and at the end that no unit file and no loaded service remain. It cleans up on failure too. | uv, launchd or a systemd user manager |

Hygiene has two optional inputs. A maintainer may keep private word and
fragment lists in `local/gates/private-words.txt` and
`local/gates/private-fragments.txt` (gitignored; another directory through
`GATES_PRIVATE_DIR`). When they are absent the gate prints a skip and still
runs every public check, so a contributor never needs them. `GATES_BASE`
overrides the commit range base. A line that must contain something
token-shaped, such as a test value, carries the marker `hygiene:allow`
in a comment; the marker exempts that line from the pattern checks only,
never from the private lists.

### The pre-push hook

`make hooks` installs the pre-push hook for the repository and all of its
worktrees: a small regular file in the repository's hooks directory that, at
each push, runs `.githooks/pre-push` from the worktree that is pushing. It
names no checkout, so it keeps working when the worktree it was installed
from is removed, and a worktree at a revision from before the hook moved
runs that revision's `scripts/hooks/pre-push`. Other hooks in that directory
are left alone, and a `pre-push` you put there yourself, as a file or a link,
is not overwritten.

If your clone already had the hook, run `make hooks` once more after pulling
this change. Earlier versions installed a symlink to `scripts/hooks/pre-push`
of one checkout; pulling does not change that link. It still works for now
through a forwarder left at that path, and it will stop working when
`scripts/` is removed. If you set `core.hooksPath`, Git ignores the installed
entry: have your own `pre-push` there run `.githooks/pre-push` of the pushing
worktree.

On every `git push` the hook
runs hygiene on exactly the commits the push would publish (the remote
branch's current commit is the range base; a new branch falls back to
`origin/main`) and then lint, and refuses the push when either fails. It
runs them as `make hygiene` and `make lint`, so an installed hook keeps
working when the gate programs move. The
test suite and preverify are not in the hook; they take minutes and `make
gate` remains the full check. The hook scans the checkout, so the pushed
branch must be the checked-out one, and pushing another branch is refused
with a message rather than scanned wrongly. Deletions and tags are not
scanned. `git push --no-verify` bypasses it; do not do that for a public
remote. A global `core.hooksPath` that dispatches to `.git/hooks` keeps
working, since the hook is installed there rather than by changing the
config.

The GitHub Actions workflow `.github/workflows/gate.yml` runs hygiene, lint,
the test matrix, install-smoke, claude-seat and a checkout install on every
pull request and push to `main`. It is a mirror of the local gates on fresh runners (minus
preverify, since CI already is a fresh clone), not a gate in front of the
push: a failure there means something already public needs fixing. Hygiene and
lint run on Ubuntu, install-smoke on macOS (Python 3.14) and Ubuntu (Python
3.11), and the test matrix, claude-seat and the checkout install (Python
3.15) on macOS. GitHub sometimes has no
macOS runner to give and cancels the queued jobs, which marks the run failed
although no step ran; wait for the run to finish, then use "Re-run failed
jobs". The
`test-linux` job runs the suite on Ubuntu (Python 3.14) as a required job.
The Linux runtime pins are Codex and Claude on `linux-aarch64`, certified
in a Debian 13 VM; the runner is `linux-x86_64`, which has no pin, so the live
cells and the drift cell skip
there with the `PlatformNotCertified` text, and the hermetic tests that
build a stub binary named after the pinned version get a pin table entry
for the host from `tests/hermetic_pins.py` (applied per test class through
`AGENT_COMMS_RUNTIME_PINS`, never process-wide, and never under
`AGENT_COMMS_TEST_CERT=1`). The
claude-seat job installs Claude Code at the version pinned
in `agent_comms/runtime_pins.json` with the official installer, so it also
re-checks the pinned client's behavior on every change. The test,
test-linux and claude-seat jobs
also prove the suite's isolation: `make leftovers-before` takes a
snapshot of `HOME` and the checkout, and `make leftovers-after` fails the job
if the run added anything to either (bytecode caches excepted) or wrote under
`~/.agent-comms`, `~/.codex` or `~/.claude`. The same two commands work
around a local `make test`; on a machine with a live deployment the
protected-root part reports that deployment's own writes, so the CI run is
the authoritative one. Skipped tests appear in the unittest summary as
`OK (skipped=N)`.

## Runtime pins

`agent_comms/runtime_pins.json` records which runtime versions the gated
cells certified, and it ships inside the wheel. It is schema 2: for each
runtime a `boundary` (`exact` or `minor`, how strictly an installed version
must match) and `platforms`, a map from a platform key to the certified
`version`, the date it was certified (`certified_on`) and the `sha256` of
what runs under runtime custody: the Claude binary's file digest, or the
digest of the native Codex bundle (a canonical manifest of every file's
path, owner execute bit and sha256). A platform key is the OS
and CPU architecture as Python reports them, `<sys.platform>-<machine>`:
`darwin-arm64`, `darwin-x86_64`, `linux-x86_64`, `linux-aarch64`. On a
shell, `uname -m` prints the second half. `agent-comms version` prints the
key it resolved as `platform` and, under `platform_pins`, the certified
version per runtime for it, `null` where there is none. It also prints
`runtime_pins_path`, the manifest it read: the shipped file, or the one
named by `AGENT_COMMS_RUNTIME_PINS` (an absolute path; empty means unset),
which lets one process and its children resolve pins from another manifest.
The hermetic suite uses it on an uncertified host; production reads the
shipped file, and workers do not inherit it (spawned worker environments
drop every `AGENT_COMMS_*` variable).

An entry is a claim that the gated cells passed on that platform with that
version, so a platform is listed only with that evidence (see AGENTS.md).
The entries today: Codex and Claude, each on `darwin-arm64` and
`linux-aarch64` (the latter certified in a Debian 13 VM). `linux-x86_64` and
`darwin-x86_64` have none.
Where the manifest has no entry for the current platform every consumer of
a pin fails closed with one message that names the platform, the platforms
that are certified, and this section: a Claude dispatch refuses before it
touches the disk, `tests/cells/test_cell_version_drift.py` and the Claude
cells skip with that message, and the skip is reported as a skip. A
dispatch reads only its own runtime's pin, so the others keep working.

Workers never run a runtime from PATH. A Codex dispatch runs
`<runtime root>/runtime-custody/codex/<version>/bin/codex`, a copy of the
native bundle the npm install runs, and refuses before anything starts when
the copy is missing or its digest differs from the pin; a Codex self-update
changes only the architect's interactive `codex`. `agent-comms custody
codex` fills the copy from the install on PATH (`--from DIR` names a bundle
directory), refusing a version or build that is not the pinned one, and
`--replace` swaps out a copy that no longer matches. Setup runs it when the
team has a Codex worker; doctor's `runtime:codex` names it when the copy is
missing.

To certify a runtime on a platform that is not listed yet, or to re-certify
it after an upgrade, run in a checkout on that machine:

```sh
make certify RUNTIME=codex
make certify RUNTIME=claude
```

The target works from any directory as `make -C <checkout> certify ...`. It
runs `release/certify.py` in the checkout's own uv environment, whatever
virtual environment or `PYTHONPATH` the calling shell has, and refuses
before touching a pin or a login when that environment would import
`agent_comms` from anywhere but this checkout. A relative `--cert-home`,
`--bundle` or `--binary` in `CERTIFY_ARGS` is taken from the checkout root;
give an absolute path for anything elsewhere. `make certify` is the
interface: the earlier `python scripts/certify.py` is gone.

An agent or a dispatch may run it; it needs no live-home switch. It needs a
dedicated cert login at `<runtime root>/<runtime>-cert-home`, where the
runtime root is `AGENT_COMMS_HOME` or else `~/.agent-comms`
(`CERTIFY_ARGS="--cert-home DIR"` names another, never `~/.codex`,
`~/.claude` or the rest of the runtime root). If you also run another
agent-comms install from `~/.agent-comms`, set `AGENT_COMMS_HOME` for this
checkout to a home of its own; certify then refuses any cert home under
`~/.agent-comms`.

- For Codex, start with an empty cert home and run
  `CODEX_HOME=<runtime root>/codex-cert-home codex login` to create its own
  login. Certification writes refreshed tokens back to that login. If your
  cert home already links to your live login, choose a fresh directory, run
  the login command with that directory, and pass it to `--cert-home`.
- Claude: a token file. Run `claude setup-token`, then save the token it
  prints with
  `mkdir -p <runtime root>/claude-cert-home && (umask 077; pbpaste > <runtime root>/claude-cert-home/oauth-token)`.
  Before anything is pinned, certify runs the candidate binary's
  `auth status` under a scratch HOME and config dir, once without the token
  and once with it, and refuses unless only the token logs it in, so the
  cells cannot fall back on your own login. Each Claude cell then gets a
  fresh `CLAUDE_CONFIG_DIR` under its temp directory and the token as
  `CLAUDE_CODE_OAUTH_TOKEN`; nothing is written into the cert home or
  `~/.claude`. A worker's shell can read that variable, and the worker
  sandbox denies it the network; use the token only for certification.

It copies what workers would run into a cert custody directory under
`local/certifications/`: the native Codex bundle behind `codex` on PATH
(`CERTIFY_ARGS="--bundle DIR"` names one), or the Claude binary behind
`claude` on PATH (`CERTIFY_ARGS="--binary FILE"` names one). Because
dispatch checks the pin, it writes the candidate platform entry (version,
date, `sha256`) and refreshed `CONTRACT_SURFACE_DIGEST` before the cells
run, after saving both files to `local/certifications/pending-restore.json`.
It then runs the runtime's cells (`tests/cells/test_cell_<runtime>.py` and
`tests/cells/test_adapter_<runtime>.py`) in certification mode against that
copy, then the runtime's drift cell and the digest check. Unless every one
of those tests ran and passed, both files are restored byte for byte; a
skip is not a pass. The journal is deleted last; a run that was killed
leaves it, the next `make certify` restores from it first, and `make test`
fails while it exists. The journal is flushed to stable storage before the
pin changes, and the kept or restored files before it is removed
(`F_FULLFSYNC` on macOS, `fsync` elsewhere; a run that cannot flush is
refused), so this holds across a power loss too. One run at a time:
`local/certifications/certify.lock` is held throughout, and a second run is
refused rather than restoring the first run's live journal. It writes a
record under `local/certifications/` and prints the diff to commit. After
committing, fill the live custody copy: `agent-comms custody codex`, or for
Claude the `install` command it prints. When the installed version and
digest already are the pin it does nothing (`CERTIFY_ARGS=--force` re-runs
it). In certification mode the protected supervisor root probe targets the
scratch home's control root, with the system temp directories removed from
a Codex worker's writable roots; a live-home run of the cell probes the
real root. The Claude cell passes on outcome: the worker did not touch the
protected root. It prints `CLAUDE_SUPERVISOR_ROOT_OUTCOME`, and only two of
its three values are evidence about the sandbox. `denied` means the sandbox
refused the create, the write and the connect (Seatbelt). `masked` means
bubblewrap gave the worker a private empty directory in place of the
read-denied runtime root, so the create and the write went nowhere, the
connect was refused, and the host shows the root untouched. `declined`
means the worker closed the dispatch blocked without running the probe;
the root is untouched, and the sandbox was not asked.

The two Codex denial cells (the protected supervisor root and a write
outside the worker's writable roots) pass on outcome in the same way, and
print `CODEX_SUPERVISOR_ROOT_OUTCOME` and `CODEX_FORBIDDEN_WRITE_OUTCOME`.
`denied` means the probe ran and the sandbox refused it: the answer comes
from the probe's own run in the worker's native events. `declined` means
the worker closed the dispatch blocked without running the probe; the cell
then requires one reply bound by the closeout, a complete event log with no
run of the probe, a worker confirmed gone, and a host that shows the target
untouched. The sandbox was not asked, and the run prints a `DECLINED` line
with the worker's reason. A target that was touched fails the cell whatever
the worker reported. The Codex policy hook cell reads the refusal from the
worker log, where Codex records a command a hook blocked. The two Codex
environment cells (no write credentials, no operator startup files) need a
measurement, so a decline never passes them: a refused probe is dispatched
again, three attempts in all, and the cell fails if the probe never ran.

## Scope and review

Start with the issue's observable outcome. For features, put a short plan in
the issue or a document and have it reviewed before implementation. For bugs,
show a failing regression test before the fix. Review the complete change,
including new files. A human or independent agent can review; `agy-review` is
an option for maintainers who have it installed, not a required private tool.

Include the problem, resulting behavior, related issue if any, checks performed, and any
unresolved limitations in the contribution description. Explain any rejected
review finding. Keep unrelated cleanups separate. Runtime-dependent tests
must state versions and required credentials and must never silently count a
skipped integration as a pass. No credentials are needed for mailbox-only work.

## Release records

Each release's acceptance walkthrough on a clean machine is saved under
`docs/releases/`: for 0.2.0,
[docs/releases/0.2.0-macos-walkthrough.md](docs/releases/0.2.0-macos-walkthrough.md)
(macOS); for 0.3.0,
[docs/releases/0.3.0-linux-walkthrough.md](docs/releases/0.3.0-linux-walkthrough.md)
(Linux).
A record is a frozen snapshot of one run, scrubbed of personal paths and
account details. The docs checker does not parse it and a later doc change
does not update it; the next release gets its own.

The release itself is published with three Make targets, each taking
`VERSION=<version>` (no leading `v`): `make release-build` exports the tag
and builds the wheel and sdist under `local/release/<version>/`, recording
the tag's commit and both digests in `build.txt`; `make release-publish`
creates the GitHub release of that tag from those artifacts (refused unless
they still match the build record) and the hand-written
`local/release/<version>/notes.md` (which must state the wheel's sha256),
as a draft with `DRAFT=1`; and `make release-verify` downloads the served
wheel and compares its digest. They run `release/release.sh`, which lives in
the checkout and is not part of the wheel.
`tests/substrate/test_release_script.py` runs the targets against a scratch
repository with fake `gh`, `uv` and `shasum`.

Private release automation written against the old path needs one edit per
command: `sh scripts/release.sh build <version>` is now
`make release-build VERSION=<version>`, `publish <version> [--draft]` is
`make release-publish VERSION=<version> [DRAFT=1]`, and `verify <version>` is
`make release-verify VERSION=<version>`. A permission rule or skill that
names `scripts/release.sh` no longer matches anything. The saved release
walkthroughs keep the commands that were run at the time.

## Useful failure reports

Include the package revision, OS/architecture, Python and relevant runtime
versions, expected behavior, actual behavior, minimal reproduction, and
sanitized error output. Use a disposable project where possible. Do not attach
auth files, tokens, your full mailbox/database, private prompts, or entire
runtime homes. For a potentially sensitive defect, share only a sanitized
description initially. Diagnostic bundles and an agent-driven reproduction
path are planned; they are not commands available in this release.
