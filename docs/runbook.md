# Runbook

Operating an install, task by task: when you need it, what to run, what you
should see. Commands are the installed ones on `PATH`; from a checkout use
`.venv/bin/<command>`. Everything here is behavior the tests or the install
walkthrough check; nothing is a story about any particular deployment.

The example human id `01M36YTJV9XBW95S6ZWV47C4RG` stands for the one
`setup` printed under `human` on your machine.

## Read a doctor report

**When:** after any setup change, when a dispatch misbehaves, before asking
for help.

```sh
agent-comms doctor
```

One JSON object: `ok`, `platform`, `checks` and `fixes`. Exit 0 when no
check failed, 3 otherwise. Each check has an `id`, a `status` (`ok`, `warn`,
`skip`, `fail`), a `detail` and, for failures, a `fix`: the command or step
that repairs it. `fixes` repeats every failing check's fix in order, so you
(or an agent) can act on the list without reading the details. Doctor writes
nothing and repairs nothing.

| Check id | What it looks at | Typical fix |
|---|---|---|
| `install` | the four console scripts beside the interpreter | reinstall |
| `runtime_root` | the root exists, is writable, and `AGENT_COMMS_HOME` fits | `mkdir`, `chmod`, or a shorter `AGENT_COMMS_HOME` |
| `registry` | `actors.json` loads and lists actors | the `setup` or `bootstrap` command it prints |
| `ledger` | the ledger opens, its schema is known, one human and an architect exist | `setup`; upgrade the package for a newer schema |
| `platform` | a certified pin exists for this platform and each native runtime | see Runtime pins in CONTRIBUTING |
| `runtime:claude` | custody copy, digest, version, login (the custody copy shares your Claude Code login) | `install` command printed; `claude auth login` |
| `runtime:codex`, `runtime:codex:auth` | custody copy; the runtime's shared `auth.json` links to your own Codex login, which is a file Codex can share | `agent-comms custody codex`; `codex login`; `agent-comms bind-codex-login` (with `--replace` for a separate worker login from an earlier install, which warns rather than fails); unset a `CODEX_HOME` inside the runtime root; `cli_auth_credentials_store = "file"` when Codex keeps the login in the keyring |
| `runtime:codex:home:<worker>` | each worker home and its link to the login | `codex login`; the `CODEX_HOME=<home>` form only for a home that keeps its own file |
| `runtime:codex:login:<lineage>` | a login Codex explicitly requires you to renew after a refresh failure | the same `codex login` |
| `monitor` | heartbeat present, fresh, and its pid alive | `agent-comms service install`; the detail names the terminal command as the alternative |
| `mcp:<architect>:<client>` | the seat each client records, and for Codex what it resolves | the `bind-seat` line printed; trust the project in Codex |
| `admin_token` | `admin-token` present, mode 600 | see Operator credential |

`warn` never fails the report: no monitor while nothing has been dispatched
(or only finished demo dispatches exist), or a missing admin token. `skip`
names what did not apply (no Codex worker registered, say).
`doctor --clients claude,codex` checks those seats whether or not `setup`
recorded them. The report is also where the exact command for most of the
tasks below comes from, with your paths filled in.

## Keep the monitor running

**When:** always, while any claude or codex worker may be dispatched.

As a user service, which starts at login and is restarted if it crashes:

```sh
agent-comms service install --human-actor-id 01M36YTJV9XBW95S6ZWV47C4RG
agent-comms service status
```

`install` writes a launchd user agent on macOS
(`~/Library/LaunchAgents/com.agent-comms.monitor.plist`) or a systemd user
unit on Linux (`~/.config/systemd/user/agent-comms-monitor.service`, under
`XDG_CONFIG_HOME` when that is set), mode 600, and starts it. It needs no
root and no operator credential, and prints the command, the environment
and the ledger the service is bound to. An install with its own
`AGENT_COMMS_HOME` gets a service of its own, named with a suffix derived
from that root, so two installs do not collide; a ledger named with `--db`
or `AGENT_COMMS_DB` is passed to the monitor on its command line. Run
`install` again to update a marked unit and restart the service.

```sh
agent-comms service stop
agent-comms service start
agent-comms service uninstall
```

`status` exits 0 when the service is running and the fresh heartbeat in the
ledger is from the service's own process, and 3 otherwise, naming what is
wrong: not installed, not running (with the last exit), no heartbeat yet, or
a second monitor on the same ledger. The service logs to
`logs/monitor.log` under the runtime root.

What to know about it:

- The unit carries the `PATH` of the shell that ran `install`, and workers
  inherit it. A service manager's own `PATH` has neither your tools nor, on
  Linux, `~/.local/bin`. After changing `PATH`, run `install` again. An
  entry that is not an absolute directory is refused. The monitor is started
  directly, not through a shell, so no shell startup file is read.
- The unit sets `AGENT_COMMS_HOME` and every other variable that could move
  the runtime root, the ledger or the runtime pins, to this install's value
  or to empty, so a variable the service manager holds cannot redirect it.
  It carries no token or credential.
