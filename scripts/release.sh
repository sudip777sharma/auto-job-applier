#!/usr/bin/env bash
# Mark this commit as checked. Every laptop start brings the last marked version and nothing that came after it.
# Run it only after all tests passed (docs/TEST_STRATEGY.md):
#   scripts/release.sh "777 unit tests, 92 browser tests" "What is new, one line each" "And another"
# It builds the screens, so that no laptop has to, writes release.json and commits. Pushing is up to you.
set -euo pipefail
cd "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
[ -z "$(git status --porcelain)" ] || { echo "commit or put away your changes first"; exit 1; }
[ $# -ge 2 ] || { sed -n 2,6p scripts/release.sh; exit 1; }
(cd ui && npm run build --silent)
rm -rf ui/built && cp -r ui/dist ui/built
python3 - "$(git rev-parse --short=7 HEAD)" "$@" <<'PY'
import json, sys, time
# The commit is named so that this file changes with every release: its last change is what the laptop looks for.
note = {"at": time.strftime("%-d %B %Y"), "commit": sys.argv[1], "checked": sys.argv[2], "new": sys.argv[3:]}
open("release.json", "w", encoding="utf-8").write(json.dumps(note, indent=2, ensure_ascii=False) + "\n")
PY
git add ui/built release.json
git diff --cached --quiet -- release.json && { echo "release.json didn't change, so no laptop would take this"; exit 1; }
git commit -q -m "Release: checked with $1"
git log -1 --format="marked %h, push it with: git push"
