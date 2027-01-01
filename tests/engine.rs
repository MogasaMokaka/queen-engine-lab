//! Mates, tactics, draw rules and SEE. Every test runs in parallel.

use cozy_chess::util::{display_uci_move, parse_uci_move};
use cozy_chess::{Board, Square};
use queen_engine::draw::insufficient_material;
use queen_engine::search::{Limits, MATE, SearchResult};
use queen_engine::see::see;
use queen_engine::uci::{parse_position, think};

fn board(fen: &str) -> Board {
    fen.parse().unwrap_or_else(|e| panic!("{fen}: {e}"))
}

fn deep(b: &Board, history: &[u64], depth: i32) -> SearchResult {
    let limits = Limits {
        depth: Some(depth),
        ..Limits::default()
    };
    think(b, history, limits).1
}

fn best(fen: &str, depth: i32) -> (String, i32) {
    let b = board(fen);
    let r = deep(&b, &[], depth);
    (display_uci_move(&b, r.best.unwrap()).to_string(), r.score)
}

fn mates_in(fen: &str, moves: i32) {
    let (mv, score) = best(fen, 2 * moves + 3);
    assert_eq!(score, MATE - (2 * moves - 1), "{fen} played {mv}");
}

fn finds(fen: &str, wanted: &str) {
    let b = board(fen);
    let limits = Limits {
        nodes: Some(1_500_000),
        ..Limits::default()
    };
    let mv = think(&b, &[], limits).0.unwrap();
    assert_eq!(display_uci_move(&b, mv).to_string(), wanted, "{fen}");
}

#[test]
fn mate_in_one() {
    mates_in("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1", 1);
    mates_in(
        "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2",
        1,
    );
    mates_in(
        "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 0 1",
        1,
    );
}

#[test]
fn mate_in_two() {
    mates_in("5r1k/6pp/7N/8/8/1Q6/8/6K1 w - - 0 1", 2);
    mates_in("7k/8/8/8/8/8/R7/1R4K1 w - - 0 1", 2);
}

#[test]
fn mate_in_three() {
    mates_in(
        "r1b1kb1r/pppp1ppp/5q2/4n3/3KP3/2N3PN/PPP4P/R1BQ1B1R b kq - 0 1",
        3,
    );
    mates_in(
        "r3k2r/ppp2Npp/1b5n/4p2b/2B1P2q/BQP2P2/P5PP/RN5K w kq - 1 1",
        3,
    );
}

#[test]
fn short_mates_with_few_pieces() {
    let all = include_str!("data/short_mates.txt");
    let lines: Vec<_> = all.lines().filter(|x| !x.starts_with('#')).collect();
    assert!(lines.len() >= 27);
    for (fen, moves) in lines.iter().filter_map(|x| x.split_once(';')) {
        let wanted = MATE - (2 * moves.parse::<i32>().unwrap() - 1);
        // Deeper until the shortest one is found, as in a game.
        assert!((4..=14).any(|d| best(fen, d).1 == wanted), "{fen}");
    }
}

#[test]
fn tactics_queen_sacrifice_g6() {
    finds(
        "2rr3k/pp3pp1/1nnqbN1p/3pN3/2pP4/2P3Q1/PPB4P/R4RK1 w - - 0 1",
        "g3g6",
    );
}

#[test]
fn tactics_rook_to_the_seventh() {
    finds(
        "r4q1k/p2bR1rp/2p2Q1N/5p2/5p2/2P5/PP3PPP/R5K1 w - - 0 1",
        "e7f7",
    );
}

#[test]
fn tactics_queen_sacrifice_h7() {
    finds(
        "r1bq2rk/pp3pbp/2p1p1pQ/7P/3P4/2PB1N2/PP3PPR/2KR4 w - - 0 1",
        "h6h7",
    );
}

#[test]
fn tactics_queen_check_c4() {
    finds("5k2/6pp/p1qN4/1p1p4/3P4/2PKP2Q/PP3r2/3R4 b - - 0 1", "c6c4");
}

#[test]
fn tactics_quiet_rook_move() {
    finds("7k/p7/1R5K/6r1/6p1/6P1/8/8 w - - 0 1", "b6b7");
}

#[test]
fn tactics_knight_wins_queen() {
    finds(
        "rnbqkb1r/pppp1ppp/8/4P3/6n1/7P/PPPNPPP1/R1BQKBNR b KQkq - 0 1",
        "g4e3",
    );
}

