#!/usr/bin/env bash
# Saves the nightly learning on GitHub. The queue writes some of the same files (tests, versions), so those
# are made again from the newest state before every attempt: two saves at once can never spoil each other.
set -euo pipefail
D=cloud/results/daily
OWN=(analysis.json mistake_exam.jsonl opening_fixes.json seen.json train_mix.json unchecked.jsonl book_candidate.txt
  lessons-own.bin.gz lessons-pool.bin.gz lessons.json)
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
keep=$(mktemp -d)
for f in "${OWN[@]}"; do [ ! -f "$D/$f" ] || cp "$D/$f" "$keep/"; done
for i in 1 2 3 4 5; do
  git fetch -q origin main
  git reset -q --hard origin/main
  cp "$keep"/* "$D/"
  python -m lab.daily_fixes
  python -m lab.auto_manifest
  for f in "${OWN[@]}" exam_results.json play_fixes.json queued_tests.json candidates.json match_fingerprints.json update_manifest.json; do
    [ ! -f "$D/$f" ] || git add -- "$D/$f"
  done
  git commit -qm "Daily learn: analysis, exam, candidates, fingerprints, manifest" || { echo "Nothing new."; exit 0; }
  git push -q origin HEAD:main && exit 0
  sleep 5
done
echo "The nightly learning could not be saved." >&2
exit 1
