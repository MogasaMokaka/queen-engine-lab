#!/usr/bin/env bash
# The full strength experiment. Safe to stop and start again: finished chunks are kept.
set -e
cd "$(dirname "$0")/.."
m() { python -m lab.match "$@" --concurrency 7; }
m A_style100 --a QueenStyle=100 --b QueenStyle=0 --games 400 --tc 2+0.02
for e in 2100 2400 2700 3000; do
  m "C_sf$e" --a QueenStyle=100 --stockfish-elo $e --games 100 --tc 4+0.04
done
for q in 25 50 75; do
  m "B_style$q" --a QueenStyle=$q --b QueenStyle=0 --games 400 --tc 2+0.02
done
echo ALL-DONE
