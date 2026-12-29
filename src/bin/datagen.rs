//! Makes training positions for our own network from our own games.
//!
//! datagen FOLDER THREADS TARGET_POSITIONS [STARTS]
//!
//! Moves and scores come from the same short search with no style added. Finished files are
//! never touched again; each holds about a minute of games, so a power cut costs at most that.
//!
//! Games begin from random openings, from the positions in the STARTS file (one FEN a line:
//! king attacks and positions an earlier network got wrong), from random endgames, and from
//! openings with a piece missing, so that the network also sees uneven positions.

use cozy_chess::{Board, Color, Move, Piece};
use queen_engine::draw::{has_legal_move, insufficient_material, repetition_key};
use queen_engine::record::{RECORD, pack};
use queen_engine::search::{Limits, MATE_BOUND, Signals, Worker, go};
use queen_engine::style::Style;
use queen_engine::tt::Tt;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const NODES: u64 = 5_000;
const GAMES_PER_FILE: usize = 40;

/// xorshift64*: enough for picking random opening moves.
struct Dice(u64);

impl Dice {
    fn below(&mut self, n: usize) -> usize {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        ((self.0.wrapping_mul(0x2545_F491_4F6C_DD1D) >> 33) % n as u64) as usize
    }
}

struct Player {
    tt: Tt,
    workers: Vec<Worker>,
}

impl Player {
    fn new() -> Self {
        Player {
            tt: Tt::new(2),
            workers: vec![Worker::new()],
        }
    }

    fn search(&mut self, b: &Board, keys: &[u64], nodes: u64, style: Style) -> (Option<Move>, i32) {
        let limits = Limits {
            nodes: Some(nodes),
            style,
            ..Limits::default()
        };
        let signals = Signals::new(false);
        let r = go(
            b,
            keys,
            &mut self.workers,
            &self.tt,
            &signals,
            limits,
            false,
        );
        (r.best, r.score)
    }
}

fn is_quiet(b: &Board, mv: Move) -> bool {
    b.checkers().is_empty()
        && mv.promotion.is_none()
        && !b.colors(!b.side_to_move()).has(mv.to)
        && !(b.piece_on(mv.from) == Some(Piece::Pawn) && mv.from.file() != mv.to.file())
}

fn random_start(dice: &mut Dice) -> Option<(Board, Vec<u64>)> {
    let mut b = Board::startpos();
    let mut keys = Vec::new();
    for _ in 0..2 + dice.below(6) {
        let mut moves: Vec<Move> = Vec::new();
        b.generate_moves(|m| {
            moves.extend(m);
            false
        });
        if moves.is_empty() {
            return None;
        }
        keys.push(repetition_key(&b));
        b.play_unchecked(moves[dice.below(moves.len())]);
    }
    has_legal_move(&b).then_some((b, keys))
}

/// Kings, some pawns and at most two pieces a side on random squares.
fn random_endgame(dice: &mut Dice) -> Option<Board> {
    let mut squares = [None; 64];
    let mut put = |dice: &mut Dice, letter: char| {
        let pawn = letter.eq_ignore_ascii_case(&'p');
        loop {
            let sq = if pawn {
                8 + dice.below(48)
            } else {
                dice.below(64)
            };
            if squares[sq].is_none() {
                squares[sq] = Some(letter);
                return;
            }
        }
    };
    put(dice, 'K');
    put(dice, 'k');
    let pieces = dice.below(3);
    let pawns = 1 + dice.below(5);
    for _ in 0..pieces {
        let kind = ['n', 'b', 'r', 'r', 'q'][dice.below(5)];
        put(dice, kind);
        // Mostly the same material, sometimes another piece.
        let other = if dice.below(4) == 0 {
            ['n', 'b', 'r'][dice.below(3)]
        } else {
            kind
        };
        put(dice, other.to_ascii_uppercase());
    }
    for _ in 0..pawns {
        put(dice, 'p');
        put(dice, 'P');
    }
    let rows: Vec<String> = (0..8)
        .rev()
        .map(|r| (0..8).map(|f| squares[r * 8 + f].unwrap_or('1')).collect())
        .collect();
    let side = ["w", "b"][dice.below(2)];
    let board: Board = format!("{} {side} - - 0 1", rows.join("/")).parse().ok()?;
    // The library accepts kings side by side, and then one of them can be captured.
    let kings = cozy_chess::get_king_moves(board.king(Color::White));
    (!kings.has(board.king(Color::Black))).then_some(board)
}

