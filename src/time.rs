//! Turns clock information into thinking time that can never flag.

use crate::params;

#[derive(Clone, Copy, Debug, Default)]
pub struct Clock {
    pub time: Option<u64>,
    pub inc: u64,
    pub moves_to_go: Option<u64>,
    pub movetime: Option<u64>,
    /// Our clock at the start of the game, if known.
    pub at_start: Option<u64>,
    /// Moves we have made so far.
    pub played: u64,
    /// Pieces of both sides on the board, kings and pawns included.
    pub pieces: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Budget {
    /// Do not start another iteration after this many milliseconds.
    pub soft: u64,
    /// Abort the search after this many milliseconds.
    pub hard: u64,
}

/// `overhead` covers network and process delay. `cap` limits one move (0 = no cap).
pub fn budget(c: Clock, overhead: u64, cap: u64) -> Option<Budget> {
    let cap = if cap == 0 { u64::MAX } else { cap };
    if let Some(mt) = c.movetime {
        let t = mt.saturating_sub(overhead.min(mt / 10)).clamp(1, cap);
        return Some(Budget { soft: t, hard: t });
    }
    let time = c.time?;
    // Never plan with more than what is left after the safety margin.
    let usable = time.saturating_sub(overhead).max(1);
    let (soft, hard) = match c.moves_to_go {
        Some(n) => {
            let n = n.clamp(1, 40);
            let soft = usable / (n + 1) + c.inc * 3 / 4;
            (soft, (soft * 4).min(usable * 6 / 10))
        }
        None if !params::CLOCK_PLAN.on() => {
            let soft = usable / 26 + c.inc * 3 / 4;
            (soft, (soft * 4).min(usable * 3 / 10))
        }
        None => {
            // Every move costs the delay as well, so without an increment a long endgame
            // needs its own share: enough for `CLOCK_RESERVE` moves, but at most four fifths
            // of the clock. It shrinks with every move played.
            // With one, only what it gives beyond the delay is ours to spend, and the delay of
            // a few moves stays on the clock.
            let extra = c.inc.saturating_sub(overhead);
            let reserve = if extra > 0 {
                (overhead * 12).min(usable * 4 / 5)
            } else if params::CLOCK_BY_PIECES.on() {
                // How long games still last, measured in 87 of our Lichess games and 598 long test
                // games: with 32 pieces 19 of 20 end within 122 moves, with 18 within about 90.
                // Below that it stays about the same.
                let moves = (params::CLOCK_BASE.get() as u64 + c.pieces * 9 / 4)
                    .max(params::CLOCK_ENDING.get() as u64);
                let most = c.at_start.unwrap_or(time) * 4 / 5 / overhead.max(1);
                overhead * moves.min(most)
            } else {
                let moves = (c.at_start.unwrap_or(time) * 4 / 5 / overhead.max(1))
                    .min(params::CLOCK_RESERVE.get() as u64);
                let floor = params::CLOCK_FLOOR.get() as u64;
                let least = (params::CLOCK_LEAST.get() as u64).min(moves * floor / 20);
                overhead * moves.saturating_sub(c.played).max(least)
            };
            // The first moves are the easiest, so they get a smaller share.
            let early = (params::CLOCK_EARLY.get() as u64).saturating_sub(c.played);
            let share = params::CLOCK_SHARE.get() as u64 + early;
            let free = usable.saturating_sub(reserve);
            let extra = extra.min(free / 4); // near the reserve the clock fills up again first
            let most = usable * 3 / 10;
            let soft = ((free / share).max(usable / 1000) + extra * 3 / 4).min(most);
            let hard = (soft * 5).min((free / 8).max(usable / 500) + extra);
            (soft, hard.min(most))
        }
    };
    let hard = hard.clamp(1, cap);
    Some(Budget {
        soft: soft.clamp(1, hard),
        hard,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hard_limit_always_leaves_time_on_the_clock() {
        for time in [1, 5, 20, 50, 100, 500, 1_000, 60_000, 600_000] {
            for inc in [0, 10, 100, 1_000, 5_000] {
                for overhead in [0, 10, 50, 300] {
                    for mtg in [None, Some(1), Some(10), Some(40)] {
                        let c = Clock {
                            time: Some(time),
                            inc,
                            moves_to_go: mtg,
                            movetime: None,
                            at_start: None,
                            played: 0,
                            pieces: 32,
                        };
                        let b = budget(c, overhead, 0).unwrap();
                        assert!(b.soft >= 1 && b.soft <= b.hard);
                        assert!(b.hard <= time.saturating_sub(overhead).max(1));
                    }
                }
            }
        }
    }

    #[test]
    fn very_long_games_without_increment_never_flag() {
        params::set("CLOCK_PLAN", 1);
        // One in four of the first 60 moves takes the longest allowed time, and every move
        // loses the full delay on top. (clock, delay, length of the game in our moves)
        // The second plan is the one whose reserve follows the pieces: they leave the board slowly.
        for (time, delay, length, by_pieces) in [
            (60_000, 200, 130, 0),
            (60_000, 450, 80, 0),
            (180_000, 450, 165, 0),
            (300_000, 450, 165, 0),
            (10_000, 10, 165, 0),
            (60_000, 200, 130, 1),
            (60_000, 450, 80, 1),
            (180_000, 450, 165, 1),
            (300_000, 450, 165, 1),
        ] {
            params::set("CLOCK_BY_PIECES", by_pieces);
            let mut left: u64 = time;
            for number in 0..length {
                let c = Clock {
                    time: Some(left),
                    at_start: Some(time),
                    played: number,
                    pieces: 32u64.saturating_sub(number / 3).max(6),
                    ..Clock::default()
                };
                let b = budget(c, delay, 0).unwrap();
                let spent = if number < 60 && number % 4 == 0 {
                    b.hard
                } else {
                    b.soft
                } + delay;
                assert!(spent < left, "{time} ms flagged at move {number}");
                left -= spent;
            }
        }
        params::set("CLOCK_BY_PIECES", 0);
    }

    #[test]
    fn increment_games_keep_time_for_slow_moves() {
        params::set("CLOCK_PLAN", 1);
        // Every move takes the longest allowed time and loses the usual delay, and one in ten
        // loses 1.6 seconds. (clock, increment)
        for (time, inc) in [
            (60, 1),
            (120, 1),
            (180, 2),
            (300, 3),
            (600, 5),
            (60, 2),
            (60, 5),
        ] {
            let (mut left, inc) = (time * 1_000, inc * 1_000);
            for number in 0..200 {
                let c = Clock {
                    time: Some(left),
                    inc,
                    at_start: Some(time * 1_000),
                    played: number,
                    ..Clock::default()
                };
                let b = budget(c, 515, 0).unwrap();
                let delay = if number % 10 == 9 { 1_600 } else { 470 };
                let spent = if number % 3 == 0 { b.hard } else { b.soft } + delay;
                assert!(
                    spent + 1_000 < left,
                    "{time}+{inc}: {left} ms left at move {number}"
                );
                left = left - spent + inc;
            }
        }
    }

    #[test]
    fn cap_limits_every_mode() {
        let clock = Clock {
            time: Some(600_000),
            inc: 5_000,
            ..Clock::default()
        };
        assert!(budget(clock, 50, 1_000).unwrap().hard <= 1_000);
        let fixed = Clock {
            movetime: Some(5_000),
            ..Clock::default()
        };
        assert_eq!(budget(fixed, 50, 1_000).unwrap().hard, 1_000);
    }

    #[test]
    fn no_clock_means_no_budget() {
        assert!(budget(Clock::default(), 50, 1_000).is_none());
    }
}