- Stopping, restarting, reinstalling or uninstalling the service does not
  stop workers that are already running. Each keeps its own supervisor and
  time limit, and the next monitor reconciles it; `stop` and `uninstall`
  say how many dispatches are in flight. Cancel work with the commands under
  "Act on a dispatch by hand".
- `install` refuses while a monitor that the service does not own is alive
  on the same ledger (one left in a terminal, say): stop that one first.
  This is a check at install time, not a lock.
- It is a user service. On macOS it runs while you are logged in. On Linux
  it stops when your last session ends unless lingering is on; `install`
  and `status` report that and print the command, `loginctl enable-linger`
  with your user name, which agent-comms does not run for you. Without
  lingering the unit also starts again at your next login, so a service you
  stopped with `stop` in one session is running in the next. With lingering
  on, `stop` holds across logouts and logins; the unit stays enabled, so
  expect it to start again when the user manager itself restarts (a
  reboot).
- After a crash the manager waits before restarting: 10 seconds under
  launchd, 5 under systemd. A clean exit is not restarted.
- `install` checks the generated-file marker before replacing an existing
  definition. A hand-installed unit or a same-name job loaded from another
  path requires explicit replacement. Inspect the existing definition first,
  then add `--replace` to your install command to adopt it. If the unit
  path is a symlink, replacement changes the link itself and leaves its
  target alone.
- Linux units generated by 0.3.0 already carry the marker. Its macOS plists
  have no marker and require `--replace` once. Later reinstalls recognize
  the new plist automatically.