/// A random opening with one knight, bishop, rook or pawn taken off the board.
fn uneven(dice: &mut Dice) -> Option<Board> {
    let (b, _) = random_start(dice)?;
    let men = b.occupied() & !b.pieces(Piece::King) & !b.pieces(Piece::Queen);
    let gone = men.into_iter().nth(dice.below(men.len() as usize))?;
    let mut build = cozy_chess::BoardBuilder::from_board(&b);
    *build.square_mut(gone) = None;
    build.en_passant = None;
    build.castle_rights.fill(cozy_chess::CastleRights::EMPTY);
    build.build().ok()
}

/// Where a game begins, the keys of the moves before, and how uneven it may be.
fn start(dice: &mut Dice, starts: &[Board]) -> Option<(Board, Vec<u64>, i32)> {
    // ONLY_STARTS: every game begins at or near a position of the file, see lab/hard.py.
    let only = !starts.is_empty() && std::env::var_os("ONLY_STARTS").is_some();
    let (b, limit) = match if only { 0 } else { dice.below(20) } {
        0..5 if !starts.is_empty() => {
            let mut b = starts[dice.below(starts.len())].clone();
            for _ in 0..dice.below(3) {
                let mut moves: Vec<Move> = Vec::new();
                b.generate_moves(|m| {
                    moves.extend(m);
                    false
                });
                if moves.is_empty() {
                    return None;
                }
                b.play_unchecked(moves[dice.below(moves.len())]);
            }
            (b, 900)
        }
        5..8 => (random_endgame(dice)?, 900),
        8..11 => (uneven(dice)?, 900),
        _ => {
            let (b, keys) = random_start(dice)?;
            return Some((b, keys, 400));
        }
    };
    has_legal_move(&b).then_some((b, Vec::new(), limit))
}

/// One game, as packed positions.
fn play(dice: &mut Dice, starts: &[Board]) -> Vec<[u8; RECORD]> {
    let Some((mut b, mut keys, limit)) = start(dice, starts) else {
        return Vec::new();
    };
    let mut players = [Player::new(), Player::new()];
    let mut out = Vec::new();
    let (mut sure, mut level) = (0, 0);
    let result: i8 = loop {
        let us = b.side_to_move();
        if !has_legal_move(&b) {
            break match (b.checkers().is_empty(), us) {
                (true, _) => 0,
                (false, Color::White) => -1,
                (false, Color::Black) => 1,
            };
        }
        let key = repetition_key(&b);
        let repeated = keys.iter().filter(|&&k| k == key).count() >= 2;
        if repeated || b.halfmove_clock() >= 100 || insufficient_material(&b) || keys.len() > 400 {
            break 0;
        }
        let (mv, plain) = players[us as usize].search(&b, &keys, NODES, Style::default());
        if out.is_empty() && sure == 0 && plain.abs() > limit && keys.len() < 10 {
            return Vec::new(); // the random start already decided the game
        }
        let mv = mv.expect("there is a legal move");
        let white = if us == Color::White { plain } else { -plain };
        if is_quiet(&b, mv) && plain.abs() < 3_000 {
            out.push(pack(&b, white, keys.len() as u16));
        }
        sure = if plain.abs() > 1_500 { sure + 1 } else { 0 };
        level = if plain.abs() < 10 && keys.len() > 100 {
            level + 1
        } else {
            0
        };
        if plain.abs() > MATE_BOUND || sure >= 6 {
            break white.signum() as i8;
        }
        if level >= 16 {
            break 0;
        }
        keys.push(key);
        b.play_unchecked(mv);
    };
    for r in &mut out {
        r[26] = result as u8;
    }
    out
}

