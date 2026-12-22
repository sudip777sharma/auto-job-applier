#!/usr/bin/env bash
# Clone a branch into an empty folder and run the default test suite there, so a file that
# exists only in a working tree (ignored or never added) can't hide behind a passing run.
# Run before every push:  scripts/fresh_clone_check.sh [branch]   (default: the current branch)
# Needs uv, Node.js with npm, and AJA_TEST_DATABASE_URL for the PostgreSQL tests.
set -euo pipefail
repo="$(git -C "$(dirname "$0")/.." rev-parse --show-toplevel)"
branch="${1:-$(git -C "$repo" branch --show-current)}"
work="$(mktemp -d "${TMPDIR:-/tmp}/aja-fresh-XXXXXX")"
echo "fresh clone of $branch at $(git -C "$repo" rev-parse --short "$branch") into $work"
git clone --quiet --branch "$branch" --single-branch "$repo" "$work/repo"
cd "$work/repo/agent-service"
uv venv --quiet .venv
uv pip install --quiet --python .venv/bin/python -r requirements.lock
(cd browser-harness && npm ci --silent --no-audit --no-fund)
(cd ../ui && npm ci --silent --no-audit --no-fund)  # the island page's jsdom test bundles it
.venv/bin/python -c "import app.api.main, app.launcher, app.autopilot.service" && echo "imports: ok"
.venv/bin/python -m pytest -q -p no:cacheprovider
echo "fresh clone: ok ($work, delete it when done)"
