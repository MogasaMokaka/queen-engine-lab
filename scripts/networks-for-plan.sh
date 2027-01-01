#!/usr/bin/env bash
# A machine of the test queue fetches only the networks that its plan ($PLAN) names, and the live one. Any
# other kind of work, and any doubt, gets all of them.
set -euo pipefail
F=cloud/results/network
all() { git sparse-checkout add "/$F/*.nn"; echo "all networks: $(ls $F/*.nn | wc -l)"; exit 0; }
kind=$(jq -r '.kind // ""' <<<"$PLAN")
case "$kind" in sprt | final | long | short | hash | book | wide | weaker | clock | proof) ;; *) all ;; esac
live=$(cat cloud/laptop.json cloud/results/daily/update_manifest.json 2>/dev/null || true)
names=$(grep -ohE '[A-Za-z0-9-]+\.nn' <<<"$PLAN $live" | sort -u || true)
[ -n "$names" ] || all
for n in $names; do git sparse-checkout add "/$F/$n"; done
for n in $(grep -ohE '[A-Za-z0-9-]+\.nn' <<<"$PLAN" | sort -u); do [ -f "$F/$n" ] || { echo "$n is not there"; all; }; done
ls -la $F/*.nn