fn count_saved(folder: &Path) -> u64 {
    std::fs::read_dir(folder)
        .map(|d| {
            d.flatten()
                .filter(|e| e.path().extension().is_some_and(|x| x == "bin"))
                .filter_map(|e| e.metadata().ok())
                .map(|m| m.len() / RECORD as u64)
                .sum()
        })
        .unwrap_or(0)
}

/// Written under another name, flushed to the disk, then renamed.
fn save(folder: &Path, name: &str, data: &[u8]) -> std::io::Result<()> {
    let fresh = folder.join(format!("{name}.new"));
    let mut f = std::fs::File::create(&fresh)?;
    f.write_all(data)?;
    f.sync_all()?;
    drop(f);
    std::fs::rename(fresh, folder.join(format!("{name}.bin")))
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let folder = PathBuf::from(&args[0]);
    let threads: u64 = args[1].parse().expect("threads");
    let target: u64 = args[2].parse().expect("target");
    let starts: Vec<Board> = args.get(3).map_or_else(Vec::new, |file| {
        let text = std::fs::read_to_string(file).expect("cannot read the starts");
        text.lines().filter_map(|l| l.trim().parse().ok()).collect()
    });
    // From the second round on the last network plays the games.
    if let Some(file) = args.get(4) {
        queen_engine::nnue::load(file).expect("cannot read the network");
    }
    println!("{} extra starting positions", starts.len());
    std::fs::create_dir_all(&folder).expect("cannot make the folder");
    let start_count = count_saved(&folder);
    let total = AtomicU64::new(start_count);
    let began = Instant::now();
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos() as u64;
    println!("{start_count} positions already saved");
    std::thread::scope(|scope| {
        for t in 0..threads {
            let (folder, total, starts) = (&folder, &total, &starts[..]);
            std::thread::Builder::new()
                .stack_size(16 << 20)
                .spawn_scoped(scope, move || {
                    let mut dice = Dice((stamp ^ (t + 1).wrapping_mul(0x9E37_79B9_7F4A_7C15)) | 1);
                    let mut number = 0;
                    while total.load(Relaxed) < target {
                        let games = (0..GAMES_PER_FILE).flat_map(|_| play(&mut dice, starts));
                        let data: Vec<u8> = games.flatten().collect();
                        save(folder, &format!("{stamp:x}_{t}_{number}"), &data)
                            .expect("cannot save");
                        number += 1;
                        let now = total.fetch_add((data.len() / RECORD) as u64, Relaxed)
                            + (data.len() / RECORD) as u64;
                        let speed = (now - start_count) as f64 / began.elapsed().as_secs_f64();
                        println!("{now} of {target} positions, {speed:.0} a second");
                    }
                })
                .expect("cannot start thread");
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn random_play_keeps_both_kings() {
        let mut dice = Dice(77);
        for n in 0..100_000 {
            let Some((first, _, _)) = start(&mut dice, &[]) else {
                continue;
            };
            let mut b = first.clone();
            for _ in 0..6 {
                let mut moves: Vec<Move> = Vec::new();
                b.generate_moves(|m| {
                    moves.extend(m);
                    false
                });
                if moves.is_empty() {
                    break;
                }
                let mv = moves[dice.below(moves.len())];
                let before = b.clone();
                b.play_unchecked(mv);
                assert!(
                    b.pieces(Piece::King).len() == 2,
                    "{n}: start {first} | {before} {mv}"
                );
            }
        }
    }

    #[test]
    fn every_kind_of_start_is_legal() {
        let mut dice = Dice(12_345);
        let ends = (0..500).filter_map(|_| random_endgame(&mut dice)).count();
        let gaps = (0..500).filter_map(|_| uneven(&mut dice)).count();
        // Some random boards are impossible, such as the side to move giving check.
        assert!(
            ends > 200 && gaps > 350,
            "{ends} endgames, {gaps} uneven openings"
        );
    }
}
