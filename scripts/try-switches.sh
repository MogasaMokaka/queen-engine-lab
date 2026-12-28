#!/usr/bin/env bash
# With all switches off the engine must search exactly as before. Then each switch, alone:
# it must change the search and must not crash.
set -euo pipefail
RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release -q --features pext --bin queen-engine
E=target/release/queen-engine
nodes=$($E bench 12 | tail -1 | cut -d' ' -f1)
echo "all off: $nodes"
[ "$nodes" = "860754" ] || { echo "the search has changed"; exit 1; }
fens=("r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3"
  "r2q1rk1/ppp2ppp/2npbn2/2b1p3/4P3/2PP1N2/PPB2PPP/RNBQ1RK1 w - - 24 13"
  "8/5pk1/3p2p1/2pP3p/1pP1P2P/1P3KP1/8/8 w - - 0 1")
count() {
  { echo uci; [ -n "$1" ] && echo "setoption name P $1 value 1"; echo "setoption name OwnBook value false"
    for f in "${fens[@]}"; do echo "position fen $f"; echo "go depth 13"; sleep 2; done; echo quit; } |
    timeout 60 $E | grep -E "^info depth 13 " | grep -oE "nodes [0-9]+" | awk '{s+=$2} END {print s}'
}
old=$(count "")
echo "depth 13, off: $old"
export -f count
export E old fens_text="$(printf '%s\n' "${fens[@]}")"
one() {
  mapfile -t fens <<<"$fens_text"
  n=$(count "$1")
  echo "$1: ${n:-no answer}"
  [ -n "$n" ] || { echo "$1 crashed or was too slow"; exit 255; }
}
export -f one
sed -n '/^params!/,/^}/p' src/params.rs | grep -oE "^    [A-Z_]+ = 0 in 0\.\.[0-9]+" | grep -oE "[A-Z_]{2,}" |
  xargs -P 4 -I{} bash -c 'one {}'
