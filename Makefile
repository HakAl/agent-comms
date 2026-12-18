.PHONY: help gate hygiene lint test leftovers-before leftovers-after preverify install-smoke claude-seat service-live hooks certify release-build release-publish release-verify
.DEFAULT_GOAL := help
.NOTPARALLEL:

# Interpreter for `make test`; empty means whatever uv picks (UV_PYTHON or the default).
PYTHON ?=
# Extra arguments for preverify.sh, for example `make preverify PREVERIFY_ARGS=--allow-dirty`.
PREVERIFY_ARGS ?=
# Runtime for `make certify`, and extra arguments such as --force or --cert-home DIR.
RUNTIME ?=
CERTIFY_ARGS ?=
# Version for the release targets (no leading v), and DRAFT=1 for a draft release.
VERSION ?=
DRAFT ?=

help:
	@printf '%s\n' \
		'Targets:' \
		'  make gate           Run every gate: hygiene, lint, test, preverify, install-smoke' \
		'  make hygiene        Scrub tracked files and the commit range for personal data and secrets' \
		'  make lint           Run ruff at its pinned version; fail on any finding or on an unpinned GitHub Action' \
		'  make test           Run the isolated test suite (cell tests skip without logins)' \
		'  make leftovers-before  Snapshot HOME and the checkout before a test run (CI does this around make test)' \
		'  make leftovers-after   Fail when the run since the snapshot left anything in HOME, the runtime roots or the checkout' \
		'  make preverify      Fresh clone of HEAD: suite on Python 3.11 and 3.14, then lint and hygiene' \
		'  make install-smoke  Build a wheel from HEAD, uv tool install it, run a mailbox exchange and a fake dispatch outside the checkout' \
		'  make claude-seat    Bind and check the Claude seat with the real claude CLI on a linked worktree under a scratch HOME (needs claude on PATH)' \
		'  make service-live   Not in the gate: install, restart, stop, start and uninstall the monitor as a real user service under a throwaway runtime root' \
		'  make hooks          Install the pre-push hook (hygiene and lint before any push) into .git/hooks' \
		'  make certify        Certify the installed runtime and update its pin (RUNTIME=codex or claude); runs its login-backed cells isolated' \
		'  make release-build  Export the tag v$$VERSION, build its wheel and sdist under local/release/, record the digests (VERSION=x.y.z)' \
		'  make release-publish  Create the GitHub release of that tag from the recorded build and notes.md (VERSION=x.y.z, DRAFT=1 for a draft)' \
		'  make release-verify Download the published wheel and compare its digest with the build record (VERSION=x.y.z)' \
		'Variables: PYTHON=3.11 (make test), RUNTIME=codex|claude CERTIFY_ARGS=--force (make certify; a relative --cert-home, --bundle or --binary is under the checkout root), VERSION=x.y.z DRAFT=1 (release targets), PREVERIFY_ARGS=--allow-dirty, GATES_BASE=<ref>, GATES_PRIVATE_DIR=<dir>, INSTALL_SMOKE_SOURCE=worktree, INSTALL_SMOKE_KEEP=1, CLAUDE_SEAT_SCRATCH=<dir>'

gate: hygiene lint test preverify install-smoke

hygiene:
	python3 tests/gates/hygiene.py

lint:
	python3 tests/gates/lint.py

leftovers-before:
	@sh tests/gates/leftovers.sh before

leftovers-after:
	@sh tests/gates/leftovers.sh after

test:
	uv run $(if $(PYTHON),--python $(PYTHON),) --frozen --extra test python -m unittest discover -s tests -t .

preverify:
	sh tests/gates/preverify.sh $(PREVERIFY_ARGS)

install-smoke:
	sh tests/integration/install-smoke.sh

claude-seat:
	sh tests/integration/claude-seat-worktree.sh

service-live:
	uv run $(if $(PYTHON),--python $(PYTHON),) --frozen --extra test python tests/integration/service-live-check.py

hooks:
	hooks_dir="$$(git rev-parse --git-common-dir)/hooks"; mkdir -p "$$hooks_dir" \
	  && ln -sfn "$$(pwd)/scripts/hooks/pre-push" "$$hooks_dir/pre-push" \
	  && echo "installed $$hooks_dir/pre-push -> scripts/hooks/pre-push"

certify:
	@test -n "$(RUNTIME)" || { echo "usage: make certify RUNTIME=codex|claude [CERTIFY_ARGS=--force]"; exit 2; }
	@unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV UV_WORKING_DIR PYTHONPATH PYTHONHOME PYTHONSAFEPATH; \
	  uv run --project "$(CURDIR)" $(if $(PYTHON),--python "$(PYTHON)",) --frozen --extra test \
	    python -I "$(CURDIR)/release/certify.py" --runtime "$(RUNTIME)" $(CERTIFY_ARGS)

release-build:
	@test -n "$(VERSION)" || { echo "usage: make $@ VERSION=<version>" >&2; exit 2; }
	@sh "$(CURDIR)/release/release.sh" build "$(VERSION)"

release-verify:
	@test -n "$(VERSION)" || { echo "usage: make $@ VERSION=<version>" >&2; exit 2; }
	@sh "$(CURDIR)/release/release.sh" verify "$(VERSION)"

release-publish:
	@test -n "$(VERSION)" || { echo "usage: make $@ VERSION=<version> [DRAFT=1]" >&2; exit 2; }
	@case "$(DRAFT)" in \
	  "") sh "$(CURDIR)/release/release.sh" publish "$(VERSION)" ;; \
	  1) sh "$(CURDIR)/release/release.sh" publish "$(VERSION)" --draft ;; \
	  *) echo "usage: make $@ VERSION=<version> [DRAFT=1]" >&2; exit 2 ;; \
	esac
