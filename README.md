# queen-engine

A chess engine written from scratch in Rust. It plays on Lichess as
[jaqcusbot](https://lichess.org/@/jaqcusbot) from a laptop and reports to Telegram.

It began as an experiment: how much does it cost to bring the queen out first? Since
28 December 2026 the goal is strength, and the queen-first style is an option that is off.

## What we use from Stockfish

**Stockfish's scores are used for training.** Since 28 December 2026 Stockfish, running as a
separate program, scores positions from our own games. Those scores are used to
- find and group our mistakes in king defence,
- tune the king-safety numbers of our evaluation,
- train our own neural network, together with the results of the games.

Before that date Stockfish was only an opponent and a referee. The live version 2 was made
without any of its scores.

What we do not use: Stockfish's code, and its network files. The search, the evaluation, the
network, its training program and all tools here are our own. Known ideas that are described
publicly (such as singular extensions or correction history) are written again by us.
Move generation comes from the `cozy-chess` library.

Endgames with 3 to 5 pieces can be looked up in the public Syzygy tables, read with the
`pyrrhic-rs` library. The tables are outside this repository, and they are only used by the
live bot if they win their test.

## How changes are tested

Each change plays alone against the version before, from varied openings, both colours each,
until a sequential test (SPRT, 0 against 12 Elo, 5% error each way) is decided. Only proven
gains are kept. They go live together after one more match against the live version. Every version is
kept. Positions kept aside from tuning and training show whether something was really learned.

## Tests on GitHub

Since 28 December 2026 most tests run on GitHub's free machines (`.github/workflows/queue.yml`,
`lab/cloud.py`). One run plays one test, cut into parts for up to 18 machines, judges all games
with the same rules as the laptop, saves everything in `cloud/` and starts the next run. The
first test there repeats one from the laptop, to see whether both agree. Only tests of this
engine run there: no bot and no secrets. The laptop measures its own temperature and clock,
collects the results (`bot/github.py`) and plays on Lichess.

`cloud/state.json` shows what is done, `cloud/results/matches.csv` every result, and
`cloud/games/` every game. In the public repository the results of GitHub are added by the
workflow itself.

## Results so far

Elo with a 95% margin. The queen style and clock tests are fast games against ourselves.

| Test | Result |
|---|---|
| Queen style 25 / 50 / 75 / 100 against none | -15 ± 26 / -39 ± 27 / -46 ± 28 / -103 ± 29 |
| Queen style 100 against Stockfish set to 2100 / 2400 / 2700 / 3000 | +338 / +177 / -100 / -338 |
| Version 2 (whole-game clock) against version 1, 3+0 with the Lichess delay | +115 ± 46 |
| Weak squares and safe checks, first numbers | stopped at 490 games, no gain shown |

Stockfish's levels are not Lichess ratings: on Lichess, version 1 scored half a point in 8 games
against bots rated 2357 to 2730.

## The day

Lichess from 08:00 to 23:00 (UTC+3), from 1+1 to 10+5. Tests and training from 23:00 to
08:00, and whenever the bot is paused; never while it plays. Once a week 100 games against
Stockfish at rising levels show the most common way of losing.

Opponents: only bots that are online and free, near the rating where we score half. Each bot's
answers are remembered, so it is asked for games it accepts (`bot/matching.py`).

The bot also plays the arenas of the team
[Active Bot Arena](https://lichess.org/team/active-bot-arena) (`bot/arena.py`): standard chess
between 08:00 and 23:00. Other games stop five minutes before, and enough of the day's 90 bot
games are kept for them, because Lichess counts tournament games too.

At night the queue in `lab/jobs.py` runs by itself, one change per test. At 03:45 everything
that passed is put together and must beat the live version twice before it goes live at 08:00: in
600 fast games, and in 600 long ones with 60 seconds + 0.6 a side at the laptop's speed
(`lab/finals.py`, `lab/long_match.py`, `lab/promote.py`). `python -m lab.practice FOLDER` runs the whole queue once with tiny numbers.
`python -m lab.build NAME` builds the engine in two steps: same moves, about 17% faster.

## Where things are

| | |
|---|---|
| `src/` | the engine; `src/bin/`: training games, teacher, tuner, network trainer |
| `bot/` | Lichess and Telegram programs, schedule |
| `lab/` | tests and training; `lab/jobs.py` is the queue |
| `lab/results/` | all results |
| `scripts/` | `start.ps1`, `stop.ps1`, `status.ps1`, `verify.ps1` |

Secrets are only in `.env`, which is not in the repository.
