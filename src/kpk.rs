//! Exact results for king and pawn against king, worked out backwards by ourselves.

use cozy_chess::{Board, Color, File, Piece, Square, get_king_moves, get_pawn_attacks};
use std::sync::OnceLock;

/// One bit for each (side to move, strong king, weak king, pawn): the pawn's side wins.
/// The pawn moves up the board and stands on files a to d; other cases are mirrored.
struct Table(Vec<u64>);

const SIZE: usize = 2 * 64 * 64 * 24;

fn index(strong_moves: bool, king: Square, weak: Square, pawn: Square) -> usize {
    let p = pawn.file() as usize + (pawn.rank() as usize - 1) * 4;
    ((usize::from(strong_moves) * 64 + king as usize) * 64 + weak as usize) * 24 + p
}

fn build() -> Table {
    #[derive(Clone, Copy, PartialEq)]
    enum Known {
        No,
        Win,
        Draw,
    }
    let mut state = vec![Known::No; SIZE];
    let pawns: Vec<Square> = Square::ALL
        .into_iter()
        .filter(|s| (s.file() as usize) < 4 && (1..7).contains(&(s.rank() as usize)))
        .collect();
    let up = |s: Square| Square::index(s as usize + 8);
    // Repeat until nothing changes: wins and draws spread from positions already known.
    loop {
        let mut changed = false;
        for &p in &pawns {
            let guarded = get_pawn_attacks(p, Color::White);
            for k in Square::ALL {
                for w in Square::ALL {
                    let near = get_king_moves(k);
                    let legal = k != p && w != p && k != w && !near.has(w);
                    for strong in [true, false] {
                        let i = index(strong, k, w, p);
                        if state[i] != Known::No {
                            continue;
                        }
                        let new = if !legal || (strong && guarded.has(w)) {
                            // Cannot happen; never looked at as a real result.
                            Known::Draw
                        } else if strong {
                            let mut all_draw = true;
                            let mut win = false;
                            for to in near {
                                if to == p || get_king_moves(w).has(to) {
                                    continue;
                                }
                                match state[index(false, to, w, p)] {
                                    Known::Win => win = true,
                                    Known::No => all_draw = false,
                                    Known::Draw => {}
                                }
                            }
                            let one = up(p);
                            if one != k && one != w {
                                if one.rank() as usize == 7 {
                                    // A new queen wins unless she can be taken at once.
                                    win |= !get_king_moves(w).has(one) || near.has(one);
                                } else {
                                    match state[index(false, k, w, one)] {
                                        Known::Win => win = true,
                                        Known::No => all_draw = false,
                                        Known::Draw => {}
                                    }
                                    let two = up(one);
                                    if p.rank() as usize == 1 && two != k && two != w {
                                        match state[index(false, k, w, two)] {
                                            Known::Win => win = true,
                                            Known::No => all_draw = false,
                                            Known::Draw => {}
                                        }
                                    }
                                }
                            }
                            match (win, all_draw) {
                                (true, _) => Known::Win,
                                (_, true) => Known::Draw,
                                _ => Known::No,
                            }
                        } else {
                            let (mut moves, mut draw, mut all_win) = (0, false, true);
                            for to in get_king_moves(w) {
                                if near.has(to) || guarded.has(to) {
                                    continue;
                                }
                                moves += 1;
                                if to == p {
                                    draw = true; // not guarded by the king: near was checked
                                    continue;
                                }
                                match state[index(true, k, to, p)] {
                                    Known::Draw => draw = true,
                                    Known::No => all_win = false,
                                    Known::Win => {}
                                }
                            }
                            if moves == 0 {
                                // Mate if the pawn gives check, otherwise stalemate.
                                if guarded.has(w) {
                                    Known::Win
                                } else {
                                    Known::Draw
                                }
                            } else if draw {
                                Known::Draw
                            } else if all_win {
                                Known::Win
                            } else {
                                Known::No
                            }
                        };
                        if new != Known::No {
                            state[i] = new;
                            changed = true;
                        }
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }
    // What is still open can be shuffled for ever: a draw.
    let mut bits = vec![0u64; SIZE.div_ceil(64)];
    for (i, s) in state.iter().enumerate() {
        if *s == Known::Win {
            bits[i / 64] |= 1 << (i % 64);
        }
    }
    Table(bits)
}

/// For positions with one pawn and two kings: does the pawn's side win? None otherwise.
pub fn probe(b: &Board) -> Option<(Color, bool)> {
    if b.occupied().len() != 3 {
        return None;
    }
    let pawn = b.pieces(Piece::Pawn).next_square()?;
    static TABLE: OnceLock<Table> = OnceLock::new();
    let table = TABLE.get_or_init(build);
    let strong = b.color_on(pawn)?;
    let flip = pawn.file() as usize > File::D as usize;
    let view = |s: Square| {
        let s = s.relative_to(strong);
        if flip { s.flip_file() } else { s }
    };
    let i = index(
        b.side_to_move() == strong,
        view(b.king(strong)),
        view(b.king(!strong)),
        view(pawn),
    );
    Some((strong, table.0[i / 64] >> (i % 64) & 1 == 1))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wins(fen: &str) -> bool {
        probe(&fen.parse().unwrap()).unwrap().1
    }

    #[test]
    fn textbook_positions() {
        assert!(wins("4k3/8/4K3/4P3/8/8/8/8 w - - 0 1")); // king on the sixth
        assert!(wins("4k3/8/4K3/4P3/8/8/8/8 b - - 0 1"));
        assert!(!wins("8/8/4k3/8/4K3/4P3/8/8 w - - 0 1")); // the defender has the opposition
        assert!(wins("8/8/4k3/8/4K3/4P3/8/8 b - - 0 1"));
        assert!(!wins("k7/8/K7/P7/8/8/8/8 w - - 0 1")); // rook pawn
        assert!(!wins("7k/8/7K/7P/8/8/8/8 w - - 0 1"));
        assert!(wins("8/8/8/P7/8/8/8/K6k w - - 0 1")); // runs home
        assert!(wins("8/8/8/8/4k3/8/4p3/4K3 b - - 0 1")); // Kd3 and in
        assert!(!wins("8/8/8/8/8/4k3/4p3/4K3 w - - 0 1")); // stalemate
        assert!(wins("8/8/8/8/3k4/3p4/8/3K4 b - - 0 1") == wins("3k4/8/3P4/3K4/8/8/8/8 w - - 0 1"));
    }

    #[test]
    fn number_of_wins_is_right() {
        // The well-known count for this endgame, over legal positions with files a to d.
        let t = build();
        let total: u32 = t.0.iter().map(|x| x.count_ones()).sum();
        assert_eq!(total, 111_282);
    }
}
