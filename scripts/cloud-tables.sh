#!/usr/bin/env bash
# Endgame tables with 3 to 5 pieces, once; after that they come from GitHub's cache.
# One connection, limited speed, as on the laptop.
set -euo pipefail
mkdir -p "$HOME/queen-tools/syzygy/wdl" "$HOME/queen-tools/syzygy/dtz"  # a fresh machine has none of these
cd "$HOME/queen-tools/syzygy"
for k in wdl dtz; do
  ext=$([ $k = wdl ] && echo rtbw || echo rtbz)
  curl -sf -A generic-client "https://tablebase.lichess.ovh/tables/standard/3-4-5-$k/" |
    grep -oE "href=\"[A-Za-z]+\.$ext\"" | cut -d'"' -f2 | while read -r f; do
      curl -sf -A generic-client --limit-rate 5000k --retry 8 --retry-delay 20 -o "$k/$f" \
        "https://tablebase.lichess.ovh/tables/standard/3-4-5-$k/$f"
    done
  bytes=$(find $k -type f -printf '%s\n' | awk '{s+=$1} END {print s}')
  [ "$bytes" = "$([ $k = wdl ] && echo 396105616 || echo 587852304)" ] || { echo "$k is not complete"; exit 1; }
done
du -sm wdl dtz
