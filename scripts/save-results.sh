#!/usr/bin/env bash
# Saves a finished test of the queue on GitHub: save-results.sh NAME. First the result alone, then the
# version state that follows from it, made from the newest files: the nightly learning writes those too, and
# a conflict there once could have lost a whole match.
set -euo pipefail
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add cloud
git commit -qm "Results: $1"
for i in 1 2 3 4 5; do
  if git pull -q --rebase origin main; then
    result=$(git rev-parse HEAD)
    python -m lab.auto_manifest || echo "::warning::The version state could not be refreshed; the result is saved."
    git add cloud
    git commit -qm "Versions after $1" || true
    git push -q origin HEAD:main && exit 0
    git reset -q --hard "$result"
  fi
  sleep 5
done
exit 1
