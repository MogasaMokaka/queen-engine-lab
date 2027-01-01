#!/usr/bin/env bash
# Style tuning and one test per new queen term and for the book. Resumable.
# Side A has the change, side B is QueenStyle 100 as it was.
set -e
cd "$(dirname "$0")/.."
ENGINE=../queen-tools/builds/part-a.exe
t() { local name=$1; shift; python -m lab.match "$name" --a-cmd $ENGINE --b-cmd $ENGINE --games 400 --tc 2+0.02 "$@"; }
plain="OwnBook=false"
until grep -q ALL-DONE logs/phase4.log; do sleep 5; done
t T_margin25 --a $plain "Style Margin=25" --b $plain
t T_half --a $plain "Style Develop=18" "Style Space=1" "Style Near=2" "Style Support=4" "Style Castle=15" --b $plain
t P_keep --a $plain "Style Keep=20" --b $plain
t P_team --a $plain "Style Team=6" --b $plain
t P_storm --a $plain "Style Storm=10" --b $plain
t P_fork --a $plain "Style Fork=25" --b $plain
t P_book --a OwnBook=true --b $plain --openings book_openings.epd
t P_qa5_vs_qd6 --a "Book Scandinavian=1" --b "Book Scandinavian=2" --openings scandinavian.epd
echo ALL-DONE
