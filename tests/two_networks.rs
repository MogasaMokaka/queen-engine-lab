//! More than one network at once: for every second thread, and for endgames. One test only, because
//! the networks belong to the whole program.

use cozy_chess::Board;
use queen_engine::nnue::{self, Accumulator, INPUTS, Network, Role, SCALE, STAGES};
use queen_engine::search::{Limits, Signals, Worker, go};
use queen_engine::tt::Tt;

const WIDTH: usize = 256;

fn network(seed: u32) -> String {
    let mut x = seed;
    let mut some = |limit: i32, count: usize| -> Vec<i16> {
        let mut next = || {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            ((x >> 16) as i32 % (2 * limit + 1) - limit) as i16
        };
        (0..count).map(|_| next()).collect()
    };
    let (weights, bias) = (some(40, INPUTS * WIDTH), some(90, WIDTH));
    let out = some(20, 2 * STAGES * WIDTH);
    let net = Network::new(WIDTH, (1, true, SCALE), &weights, &bias, &out, [0; STAGES]);
    let file = std::env::temp_dir().join(format!("queen-two-{}-{seed}.nn", std::process::id()));
    std::fs::write(&file, net.to_bytes()).unwrap();
    file.to_str().unwrap().into()
}

/// Positions looked at, and the score: together they say which network was asked.
fn search(fen: &str, threads: usize, endgame_pieces: u32) -> (u64, i32) {
    let board: Board = fen.parse().unwrap();
    let mut workers: Vec<Worker> = (0..threads).map(|_| Worker::new()).collect();
    let limits = Limits {
        depth: Some(7),
        endgame_pieces,
        ..Limits::default()
    };
    let (tt, signals) = (Tt::new(16), Signals::new(false));
    let r = go(&board, &[], &mut workers, &tt, &signals, limits, false);
    assert!(r.best.is_some());
    (r.nodes, r.score)
}

#[test]
fn each_network_is_used_where_it_belongs() {
    let (one, two) = (network(11), network(22));
    let middle = "r1bq1rk1/pp2bppp/2n1pn2/2pp4/3P1B2/2PBPN2/PP1N1PPP/R2QK2R w KQ - 0 8";
    let few = "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1"; // 10 pieces
    nnue::load(&two).unwrap();
    let only_two = (search(middle, 1, 0), search(few, 1, 0));
    nnue::load(&one).unwrap();
    let only_one = (search(middle, 1, 0), search(few, 1, 0));
    assert_ne!(only_one.0, only_two.0);
    assert_ne!(only_one.1, only_two.1);

    // Loaded but not switched on: the same search to the last position.
    nnue::load_as(Role::Endgame, &two).unwrap();
    nnue::load_as(Role::Second, &two).unwrap();
    assert_eq!(only_one, (search(middle, 1, 0), search(few, 1, 0)));

    // The endgame network plays all of an endgame and nothing of the middlegame. At the border
    // and above it, where captures lead into its part, the other one takes its share.
    assert_eq!(search(few, 1, 10), only_two.1);
    assert_eq!(search(middle, 1, 10), only_one.0);
    assert_ne!(search(few, 1, 9), only_one.1);
    assert_ne!(search(few, 1, 9), only_two.1);

    // Several threads, half of them with the second network, and no crash while changing over.
    for threads in [2, 4, 8] {
        search(middle, threads, 20);
        search(few, threads, 9);
    }
    nnue::load_as(Role::Endgame, "").unwrap();
    assert_eq!(search(few, 1, 10), only_one.1);

    // Each network counts alone what it would count anyway.
    let b: Board = few.parse().unwrap();
    let net = nnue::used_as(Role::Second).unwrap();
    assert_eq!(net.to_bytes(), std::fs::read(&two).unwrap());
    assert_eq!(
        Accumulator::new(net).score(net, &b, 0),
        Accumulator::new(net).score(net, &b, 3)
    );
    for f in [one, two] {
        std::fs::remove_file(f).unwrap();
    }
}