#[test]
fn stalemate_checkmate_and_no_moves() {
    let stalemate = board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1");
    let r = deep(&stalemate, &[], 4);
    assert!(r.best.is_none());
    assert_eq!(r.score, 0);
    // With a queen up, do not stalemate: a win must still be seen.
    let (_, score) = best("7k/8/6K1/8/8/8/8/5Q2 w - - 0 1", 6);
    assert_eq!(score, MATE - 1);
}

#[test]
fn fifty_move_rule() {
    // One quiet move from the limit: no mate in one, so it is a dead draw.
    let (_, score) = best("7k/8/8/8/8/8/1R6/K7 w - - 99 120", 6);
    assert_eq!(score, 0);
    // Mate on the board beats the fifty-move count.
    let (_, score) = best("6k1/5ppp/8/8/8/8/8/R3K3 w - - 99 120", 4);
    assert_eq!(score, MATE - 1);
}

#[test]
fn takes_perpetual_when_losing() {
    // Black is far ahead and threatens mate, but the queen never stops checking.
    let (_, score) = best("6k1/6p1/8/7Q/8/8/rr4PP/6K1 w - - 0 1", 12);
    assert_eq!(score, 0);
}

#[test]
fn repetition_is_scored_as_a_draw() {
    // Shuffling back reaches the start position for the third time.
    let (b, h) = parse_position("startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1").unwrap();
    assert_eq!(h.len(), 7);
    let r = deep(&b, &h, 1);
    let mv = parse_uci_move(&b, "f6g8").unwrap();
    assert!(b.is_legal(mv));
    // Black is not worse than the draw that is on offer.
    assert!(r.score >= 0, "{}", r.score);
}

#[test]
fn material_draws() {
    for fen in [
        "8/8/4k3/8/8/3K4/8/8 w - - 0 1",
        "8/8/4k3/8/8/3KN3/8/8 w - - 0 1",
        "8/8/4k3/8/8/3KB3/8/8 b - - 0 1",
        "8/8/4k1b1/8/8/4KB2/8/8 b - - 0 1",
    ] {
        let b = board(fen);
        let same_colour =
            b.pieces(cozy_chess::Piece::Bishop)
                .into_iter()
                .fold([0; 2], |mut n, s: Square| {
                    n[(s.file() as usize + s.rank() as usize) % 2] += 1;
                    n
                });
        assert_eq!(
            insufficient_material(&b),
            same_colour[0] == 0 || same_colour[1] == 0,
            "{fen}"
        );
    }
    assert!(!insufficient_material(&board(
        "8/8/4k3/8/8/3KP3/8/8 w - - 0 1"
    )));
    assert!(!insufficient_material(&board(
        "8/8/4k3/8/8/2NKB3/8/8 w - - 0 1"
    )));
    assert!(!insufficient_material(&board(
        "8/8/4k1n1/8/8/3KB3/8/8 w - - 0 1"
    )));
}

#[test]
fn exchange_values() {
    for (fen, mv, wanted) in [
        (
            "1k1r4/1pp4p/p7/4p3/8/P5P1/1PP4P/2K1R3 w - - 0 1",
            "e1e5",
            100,
        ),
        (
            "1k1r3q/1ppn3p/p4b2/4p3/8/P2N2P1/1PP1R1BP/2K1Q3 w - - 0 1",
            "d3e5",
            -220,
        ),
        ("4k3/8/2p5/3p4/8/8/3Q4/4K3 w - - 0 1", "d2d5", -850),
        ("4k3/8/8/3p4/8/8/3Q4/4K3 w - - 0 1", "d2d5", 100),
        ("4k3/8/2p5/8/8/8/3Q4/4K3 w - - 0 1", "d2d5", -950),
        ("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8q", 850),
        ("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6", 100),
    ] {
        let b = board(fen);
        assert_eq!(
            see(&b, parse_uci_move(&b, mv).unwrap()),
            wanted,
            "{fen} {mv}"
        );
    }
}

#[test]
fn position_parsing() {
    assert!(parse_position("startpos moves e2e5").is_err());
    assert!(parse_position("fen nonsense").is_err());
    // Castling arrives as e1g1 and must be understood.
    let (b, _) = parse_position("startpos moves e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 e1g1").unwrap();
    assert_eq!(b.king(cozy_chess::Color::White), Square::G1);
}