- Checked against a real service manager with `make service-live`: systemd
  user units on Debian 13 (aarch64, systemd 257) and launchd on macOS
  26.6.2 (arm64). The
  [0.3.0 Linux walkthrough](releases/0.3.0-linux-walkthrough.md) has the
  logout checks with and without lingering (on a fake-runtime install) and
  real worker dispatches made while the monitor ran as the systemd service
  with lingering on; the same under launchd (which needs the login keychain
  for Claude Code's login) has not been recorded. Elsewhere (Windows) use the terminal.
- The watchdog below is not scheduled by the service.

Foreground, in its own terminal:

```sh
agent-comms-monitor --human-actor-id 01M36YTJV9XBW95S6ZWV47C4RG
```

Each pass starts queued dispatches, reconciles exited supervisors, releases
expired rows to the dead-letter queue and pages their architects, kicks a
Codex login refresh when dispatch reported a stale token, and writes a heartbeat.
The default interval is five seconds (`--interval`). `--log-file PATH`
writes the passes to a rotating log instead of the terminal. Ctrl-C stops
it cleanly.

From a scheduler, one pass per invocation:

```sh
agent-comms-monitor --human-actor-id 01M36YTJV9XBW95S6ZWV47C4RG --once
```

`--once` returns once the pass is done, which for a freshly queued dispatch
means after the worker is up, not after it finishes; a later pass reconciles
the exit. A pass every minute or two keeps the heartbeat fresh (it counts as
stale after five minutes without a pass). Know what `doctor` makes of this:
its `monitor` check wants a fresh heartbeat and the pid that wrote it still
running, and a `--once` pass exits as soon as it is done, so between
scheduled passes `doctor` fails that check with `service install` as the
fix and the foreground command above as the alternative. The install walkthrough ends on exactly that state after its
`--once` passes, which is why its last `doctor` exits 3. Under a scheduler,
use the watchdog below, which checks freshness only, rather than `doctor` to
tell whether passes are happening.

A watchdog for the monitor itself:

```sh
agent-comms-monitor --human-actor-id 01M36YTJV9XBW95S6ZWV47C4RG --check-heartbeat
```

It exits 0 while the heartbeat is fresh. When it is stale or absent it sends
you a `[monitor stale]` message (priority blocker, requires ack), at most
once an hour, and exits 1. If that page cannot be written (the ledger itself
is unreadable, say) it exits 2 instead and records the alarm outside the
database: a line in `logs/monitor-watchdog.page.log` under the runtime root,
throttled by a marker file beside it, and, when `--fallback-page-root DIR` is
given, a `new_messages` semaphore under `DIR/.agent-comms/monitor-watchdog/`
for a client that watches that directory. Scheduling the watchdog is yours
to do (cron, a launchd or systemd timer); `agent-comms service` manages the
monitor only.

## Find the logs

**When:** a worker did something unexpected, or a dispatch ended in the DLQ.

- Each dispatch writes `logs/dispatch/<dispatch_id>.log` (what the worker
  printed) and `<dispatch_id>.events.jsonl` (the supervisor's events) under
  the runtime root. `AGENT_COMMS_DISPATCH_LOG_DIR` moves them.
- `dispatch-status` prints each row's `worker_log` and `worker_events`
  paths below the table once they are known; the demo prints `worker_log` in
  its JSON.
- The monitor writes to its terminal or to `--log-file`; as a service, to
  `logs/monitor.log` under the runtime root.
- The MCP server prints one `agent-comms startup:` line to stderr when a
  client starts it, which the client's own MCP log keeps; it names the
  release so a client log can be matched to an install.

## Inspect dispatches and the DLQ

**When:** waiting on a dispatch, or after a page.

```sh
agent-comms dispatch-status
agent-comms dispatch-status --status dlq
agent-comms dispatch-status --json
```

The table lists recent rows with their status and result (`--limit`
changes how many). A row is terminal as `closed` (result `satisfied`,
among others), `dlq`, `spawn_failed_message_landed` or `cancelled`;
`queued` and `in_flight` are the monitor's to move. `--status dlq` is the
dead-letter view. Under the table, `codex-credential-dead` lines name a Codex
login lineage the refresh could not recover and `custody-defect` lines name
a worker whose stored spawn is broken, each with its remedy; the JSON form
returns the rows, and exits 3 with the defects when there are any.

When a row lands in the DLQ, or its worker never started, the monitor pages
the architect that dispatched it, not you: a message from your human actor to
the architect, subject `[DLQ] dispatch_agent <reason>: <worker>`, priority
blocker, threaded under the dispatch message, carrying the row's status, its
failure reason and the action to take. It lands in the architect's inbox next
to the worker's replies, so the architect session sees it on its next inbox
check or `wait_for_reply`. From the shell you can read it as the architect:

```sh
agent-comms inbox team-a-architect
agent-comms read team-a-architect <message-id>
agent-comms ack team-a-architect <message-id>
```

`agent-comms wait <actor-id> --timeout 90` blocks for the next message to an
actor and returns `messages` and `timed_out`. The one page addressed to you
is the watchdog's `[monitor stale]` message (above); read it with the same
commands and your human id.

## Act on a dispatch by hand

**When:** a dispatch must be cancelled, settled, or started from the shell
with no architect session in the loop.

These are the `admin` commands. They need the operator credential
(below); the read side never does. `--from-actor-id` names the actor the
command acts as, and each verb has its rule: `cancel-dispatch` and
`settle-dispatch` accept your human id only; `dispatch` takes the producing
architect's id, since the row needs a producer that owns the worker; `send`
takes any registered actor.

Cancel one that is queued or in flight (the worker is terminated if it is
reachable):

```sh
agent-comms admin cancel-dispatch --from-actor-id 01M36YTJV9XBW95S6ZWV47C4RG \
    --dispatch-id <dispatch-id> --reason "superseded by a new brief"
```

Settle a row the monitor could not: first a dry run, which changes nothing
and prints a sealed plan (valid for five minutes), then the execution of
exactly that plan, with the literal acknowledgement that the worker's
termination was not confirmed:

```sh
agent-comms admin settle-dispatch --from-actor-id 01M36YTJV9XBW95S6ZWV47C4RG \
    --dispatch-id <dispatch-id> --dry-run --reason "worker host rebooted"
agent-comms admin settle-dispatch --from-actor-id 01M36YTJV9XBW95S6ZWV47C4RG \
    --dispatch-id <dispatch-id> --execute-plan <plan> --release-with-termination-unconfirmed
```

Dispatch without an architect, as the install walkthrough does (the
override reason is recorded on the row):

```sh
agent-comms admin dispatch --from-actor-id team-a-architect --target-actor-id team-a-fake-worker \
    --idempotency-key by-hand-1 --requested-policy worker_dispatch_readwrite_bounded \
    --override-reason "operator smoke test" --subject ping --body "Reply with PONG."
```

A row whose worker never started (`spawn_failed_message_landed`) can be
respawned with `agent-comms admin retry-spawn --dispatch-id <id>` once the
cause named in the failure message is fixed. `agent-comms admin send` sends a
message as any actor, for the rare case the mailbox needs an operator's hand.

## Operator credential

**When:** before the first `admin` command, or when `doctor` warns about
`admin_token`.

```sh
root="${AGENT_COMMS_HOME:-$HOME/.agent-comms}"
(umask 077; head -c 32 /dev/urandom | xxd -p -c 64 > "$root/admin-token")
export AGENT_COMMS_ADMIN_TOKEN="$(cat "$root/admin-token")"
```

The file must be mode 600 and live at `admin-token` under the runtime root
of the install the command is for: `~/.agent-comms`, or `AGENT_COMMS_HOME`
when that is set, which is why the recipe resolves the root first instead of
writing under `~/.agent-comms`; the variable must match the file. An `admin` command, and `rerender-spawn
--apply`, refuse without both and never print the token. Architect sessions
dispatch through their seat and never need it; neither does the demo.

## Approval signing key

**When:** before the first `review approve` or `push_approval create`
(next section), or when one of them refuses with `approval signing key
unavailable`, or `gate-merge`, `verify` or `agent-comms guarded-push` refuses
with `approval signers unavailable` or `approval signature verification
failed`.

A human approval is an SSH signature. The approver signs with a private
ed25519 key; the checks read the matching public key from a committed
`config/approval-signers` file, never from a working tree. Generate the key
outside every checkout, at the path the tools look in by default,
`approval-key` under the runtime root:

```sh
root="${AGENT_COMMS_HOME:-$HOME/.agent-comms}"
ssh-keygen -t ed25519 -N "" -C agent-comms-approver -f "$root/approval-key"
```

`--key` on a verb, or `AGENT_COMMS_APPROVAL_KEY`, names another key file.

The signers file is an `allowed_signers` file (see `ssh-keygen(1)`) with one
line per approver, and the principal must be `agent-comms-approver`. It is
read from the committed history of the checkout named by
`AGENT_COMMS_APPROVAL_SIGNERS_REPO`, on its `main` branch (another branch
name goes in `AGENT_COMMS_APPROVAL_INTEGRATION_REF`). The usual choice is the
integration checkout of the next section, which must already exist with a
`main` branch; commit the file there before any worktree is created from
it, so that the worktree starts at a commit that already carries it:

```sh
export AGENT_COMMS_APPROVAL_SIGNERS_REPO="$HOME/work/integration"
mkdir -p "$AGENT_COMMS_APPROVAL_SIGNERS_REPO/config"
printf 'agent-comms-approver %s\n' "$(cut -d' ' -f1,2 "$root/approval-key.pub")" \
    > "$AGENT_COMMS_APPROVAL_SIGNERS_REPO/config/approval-signers"
git -C "$AGENT_COMMS_APPROVAL_SIGNERS_REPO" add config/approval-signers
git -C "$AGENT_COMMS_APPROVAL_SIGNERS_REPO" commit -m "approval signers"
```

`config/approval-signers.example` in this repository is the template. The
real file cannot live in this public repository, since its hygiene gate
rejects a public key line; keep it in the signers checkout. The two verbs
that sign, `review approve` and `push_approval create`, also ask the person
at the terminal to type the word `APPROVE`; they refuse when no terminal is
attached, so run them yourself, not from a script or an agent session.
`approve` only signs; the signers file is read later, by `gate-merge`,
`verify` and the guarded push.

## Review and land a dispatch

**When:** a dispatch's change must be reviewed, approved by a person, merged
into the integration branch, and pushed with a signed record that the push
checks. This is the third layer of the [roadmap](ROADMAP.md). Run the review
and create the signed push approval from a clone with `uv sync` done. The
installed `agent-comms guarded-push` command handles the final push. If a review verb runs
out of order, it reports the state it expected.

**Topology**, before `setup` registers the team, because the review repo
must be the worker's registered project root. The integration checkout is a
git repository on `main`, clean, with the signers file of the previous
section committed, and named by `AGENT_COMMS_MAIN`. The team's project root
is a linked worktree of it on a named branch, created at that commit; that
worktree is the `--repo` of every verb, and it must stay the worker's
registered project root (`review open` refuses when they differ). The
brief, the key and anything else untracked live outside both checkouts,
since `mark-dispatched` requires both trees clean and at the same commit.

```sh
export AGENT_COMMS_MAIN="$HOME/work/integration"
git -C "$AGENT_COMMS_MAIN" worktree add -b change-1 "$HOME/work/change-1"
```

Register `"$HOME/work/change-1"` as the project root in `agent-comms setup`
(quickstart, Part 2), so the worker edits the worktree.

**The brief** is a Markdown file with five level-2 sections. A heading
matches a section when, lowercased, it contains one of the section's words:
scope (`surface`, `deliverable`, `what changes`, `likely fix`,
`requirements`; a heading beginning with `Part` followed by a space and a
number also counts), anti-scope (`anti-claims`, `out of scope`,
`out-of-scope`, `constraints`, `invariants`), definition of done
(`definition of done`, `dod`, `verification`), process (`process`), and
production surface (`production surface`). The words "scope" and
"anti-scope" alone match nothing. The production surface section holds only
lines of the form `- touches: <item>; <clause>: <text>` where the item is
one of `canonical_db`, `installed_cli`, `system_interpreter`, `launchd`,
`seat_config`, `auth_config`, `real_runtime`, or `none`; `none` needs
`reason:` and stands alone, the others need `gated-by:` or `residual:`.

```markdown
## Surface
Add a line to NOTES.md.

## Out of scope
No other file changes; no commit by the worker.

## Definition of Done
NOTES.md gains one line.

## Process
The worker edits and replies; the architect commits.

## Production surface
- touches: none; reason: documentation change in a scratch project
```

**The criteria** are given to `open` separately from the brief, and `open`
requires them even though its usage line does not say so. `--dod-section`
takes the criteria as text, one per line (it does not read a section of the
brief; pass the text itself), and binds each to the `green` check.
`--dod` takes the path of a JSON file, a list of objects with `id`,
`claim` and `check_id` (and `argv` for `extra`). The checks that `gates`
can run are `green` (unconditional success, for exercising the cycle),
`fail`, `unittest` (`python -m unittest discover -s tests` in the repo) and
`extra` (the argv of the one criterion declared with it). For real work
declare a check that tests the claim, and read the gate result before
`clean`.

**The cycle.** From the clone, with the ids `setup` printed
(`team-a-architect`, `team-a-codex-worker`) and a dispatch id of your own:

```sh
.venv/bin/python -m agent_comms.review open --dispatch-id change-1 --brief "$HOME/work/brief.md" \
    --dod-section "NOTES.md gains one line" --repo "$HOME/work/change-1" \
    --expected-producer team-a-architect --expected-recipient team-a-codex-worker
.venv/bin/python -m agent_comms.review brief-check --dispatch-id change-1 --clean --by reviewer \
    --surface-verdict complete --surface-reason "no production surface"
.venv/bin/python -m agent_comms.review mark-dispatched --dispatch-id change-1 --idempotency-key change-1
```

`mark-dispatched` opens a fifteen-minute window. Within it, the architect
seat dispatches to the worker with the same idempotency key (`change-1`);
that binds the dispatch to the review. The worker edits files in the
worktree, replies to the dispatch and closes it `satisfied`. It must not
commit or switch branch before replying (the reply is refused as source
drift), and nothing may change in the worktree after the reply, since the
tree the architect commits must equal the one the reply recorded. When the
row is closed, commit the worker's change on the worktree branch yourself
(or let the architect do it), then record the execution, run the gates, and
declare the review clean:

```sh
git -C "$HOME/work/change-1" add -A
git -C "$HOME/work/change-1" commit -m "change-1: the worker's change"
.venv/bin/python -m agent_comms.review mark-executed --dispatch-id change-1
.venv/bin/python -m agent_comms.review gates --dispatch-id change-1 --check green
.venv/bin/python -m agent_comms.review clean --dispatch-id change-1
```

A finding (`review finding`) must be resolved or deferred before `clean`.

Approve, check the signature, merge, and verify. `approve` is the step a
person takes: it asks for `APPROVE` on the terminal and signs with the key
from the previous section. `gate-merge` verifies that signature against the
committed signers file and does not merge; the merge is a plain
fast-forward into the integration checkout, and `verify` confirms the
approved head is now an ancestor of its `HEAD`.

```sh
.venv/bin/python -m agent_comms.review approve --dispatch-id change-1
.venv/bin/python -m agent_comms.review gate-merge --dispatch-id change-1
git -C "$AGENT_COMMS_MAIN" merge --ff-only change-1
.venv/bin/python -m agent_comms.review verify --dispatch-id change-1
.venv/bin/python -m agent_comms.review summary --dispatch-id change-1
```

**The push.** A push approval is a second signed record, for one head, one
target ref and one remote identity (`git remote get-url origin` of the
integration checkout, so the checkout needs a configured, reachable
`origin`). `agent-comms guarded-push` finds the newest record for the head it
is about to push and verifies it before running `git push`. If no record
matches, it prints `guarded-push: refused` and exits with status 1. The
command uses the current directory as its repository unless you supply
`--repo`. Use `--record PATH` to select a particular signed record.

```sh
head="$(git -C "$AGENT_COMMS_MAIN" rev-parse HEAD)"
.venv/bin/python -m agent_comms.push_approval create --head "$head" --target-ref refs/heads/main \
    --repo "$AGENT_COMMS_MAIN" --approver "$USER"
agent-comms guarded-push --repo "$AGENT_COMMS_MAIN"
```

Records are files under the runtime root: `dispatch/reviews/<dispatch
id>.json` with a `.summary.md` beside it, and
`dispatch/push-approvals/push_<stamp>_<head>.json`. No admin token is
involved anywhere in this cycle.

## Codex logins

**When:** `doctor` fails `runtime:codex:login:<lineage>` or
`runtime:codex:home:<worker>`, `dispatch-status` prints a
`codex-credential-dead` line, or a Codex dispatch fails with a login error.

Workers share your own Codex login: every worker home's `auth.json` links
to `<runtime root>/codex-auth/auth.json`, which links to
`$CODEX_HOME/auth.json` or `~/.codex/auth.json`. Logins cannot be refreshed
ahead of time: a Codex token is refreshed after it expires, by the monitor,
when dispatch reports it stale, and it refreshes your own login the way
your interactive Codex would. Because your own Codex session may be
refreshing the same token at that moment (a second refresh of one refresh
token ends the login), the refresher waits a grace window after finding a
lineage due (20 seconds, `AGENT_COMMS_CODEX_REFRESH_GRACE_SECONDS`) and
reads the file again; when the token advanced meanwhile the outcome is
`refreshed_by_other` and nothing runs. When a refresh fails, dispatch to
that worker stops with the reason, and `doctor` prints `codex login`. Run
it, then `doctor` again. One login clears every worker.

The login is shared only with a worker whose project stays outside it:
`setup`, `bootstrap`, onboarding, `provision-codex-home` and dispatch all
refuse a project root that contains or sits inside your Codex home, the
file its `auth.json` resolves to, the runtime root or the custody root
(the project is the worker's sandbox write set). Move the project or
`CODEX_HOME`, then re-register the worker.

An install from before the shared login keeps its separate worker login
until you switch: `doctor` warns `runtime:codex:auth` and names the
command, which moves the old file aside (never deletes it). A file that
another login writes at the shared path while the command runs is kept
too; the command reports it instead of replacing it:

```sh
agent-comms bind-codex-login --replace
```

Without `--replace`, `bind-codex-login` only binds a missing link.

To see which workers share a login, and to run one refresh pass yourself:

```sh
agent-comms codex-auth-targets
agent-comms refresh-codex-auth
```

`codex-auth-targets` groups Codex actors by login lineage without printing
any path or secret. `refresh-codex-auth` runs the same pass the monitor
would and exits nonzero when a refresh failed.

## When a worker needs interactive sign-in

The monitor checks registered runtimes on its first pass (including `--once`)
and every five minutes while running. A confirmed sign-in requirement sends
one blocker message requiring acknowledgement to the monitor's
`--human-actor-id`, or to the configured operator when that option is omitted.
The direct Codex refresh command uses the configured operator. Acknowledging
the message or restarting the monitor leaves the incident open. A confirmed
recovery lets a later failure send a new message. Run `agent-comms doctor` on
the affected ledger for the login command for that worker.

Codex 0.171.0 includes four explicit refresh diagnostics that ask you to log
out and sign in again. Three identify an expired, revoked or reused refresh
token. The fourth gives the same instruction without a specific cause. An
unrecognised refresh failure remains retryable and keeps its existing throttled
refresh-failure message. Only a confirmed sign-in incident asks the operator to
log in. The check binds a terminal
diagnosis to the login file that failed.

With an empty login on macOS arm64, Claude 2.1.330 returned exit 1 and
`loggedIn: false` from `claude auth status`. Its headless worker exited 1
with `authentication_failed` and asked for `/login`. The monitor uses the
local status check in the worker environment. A worker with an unrecognised
custom login environment gets a warning in doctor. A malformed result or failed probe leaves the incident
alone. A positive local status confirms a configured login. A server can
still reject the credential when the worker runs.

## Worker shells and your startup files

**When:** a Codex dispatch is refused because the stored spawn args or
`spawn.env` "set shell startup behavior" or name "a file for the worker's
command shells to load at startup", because "Codex would not keep operator
shell startup files out" of the worker's command shells, or with "worker
shell startup not verified"; a Claude dispatch is refused because the
stored spawn args "carry" a second or joined `--settings` option, or
`spawn.env` sets a variable "which the adapter pins"; or you want to know
what of your shell configuration a worker sees.

A worker runs with your `HOME`, so your shell startup files are there for
any shell that looks for them. Two things keep them out of a worker's
commands:

- zsh, for both runtimes: the worker gets an empty `ZDOTDIR` that
  agent-comms owns, so zsh reads no `.zshenv`, `.zprofile` or `.zshrc`.
- The shells Codex creates, on the certified platforms: every Codex run
  pins `allow_login_shell=false`, turns the `shell_snapshot` and
  `shell_snapshot_v2` features off, and sets `BASH_ENV` and `ENV` empty and
  `SHLVL=1` for command shells. A command shell is then a non-login,
  non-interactive shell that loads no `.bash_profile`, `.profile` or
  `.bashrc` and no file named by a variable, and Codex captures no startup
  state to replay. The certification cell checks this with a probe that
  names no shell.

- The shells Claude Code creates, on the certified platforms: every Claude
  run pins `SHLVL=1` and empty `BASH_ENV` and `ENV`, in the worker's launch
  environment and again, with the worker's `ZDOTDIR`, as `env` in the
  `--settings` value agent-comms renders for that run. The second copy is
  there because Claude Code applies the `env` of its settings files after
  the launch environment, and the `--settings` value outranks your user,
  project and local settings files. A command shell then loads no `.bashrc`
  and no file named by a variable, and carries nothing your startup files
  export. The certification cell checks this against a project
  `.claude/settings.json` that tries to undo each pin.

Claude Code also takes a snapshot of your shell configuration once per
worker run: it starts a login shell and sources `.bashrc` (bash) or
`.zshrc` (zsh) from `HOME`, whatever `ZDOTDIR` says, and replays the
functions, aliases and shell options it found ahead of every command. No
setting turns that off and agent-comms leaves it alone: a worker gets your
shell configuration, not the environment your startup files export. With
the certification fixture the snapshot ran `.bash_profile` and `.bashrc`
once each under bash, and `.zshrc` once under zsh; your own login profile
may source more.

Claude workers keep your Claude Code login and launch with empty
`--setting-sources`. User, project and local settings are excluded. The
adapter still supplies its policy settings, hooks and MCP configuration. It
sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` in both the launch environment and
the explicit settings. Managed settings retain their normal precedence.

To give the worker project instructions, put them in a regular `CLAUDE.md`
at the registered project root, or in `AGENTS.md` there if `CLAUDE.md` is
absent. Each dispatch copies the first available file into its private run
directory and passes the copy with `--append-system-prompt-file`. The worker
can run with neither file. Use a regular file of at most 1 MiB with a
single link. A symbolic link or special file at the selected path stops dispatch. Only the selected file's literal contents are appended.
Put instructions the worker needs directly in that file. Keep setting
sources, system prompt options, `--add-dir`, `--bare`, `--safe-mode` and
the option terminator (`--`) out of a custom Claude spawn block.

On macOS arm64, a disposable profile on Claude Code 2.1.330 loaded personal
instructions, a personal hook and auto memory under the default launch.
With the worker options, only the explicit instruction and hook markers
appeared. The runtime used the profile's synthetic login for the request
to a loopback endpoint.

Claude worker commands must use the exact absolute path to the pinned binary.
If you set `AGENT_COMMS_CLAUDE_VERSIONS_DIR`, use an absolute directory.
If a stored command uses a relative path or a symlink alias, re-register
the actor with the standard Claude spawn template (`{claude_binary}`).

For Claude, a `spawn.env` that sets `SHLVL`, `BASH_ENV`, `ENV` or
`CLAUDE_CODE_DISABLE_AUTO_MEMORY` is refused
before the worker starts, and so is a stored spawn row with a second
`--settings` option or the joined `--settings=...` form (recover with
`agent-comms rerender-spawn <actor> --apply`, which needs the operator
credential).

For Codex, a stored spawn option that would undo a pin is refused before
the worker starts: a `-c` that sets `allow_login_shell`, `features.shell_snapshot`,
`features.shell_snapshot_v2` or anything under `shell_environment_policy`,
`--enable` or `--disable` of either feature, and `BASH_ENV` or `ENV` in
`spawn.env`. Remove the option from the worker's spawn block and dispatch
again.

The pins set single keys of `shell_environment_policy`, and Codex merges
the rest of that table from its config files: the worker's `CODEX_HOME`
`config.toml` and the project's `.codex/config.toml` layers. Before every
run agent-comms asks Codex for the configuration it resolved (`config/read`
from `codex app-server`, loaded as the run loads it) and refuses the
dispatch, before the worker starts, when that configuration would drop or
replace what the pins protect. The refusal names each setting:

- `include_only` that does not list `SHLVL` and `ZDOTDIR` by their exact
  names. Codex applies it after `set`, so it removes the pinned `SHLVL`,
  and without `ZDOTDIR` zsh reads the files in `HOME`. Add the two names;
  a pattern in their place is not accepted.
- `set.ZDOTDIR`, an `exclude` pattern that matches `ZDOTDIR`, or `inherit`
  other than `all`: each replaces or drops the worker's empty `ZDOTDIR`.
- `experimental_use_profile`, a pinned value that did not take effect, or a
  key of the table this check does not know.

Any other restriction (an `exclude` list, an `include_only` that names
both variables, further `set` entries) is left as you configured it. When
Codex gives no answer the dispatch is refused as not verified. Codex 0.164.0
does not accept `--profile` for `app-server`, so a stored spawn that passes
`--profile` cannot be checked and is refused; remove it from the spawn
block (`agent-comms rerender-spawn --runtime codex --apply` drops a
`--profile <worker>` left by an older version; `--apply` needs the
operator credential).

Limits:

- This is launch hygiene, not a read boundary. A worker command can still
  read any file the sandbox lets it read, your startup files included.
- A shell the worker starts itself as `bash -l`, `bash -i` or `sh -l` reads
  the startup files in `HOME`. zsh is covered only while it inherits the
  owned `ZDOTDIR`.
- The policy hook and the pre-run hook check run in shells outside this
  claim (the check uses `$SHELL -lc` under a fresh empty `ZDOTDIR`).
- `shell_snapshot_v2` is pinned off and refused; what it would do when
  enabled was not traced.
- The resolved-configuration check reads what Codex reports for the
  settings named above. How Codex 0.164.0 builds a command's environment
  from them (`set` before `include_only`) was read from its source, not
  observed in a run; the check refuses those configurations instead of
  relying on it.
- Claude workers: managed (enterprise) settings outrank the `--settings`
  value and are outside this claim. There is no read-back of the settings
  Claude Code resolved, as there is for Codex; the claim rests on settings
  precedence, checked by the cell against one hostile project layer. The
  snapshot runs your `.bashrc` or `.zshrc` (and a login profile) once per
  run, so anything those files do when run still happens; what they export
  was not seen in a worker command, and why Claude Code drops it was not
  established from its code.
- Evidence is for Codex 0.164.0 and Claude Code 2.1.310, each on
  `darwin-arm64` (zsh) and `linux-aarch64` (bash, in a Debian 13 VM). For
  Claude Code 2.1.330 the certification cell repeated two of those checks
  on both platforms: how often each startup file ran, and that a worker
  command sees none of what they export. The snapshot's replay of
  functions, aliases and options, and the absence of a setting that turns
  it off, were traced at 2.1.310 and not repeated. For Codex 0.171.0 the
  certification cell repeated one check on both platforms: a worker
  command's environment, read by the host from the command's process,
  holds none of what the startup files export, and no command shell was a
  login or interactive shell. The `--profile` refusal and the reading of
  how Codex builds a command's environment are from 0.164.0 and were not
  repeated.
  Other shell and platform pairs are not claimed, and nothing is claimed
  for `linux-x86_64`.

## Codex and Claude upgrades

**When:** `doctor` fails `runtime:codex` or `runtime:claude` after a runtime
updated itself, or a dispatch is refused for a stored spawn.

Workers run the pinned version from custody, so your own `codex` or `claude`
updating changes nothing for them until the pin changes. When a new version
has been certified and pinned (`make certify`, see
[CONTRIBUTING.md](../CONTRIBUTING.md)), fill the custody copy from the
install on `PATH`; `--replace` swaps out a copy that no longer matches:

```sh
agent-comms custody codex --replace
```

For Claude, `doctor` prints the `install` step for the certified binary.
When the rendered worker command line changed between releases (a flag such
as Claude's `--verbose`, or a Codex profile that is no longer used), a
dispatch to a stale stored spawn is refused before the worker starts, and
the spawn is re-rendered from the runtime; `--apply` needs the operator
credential:

```sh
agent-comms rerender-spawn --runtime codex
agent-comms rerender-spawn --runtime codex --apply
```

Without `--apply` it prints what would change.

## Backups, restore, and upgrading from 0.1.0

**When:** before and after a package upgrade, or when a ledger must be
rolled back.

Every schema migration takes a backup first. When a release opens an existing
ledger whose schema it will change, it copies the ledger with the SQLite
backup API to `backups/<ledger name>.<UTC stamp>.v<old user_version>.bak`
beside the ledger, reports the path on stderr, and runs the whole migration
in one transaction; an interrupted migration leaves the ledger as it was and
the next open completes it. Opens that change nothing take no backup.

To restore: stop the monitor and every seat, copy the backup over the
ledger, delete the `-wal` and `-shm` files beside it, and reopen with the
release you were running before the upgrade, whose schema the backup has
(the `v<n>` in its name is the stamp that release left). The release that
wrote the backup is the one that was about to migrate it: reopening with that
release migrates again, after another backup, which is fine when the point
was to recover rows rather than to go back a release. Two refusals to know
about: a release refuses to open the default ledger when a newer release
stamped it, and also when the stamp is below its own compatibility floor (a
floor bump is a deliberate break, and the message says to keep using
floor-compatible code); `doctor` reports the same. An explicit `--db` path
opens either, and migrates the older one forward.

The original 0.1.0 release kept its mailbox at `data/agent-comms.sqlite`
inside the checkout, with five tables and no actors. Current code refuses to
open such a file in place and tells you to import it:

```sh
agent-comms import-mailbox /path/to/old-checkout/data/agent-comms.sqlite
```

The target is the ledger of the invocation (the default, or
`AGENT_COMMS_HOME` / `--db`), which must not exist yet. The import reads the
old file and never writes it, resolves every worker's owner (the only
architect in its team; `--owner WORKER=ARCHITECT` where a team has none or
several), migrates a copy in memory, checks row counts and foreign keys, and
only then writes the target through a staging file linked into place. Only
an unmodified 0.1.0 mailbox is imported; anything added to it is refused by
name. Run `agent-comms setup` next: it adds your human actor and the seats,
which 0.1.0 did not have.

## A second install

**When:** a development checkout beside a live install, or two independent
ledgers on one machine.

Set `AGENT_COMMS_HOME` to an absolute path of at most 62 bytes for every
command of the second install:

```sh
mkdir -p "$HOME/dev-project"
AGENT_COMMS_HOME="$HOME/.agent-comms-dev" agent-comms setup --project-root "$HOME/dev-project" \
    --team dev --runtimes fake --clients "" --yes
AGENT_COMMS_HOME="$HOME/.agent-comms-dev" agent-comms doctor
```

Registry, ledger, logs, custody, worker homes and supervisor sockets all live
under it, and nothing under `~/.agent-comms` is read or written. Seats bound
from that install carry `--home` so the client starts the server in the same
install, and `doctor` treats a missing `--home` as a wrong binding. Claude
and Codex logins stay where they are. The test suite does the same with a
scratch home on every run.

## Report a failure

Collect the package revision (`agent-comms version`), the `doctor` report,
the `dispatch-status` row and the dispatch's log and events files, and
follow the sanitizing advice in
[CONTRIBUTING.md](../CONTRIBUTING.md#useful-failure-reports): no auth files,
tokens, full mailbox, or runtime homes. A redacted bug report export is
planned, not available.
