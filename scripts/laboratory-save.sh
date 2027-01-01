#!/usr/bin/env bash
# Saves the laboratory's notes on its own branch: laboratory-save.sh MESSAGE. Never writes to main.
set -euo pipefail
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add cloud/laboratory
git diff --cached --quiet && exit 0
git commit -qm "$1"
for i in 1 2 3 4 5; do
  git pull -q --rebase origin laboratory && git push -q origin HEAD:laboratory && exit 0
  sleep 5
done
exit 1
