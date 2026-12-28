//! The queen-first style: small evaluation bonuses for our own queen and a
//! preference at the root for moves that develop her. All of it scales with
//! `level` (0 to 100) and none of it runs at level 0.

use crate::book;
use crate::draw::has_legal_move;
use crate::eval::distance;
use crate::see::see;
use cozy_chess::*;

/// Largest style bonus or penalty in centipawns. Even a swing from the worst to
/// the best value plus the root margin stays below a minor piece (320).
pub const CAP: i32 = 130;
pub const MAX_MARGIN: i32 = 59;
/// The root preference only applies this early in the game.
pub const LAST_ROOT_MOVE: u16 = 12;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Style {
    pub level: i32,
    /// Whose queen this is about: the side the engine plays.
    pub side: Color,
    /// How much worse than the best move a queen-first move may be, at level 100.
    pub margin: i32,
    pub develop: i32,
    pub space: i32,
    pub near: i32,
    pub support: i32,
    pub castle: i32,
    pub trapped: i32,
    /// Keeping both queens on while the game is roughly level.
    pub keep: i32,
    /// Queen and a minor piece hitting the same squares near the enemy king.
    pub team: i32,
    /// Pawn storm after castling on opposite sides.
    pub storm: i32,
    /// Safe queen square that attacks two things at once.
    pub fork: i32,
    /// Use book suggestions as root candidates.
    pub book: bool,
}

impl Default for Style {
    fn default() -> Self {
        Style {
            level: 0,
            side: Color::White,
            margin: 50,
            develop: 35,
            space: 2,
            near: 4,
            support: 8,
            castle: 30,
            trapped: 25,
            keep: 0,
            team: 0,
            storm: 0,
            fork: 0,
            book: false,
        }
    }
}

/// What the evaluation already knows and the style terms need.
pub struct Facts {
    /// Squares the enemy attacks with anything cheaper than a queen.
    pub enemy_light: BitBoard,
    /// Our knights, bishops and rooks that attack squares around the enemy king.
    pub helpers: i32,
    /// Material left, 24 at the start and 0 with only pawns.
    pub phase: i32,
    /// Everything the enemy attacks.
    pub enemy_all: BitBoard,
    /// Squares our knights and bishops attack.
    pub minors: BitBoard,
    /// Score before style, from our side.
    pub score: i32,
}

pub fn queen_attacks(sq: Square, occ: BitBoard) -> BitBoard {
    get_bishop_moves(sq, occ) | get_rook_moves(sq, occ)
}

fn back_rank(c: Color) -> BitBoard {
    Rank::First.relative_to(c).bitboard()
}

fn has_castled(b: &Board, us: Color) -> bool {
    let k = b.king(us);
    let rights = b.castle_rights(us);
    rights.short.is_none()
        && rights.long.is_none()
        && back_rank(us).has(k)
        && !matches!(k.file(), File::D | File::E | File::F)
}

/// Bonus in centipawns for `style.side`, never beyond `CAP` either way.
pub fn bonus(b: &Board, st: &Style, f: &Facts) -> i32 {
    let us = st.side;
    let queens = b.colored_pieces(us, Piece::Queen);
    // With several queens the most advanced one leads.
    let Some(q) = queens
        .into_iter()
        .max_by_key(|s| s.relative_to(us).rank() as usize)
    else {
        return 0;
    };
    let reach = queen_attacks(q, b.occupied()) & !b.colors(us);
    let safe = (reach & !f.enemy_light).len() as i32;
    let out = !back_rank(us).has(q);
    let mut total = st.space * safe.min(20);
    if out {
        total += st.develop * f.phase / 24;
        total += st.near * (7 - distance(q, b.king(!us)));
        total += st.support * f.helpers.min(4);
        if has_castled(b, us) {
            total += st.castle * f.phase / 24;
        } else if b.castle_rights(us).short.is_some() || b.castle_rights(us).long.is_some() {
            total += st.castle * f.phase / 72;
        }
        if safe < 4 {
            total -= st.trapped * (4 - safe);
        }
    }
    let them = !us;
    if st.keep > 0 && !b.colored_pieces(them, Piece::Queen).is_empty() {
        // Fades out when clearly ahead (trade gladly) or behind (trade to survive).
        total += st.keep * (200 - f.score.abs()).max(0) / 200;
    }
    if st.team > 0 && out {
        let king = b.king(them);
        let ring = get_king_moves(king) | king.bitboard();
        total += st.team * (reach & f.minors & ring).len().min(4) as i32;
    }
    if st.storm > 0 && out {
        total += st.storm * storm_strength(b, us) * f.phase / 24;
    }
    if st.fork > 0 && !f.enemy_all.has(q) {
        let loose = b.colors(them) & !b.pieces(Piece::Pawn) & !f.enemy_all;
        let targets =
            queen_attacks(q, b.occupied()) & (loose | b.colored_pieces(them, Piece::King));
        if targets.len() >= 2 {
            total += st.fork;
        }
    }
    total.clamp(-CAP, CAP) * st.level / 100
}

