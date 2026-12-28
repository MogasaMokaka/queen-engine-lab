//! Queen-first style: exact equality at level 0, the cap, and mined positions
//! where the queen move is either a trap or the best move (judged by Stockfish).
//!
//! Three of the 18 mined "best move" positions were left out: one is beyond the
//! normal engine too, and in two the side to move is already losing.

use cozy_chess::util::display_uci_move;
use cozy_chess::{Board, Color, Piece};
use queen_engine::search::Limits;
use queen_engine::style::{CAP, Facts, MAX_MARGIN, Style, bonus};
use queen_engine::uci::think;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

const NODES: u64 = 400_000;

fn style(level: i32, side: Color) -> Style {
    Style {
        level,
        side,
        ..Style::default()
    }
}

/// Plays every position on several threads and returns the lines that fail.
fn failures(data: &str, ok: impl Fn(&str, &str) -> bool + Sync) -> (usize, Vec<String>) {
    let lines: Vec<&str> = data.lines().filter(|l| !l.is_empty()).collect();
    let next = AtomicUsize::new(0);
    let bad = std::sync::Mutex::new(Vec::new());
    std::thread::scope(|s| {
        for _ in 0..4 {
            s.spawn(|| {
                while let Some(line) = lines.get(next.fetch_add(1, Relaxed)) {
                    let mut parts = line.split(';');
                    let (fen, marked) = (parts.next().unwrap(), parts.next().unwrap());
                    let b: Board = fen.parse().unwrap();
                    let limits = Limits {
                        nodes: Some(NODES),
                        style: style(100, b.side_to_move()),
                        ..Limits::default()
                    };
                    let mv = think(&b, &[], limits).0.unwrap();
                    let played = display_uci_move(&b, mv).to_string();
                    if !ok(&played, marked) {
                        bad.lock().unwrap().push(format!("{line} played {played}"));
                    }
                }
            });
        }
    });
    (lines.len(), bad.into_inner().unwrap())
}

#[test]
fn never_walks_into_a_queen_trap() {
    let (n, bad) = failures(include_str!("data/queen_trap.txt"), |played, trap| {
        played != trap
    });
    assert!(n >= 8, "too few positions: {n}");
    assert!(bad.is_empty(), "{bad:#?}");
}

#[test]
fn plays_the_strong_active_queen_move() {
    let (n, bad) = failures(include_str!("data/queen_play.txt"), |played, best| {
        played == best
    });
    assert!(n >= 8, "too few positions: {n}");
    assert!(bad.is_empty(), "{bad:#?}");
}

#[test]
fn level_zero_ignores_every_style_setting() {
    let b: Board = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"
        .parse()
        .unwrap();
    let run = |style| {
        let limits = Limits {
            depth: Some(10),
            style,
            ..Limits::default()
        };
        let (mv, r) = think(&b, &[], limits);
        (mv, r.score, r.nodes)
    };
    let wild = Style {
        develop: 200,
        space: 50,
        near: 50,
        support: 90,
        castle: 200,
        trapped: 200,
        keep: 200,
        team: 200,
        storm: 200,
        fork: 200,
        book: true,
        margin: MAX_MARGIN,
        ..style(0, Color::Black)
    };
    assert_eq!(run(Style::default()), run(wild));
}

#[test]
fn style_can_never_outweigh_a_minor_piece() {
    const { assert!(2 * CAP + MAX_MARGIN < 320) };
    let wild = Style {
        develop: 200,
        space: 200,
        near: 200,
        support: 200,
        castle: 200,
        trapped: 200,
        keep: 200,
        team: 200,
        storm: 200,
        fork: 200,
        ..style(100, Color::White)
    };
    for fen in [
        "r1b1k2r/ppppqppp/2n2n2/8/1bB1P2Q/2N2N2/PPP2PPP/R1B2RK1 w kq - 5 8",
        "1k6/8/8/8/8/6p1/5p2/K6Q w - - 0 1",
    ] {
        let b: Board = fen.parse().unwrap();
        assert!(!b.colored_pieces(Color::White, Piece::Queen).is_empty());
        for (light, helpers) in [(0, 9), (!0, 0)] {
            let facts = Facts {
                enemy_light: cozy_chess::BitBoard(light),
                helpers,
                phase: 24,
                enemy_all: cozy_chess::BitBoard(light),
                minors: cozy_chess::BitBoard(!light),
                score: 0,
            };
            let v = bonus(&b, &wild, &facts);
            assert!(v.abs() <= CAP, "{fen}: {v}");
        }
    }
}
