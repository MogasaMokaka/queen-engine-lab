# Idea C: threats as inputs (plan for March)

The idea was seen in MoruMori (GPL-3.0); only the idea, see `README.md`. Besides "which piece stands where", the network would
also be told "which piece attacks which". **Nothing of this is trained or plays.** Only its cost was measured, on 1 January 2027.

## What was measured

`src/threat_cost.rs`, compiled only with `--features threat-cost`, does the additional work such a network needs: it finds all
pairs "piece attacks piece", compares them with the position before, adds and takes away one row of 1,024 small numbers for
each change, for both sides, and joins the result with the usual hidden layer. Its numbers are noise and the score is
untouched, so both programs search exactly the same positions.

| Machine | Positions a second, as now | With threats | Left |
|---|---|---|---|
| GitHub, ARM (not the phone) | 1,174,500 | 418,400 | 36% |
| GitHub, x86 | 1,063,600 | 341,200 | 32% |
| A laptop, x86 | 671,600 | 204,100 | 30% |

Middle value of four runs each, one thread.

- On average 18 such pairs in a position of our own games (4,286 positions), and about 5 change with a move.
- In the search this test changes far more: 17 to 22 rows for each scored position. Probably because it always starts from the
  last position scored one move earlier, which is often not the real one before; this was not looked into. At most 24 rows are
  added and 24 taken away for each position; what is beyond that is left out. The pieces alone change 2 to 4 rows with a move.
- The table of weights is large: 60,000 rows of 1,024 numbers, 61 MB, against 12.6 MB for the whole network today.

**What this does not say:** it is a first, simple version. It was not made fast by hand, and the phone itself was not measured. A good
version should cost less; how much less is not known. How much strength threats would bring us is not known.

## Decision

Stopped early, as the owner's rule says: in this form it costs about two thirds of the speed. My judgement: too much to win back. Nothing is trained for it,
and no graphics hours are used. Ideas A and B get the time.

## Plan for March, in this order. Stop at the first "no".

1. **Make it cheap first, without any training.** Goal: at least 80% of today's speed on ARM, measured the same way.
   - Start from the right position before, as the usual layer does (`nnue.rs`, `update`), and take several moves in one step.
   - Fewer kinds of threats: leave out what says little (king attacks, pawn attacks pawn, equal pieces attacking each other counted once).
   - A smaller layer for threats, 256 instead of 1,024, beside the usual one.
   - Find changed attacks from the squares that changed, not from the whole board.
   - Rows added with hand-written NEON and AVX2 code, several rows at once.
2. **Measure on the phone**, with the owner, in Termux: `bench` of both programs, three times each.
3. **The trainer:** a new kind of input in `kaggle/trainer/trainer.rs`; the same check as today (`laboratory/scores.py`): trainer and
   engine must give the same score.
4. **A tiny training** of a few minutes as proof of the whole way.
5. **One real training** from nothing, and one of today's kind with the same data and length beside it. Otherwise nobody can say whether
   the threats or the training made the difference.
6. **Matches** as for A and B: fast, long, phone speed, against the newest approved version. Three clear failures close the idea.

Steps 1 and 2 cost no graphics hours. Whether step 5 is worth it is the owner's decision.
