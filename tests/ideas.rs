//! Switches for chess ideas that are off by default. In a file of its own, because the
//! switches count for the whole program; one test, so that nothing runs beside it.

use cozy_chess::{Board, Piece};
use queen_engine::params;
use queen_engine::search::{Limits, SearchResult};
use queen_engine::uci::think;

fn deep(fen: &str, depth: i32) -> (Board, SearchResult) {
    let b: Board = fen.parse().unwrap();
    let limits = Limits {
        depth: Some(depth),
        ..Limits::default()
    };
    let r = think(&b, &[], limits).1;
    (b, r)
}

#[test]
fn switches_give_legal_and_sensible_moves() {
    // Worse for the side to move, so the search for traps really runs.
    let worse = [
        "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R b KQ - 0 9",
        "r2q1rk1/1b2bppp/p1n1pn2/1p6/3P4/1BN2N2/PP3PPP/R1BR2K1 w - - 0 14",
        "4rrk1/pp1n1ppp/2p5/3p4/3P1P2/2PB4/P1P3PP/4RRK1 w - - 0 18",
        "2r3k1/pp3ppp/4p3/3pP3/3P4/P4P2/1P1R2PP/6K1 w - - 0 25",
    ];
    let before: Vec<_> = worse.iter().map(|f| deep(f, 10).1).collect();
    assert!(params::set("TRAP", 1));
    for (fen, old) in worse.iter().zip(&before) {
        let (b, r) = deep(fen, 10);
        let mv = r.best.unwrap();
        assert!(b.is_legal(mv), "{fen}");
        // Two searches never agree exactly; a trap must not cost anything real.
        assert!(r.score > old.score - 60, "{fen}: {} {}", r.score, old.score);
    }
    params::set("TRAP", 0);

    // The knight forks king and queen; a new queen would only draw or lose.
    let fork = "8/3q1P1k/8/8/8/8/6PP/6K1 w - - 0 1";
    for way in [0, 1, 2] {
        params::set("KNIGHT_PROMOTION", way);
        let (_, r) = deep(fork, 8);
        assert_eq!(r.best.unwrap().promotion, Some(Piece::Knight), "{way}");
    }
    params::set("KNIGHT_PROMOTION", 0);
    // Here a queen or a rook mates at once.
    let (_, r) = deep("7k/5P2/6K1/8/8/8/8/8 w - - 0 1", 8);
    let made = r.best.unwrap().promotion;
    assert!(made == Some(Piece::Queen) || made == Some(Piece::Rook));

    // White is far behind and has only the endless checks on e8 and h5. They stay the best move;
    // the draw just counts a little less than nothing while the board is still full.
    let checks = "6k1/6p1/4p3/7Q/8/2q5/rr6/n5RK w - - 0 1";
    for (dislike, score) in [(0, 0), (30, -30)] {
        assert!(params::set("DRAW_DISLIKE", dislike));
        let (_, r) = deep(checks, 12);
        assert_eq!(r.best.unwrap().to_string(), "h5e8", "{dislike}");
        assert_eq!(r.score, score, "{dislike}");
    }
    params::set("DRAW_DISLIKE", 0);

    // S1hn against us, 30 December: every sensible move draws, but Kg7 loses the pawn on c5 for
    // nothing. The rook can protect it. Without the network, as here, the score is seldom exactly
    // level, and then the switch must do nothing; lab/look.py asks the whole engine.
    let ending = "8/5p1k/2R5/2p4K/6PP/5r2/8/8 b - - 4 74";
    assert!(params::set("DRAW_KEEP", 20));
    let (b, r) = deep(ending, 16);
    let mv = r.best.unwrap();
    assert!(b.is_legal(mv));
    if r.score == 0 {
        assert_eq!(mv.to_string(), "f3c3");
    }
    params::set("DRAW_KEEP", 0);
}