/// 0 unless the kings stand on opposite wings and ours is sheltered; then 1 plus
/// one for each of our pawns (up to 3) advancing on the enemy king.
fn storm_strength(b: &Board, us: Color) -> i32 {
    let (mine, theirs) = (b.king(us), b.king(!us));
    let apart = (mine.file() as i32 - theirs.file() as i32).abs() >= 3;
    let pawns = b.colored_pieces(us, Piece::Pawn);
    let wing = |k: Square| k.file().bitboard() | k.file().adjacent();
    if !apart || !has_castled(b, us) || (pawns & wing(mine)).len() < 2 {
        return 0;
    }
    let advanced = (pawns & wing(theirs))
        .into_iter()
        .filter(|s| s.relative_to(us).rank() as usize >= 3)
        .count() as i32;
    1 + advanced.min(3)
}

/// Everything `by` attacks with pawns, knights, bishops, rooks and king.
fn light_attacks(b: &Board, by: Color) -> BitBoard {
    let occ = b.occupied();
    let mut all = get_king_moves(b.king(by));
    for s in b.colored_pieces(by, Piece::Pawn) {
        all |= get_pawn_attacks(s, by);
    }
    for s in b.colored_pieces(by, Piece::Knight) {
        all |= get_knight_moves(s);
    }
    for s in b.colored_pieces(by, Piece::Bishop) {
        all |= get_bishop_moves(s, occ);
    }
    for s in b.colored_pieces(by, Piece::Rook) {
        all |= get_rook_moves(s, occ);
    }
    all
}

/// Squares from the third rank up that the queen can reach in one move.
fn active_reach(b: &Board, us: Color, q: Square) -> u32 {
    let low = back_rank(us) | Rank::Second.relative_to(us).bitboard();
    (queen_attacks(q, b.occupied()) & !b.colors(us) & !low).len()
}

/// Queen-first moves worth preferring at the root, best kind first. Empty when
/// the style has nothing to add. The search still has to approve each move.
pub fn root_groups(b: &Board, st: &Style) -> Vec<Vec<Move>> {
    let us = b.side_to_move();
    let queens = b.colored_pieces(us, Piece::Queen);
    if st.level == 0 || b.fullmove_number() > LAST_ROOT_MOVE || queens.len() != 1 {
        return Vec::new();
    }
    let suggested: Vec<Move> = if st.book {
        book::probe(b).iter().map(|m| m.mv).collect()
    } else {
        Vec::new()
    };
    let Some(q) = queens.next_square() else {
        return Vec::new();
    };
    let home = back_rank(us).has(q);
    let reach = active_reach(b, us, q);
    let second = Rank::Second.relative_to(us).bitboard();
    let (mut active, mut opening, mut modest, mut castling) = (vec![], vec![], vec![], vec![]);
    b.generate_moves(|pm| {
        for mv in pm {
            if pm.piece == Piece::King && b.colors(us).has(mv.to) {
                castling.push(mv);
                continue;
            }
            if !home || !matches!(pm.piece, Piece::Queen | Piece::Pawn) || see(b, mv) < 0 {
                continue;
            }
            let mut after = b.clone();
            after.play_unchecked(mv);
            if pm.piece == Piece::Queen {
                if back_rank(us).has(mv.to) || !has_legal_move(&after) {
                    continue;
                }
                let exits = queen_attacks(mv.to, after.occupied())
                    & !after.colors(us)
                    & !light_attacks(&after, !us);
                if second.has(mv.to) {
                    if exits.len() >= 3 {
                        modest.push(mv);
                    }
                } else if exits.len() >= 5 {
                    active.push(mv);
                }
            } else if reach < 3 && active_reach(&after, us, q) > reach {
                opening.push(mv);
            }
        }
        false
    });
    let groups = if home {
        vec![suggested, active, opening, modest]
    } else {
        vec![suggested, castling]
    };
    groups.into_iter().filter(|g| !g.is_empty()).collect()
}
