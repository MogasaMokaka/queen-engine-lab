//! Hand-written evaluation. Every term has a middlegame and an endgame value and
//! the two are blended by how much material is left.

use crate::kpk;
use crate::nnue::{Accumulator, Network};
use crate::params as p;
use crate::style::{self, Facts, Style};
use cozy_chess::*;
use std::ops::{Add, AddAssign, Mul, Neg, Sub, SubAssign};

#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub struct S(pub i32, pub i32);

impl Add for S {
    type Output = S;
    fn add(self, o: S) -> S {
        S(self.0 + o.0, self.1 + o.1)
    }
}
impl Sub for S {
    type Output = S;
    fn sub(self, o: S) -> S {
        S(self.0 - o.0, self.1 - o.1)
    }
}
impl Neg for S {
    type Output = S;
    fn neg(self) -> S {
        S(-self.0, -self.1)
    }
}
impl Mul<i32> for S {
    type Output = S;
    fn mul(self, k: i32) -> S {
        S(self.0 * k, self.1 * k)
    }
}
impl AddAssign for S {
    fn add_assign(&mut self, o: S) {
        *self = *self + o;
    }
}
impl SubAssign for S {
    fn sub_assign(&mut self, o: S) {
        *self = *self - o;
    }
}

pub const MATERIAL: [S; 6] = [
    S(90, 115),
    S(330, 325),
    S(342, 345),
    S(490, 550),
    S(980, 1010),
    S(0, 0),
];
const PHASE: [i32; 6] = [0, 1, 1, 2, 4, 0];
const PHASE_MAX: i32 = 24;

const PASSED: [S; 8] = [
    S(0, 0),
    S(2, 12),
    S(4, 18),
    S(12, 38),
    S(32, 70),
    S(62, 120),
    S(100, 185),
    S(0, 0),
];
const BISHOP_PAIR: S = S(28, 48);
const ISOLATED: S = S(-12, -14);
const DOUBLED: S = S(-7, -18);
const DEFENDED_PAWN: S = S(8, 6);
const ROOK_OPEN: S = S(24, 10);
const ROOK_HALF_OPEN: S = S(11, 6);
const PAWN_THREAT: S = S(48, 40);
const HANGING: S = S(22, 24);
const TEMPO: i32 = 12;

/// Distance from the edge, 0 to 3.
const fn inner(x: i32) -> i32 {
    if x < 4 { x } else { 7 - x }
}

/// Piece-square values from White's side, rank and file counted from 0.
const fn square_value(piece: usize, file: i32, rank: i32) -> S {
    let cf = inner(file);
    let c = cf + inner(rank);
    match piece {
        0 => {
            let up = [0, 0, 3, 10, 20, 36, 62, 0][rank as usize];
            let centre = match (cf, rank) {
                (3, 1) => -14,
                (3, 2) => 8,
                (3, 3) => 22,
                (3, 4) => 16,
                (2, 2) => 4,
                (2, 3) => 10,
                (0, _) => -5,
                _ => 0,
            };
            S(up + centre, [0, 0, 4, 12, 28, 52, 84, 0][rank as usize])
        }
        1 => {
            let outpost = if rank >= 3 && rank <= 5 { 8 } else { 0 };
            let home = if rank == 0 { -12 } else { 0 };
            S(8 * c - 28 + outpost + home, 6 * c - 20)
        }
        2 => {
            let home = if rank == 0 { -12 } else { 0 };
            let fianchetto = if rank == 1 && cf == 1 { 8 } else { 0 };
            S(4 * c - 10 + home + fianchetto, 3 * c - 9)
        }
        3 => {
            let seventh = if rank == 6 { 16 } else { 0 };
            S(3 * cf - 5 + seventh, seventh)
        }
        4 => S(c - 3, 5 * c - 15),
        _ => {
            let mg = if rank == 0 {
                [18, 30, 12, -18, -8, -14, 34, 22][file as usize]
            } else {
                -22 * rank - 6 * cf
            };
            S(if mg < -110 { -110 } else { mg }, 10 * c - 30)
        }
    }
}

const fn build_pst() -> [[S; 64]; 6] {
    let mut t = [[S(0, 0); 64]; 6];
    let mut p = 0;
    while p < 6 {
        let mut s = 0;
        while s < 64 {
            let v = square_value(p, (s % 8) as i32, (s / 8) as i32);
            t[p][s] = S(v.0 + MATERIAL[p].0, v.1 + MATERIAL[p].1);
            s += 1;
        }
        p += 1;
    }
    t
}
static PST: [[S; 64]; 6] = build_pst();

/// Squares in front of a white pawn on its own and neighbouring files.
const fn build_front() -> [u64; 64] {
    const FILE_A: u64 = 0x0101_0101_0101_0101;
    let mut t = [0u64; 64];
    let mut s = 0;
    while s < 64 {
        let f = s % 8;
        let r = s / 8;
        let mut files = FILE_A << f;
        if f > 0 {
            files |= FILE_A << (f - 1);
        }
        if f < 7 {
            files |= FILE_A << (f + 1);
        }
        t[s] = if r >= 7 {
            0
        } else {
            files & (!0u64 << ((r + 1) * 8))
        };
        s += 1;
    }
    t
}
static FRONT: [u64; 64] = build_front();

fn front_span(sq: Square, c: Color) -> BitBoard {
    match c {
        Color::White => BitBoard(FRONT[sq as usize]),
        Color::Black => BitBoard(FRONT[sq.flip_rank() as usize]).flip_ranks(),
    }
}

pub fn pawn_attacks(pawns: BitBoard, c: Color) -> BitBoard {
    const NOT_A: u64 = !0x0101_0101_0101_0101;
    const NOT_H: u64 = !0x8080_8080_8080_8080;
    let p = pawns.0;
    BitBoard(match c {
        Color::White => ((p & NOT_A) << 7) | ((p & NOT_H) << 9),
        Color::Black => ((p & NOT_A) >> 9) | ((p & NOT_H) >> 7),
    })
}

pub fn distance(a: Square, b: Square) -> i32 {
    let df = (a.file() as i32 - b.file() as i32).abs();
    let dr = (a.rank() as i32 - b.rank() as i32).abs();
    df.max(dr)
}

fn piece_attacks(p: Piece, sq: Square, occ: BitBoard) -> BitBoard {
    match p {
        Piece::Knight => get_knight_moves(sq),
        Piece::Bishop => get_bishop_moves(sq, occ),
        Piece::Rook => get_rook_moves(sq, occ),
        Piece::Queen => get_bishop_moves(sq, occ) | get_rook_moves(sq, occ),
        _ => get_king_moves(sq),
    }
}

/// Everything one side attacks, collected while scoring.
#[derive(Clone, Copy, Default)]
struct Attacks {
    all: BitBoard,
    /// Attacks by anything cheaper than a queen.
    light: BitBoard,
    /// Attacks by knights and bishops.
    minors: BitBoard,
    /// Knights, bishops and rooks that hit squares around the enemy king.
    helpers: i32,
    /// Everything except the king's own squares.
    guards: BitBoard,
}

/// Is this side's king under attack: an enemy queen, and two pieces that hit squares beside him?
pub fn king_pressed(b: &Board, side: Color) -> bool {
    let king = b.king(side);
    let ring = get_king_moves(king) | king.bitboard();
    let occ = b.occupied();
    if b.colored_pieces(!side, Piece::Queen).is_empty() {
        return false;
    }
    let mut count = 0;
    for p in [Piece::Queen, Piece::Rook, Piece::Bishop, Piece::Knight] {
        for sq in b.colored_pieces(!side, p) {
            count += i32::from(!(piece_attacks(p, sq, occ) & ring).is_empty());
        }
    }
    count >= 2
}

/// Danger for the enemy king that counting attackers misses: squares beside him that only
/// he defends, and checks we can give without losing the piece.
fn king_threats(b: &Board, us: Color, mine: &Attacks, theirs: &Attacks) -> i32 {
    let them = !us;
    let king = b.king(them);
    let occ = b.occupied();
    let weak = get_king_moves(king) & mine.guards & !theirs.guards;
    let free = !b.colors(us) & !theirs.all;
    // The queen may also check beside the king when a second piece supports the square.
    let lines = [get_bishop_moves(king, occ), get_rook_moves(king, occ)];
    let mut danger = p::WEAK_SQUARE.get() * weak.len() as i32;
    let mut reach = |p: Piece, from: BitBoard, each: i32| {
        for sq in b.colored_pieces(us, p) {
            if !(piece_attacks(p, sq, occ) & from & free).is_empty() {
                danger += each;
            }
        }
    };
    reach(Piece::Knight, get_knight_moves(king), p::CHECK_KNIGHT.get());
    reach(Piece::Bishop, lines[0], p::CHECK_BISHOP.get());
    reach(Piece::Rook, lines[1], p::CHECK_ROOK.get());
    reach(Piece::Queen, lines[0] | lines[1], p::CHECK_QUEEN.get());
    if b.colored_pieces(us, Piece::Queen).is_empty() {
        danger /= 3;
    }
    // One sign of danger means little, several together a lot.
    (danger * danger / 90).min(p::KING_THREATS_MOST.get())
}

fn side_score(b: &Board, us: Color, pawns: [BitBoard; 2], out: &mut Attacks) -> S {
    let them = !us;
    let occ = b.occupied();
    let own = b.colors(us);
    let my_pawns = b.colored_pieces(us, Piece::Pawn);
    let their_pawns = b.colored_pieces(them, Piece::Pawn);
    let my_pawn_att = pawns[us as usize];
    let their_pawn_att = pawns[them as usize];
    let king = b.king(us);
    let their_king = b.king(them);
    let ring = get_king_moves(their_king) | their_king.bitboard();
    let mut score = S(0, 0);
    out.all = my_pawn_att | get_king_moves(king);
    out.guards = my_pawn_att;
    out.light = out.all;

    for sq in my_pawns {
        score += PST[0][sq.relative_to(us) as usize];
        let file = sq.file();
        let span = front_span(sq, us);
        if (my_pawns & file.adjacent()).is_empty() {
            score += ISOLATED;
        }
        if !(my_pawns & span & file.bitboard()).is_empty() {
            score += DOUBLED;
        } else if (their_pawns & span).is_empty() {
            let rank = sq.relative_to(us).rank() as usize;
            let mut bonus = PASSED[rank];
            let step = if us == Color::White { 8 } else { -8 };
            let stop = Square::index((sq as i32 + step) as usize);
            if occ.has(stop) {
                bonus = S(bonus.0 / 2, bonus.1 / 2);
            }
            if rank >= 3 {
                let race = distance(their_king, stop) * 5 - distance(king, stop) * 3;
                bonus.1 += race * (rank as i32 - 2);
            }
            score += bonus;
        }
        if my_pawn_att.has(sq) {
            score += DEFENDED_PAWN;
        }
    }

    let mut attackers = 0;
    let mut pressure = 0;
    for p in [Piece::Knight, Piece::Bishop, Piece::Rook, Piece::Queen] {
        for sq in b.colored_pieces(us, p) {
            score += PST[p as usize][sq.relative_to(us) as usize];
            let att = piece_attacks(p, sq, occ);
            out.all |= att;
            out.guards |= att;
            if p != Piece::Queen {
                out.light |= att;
                if p != Piece::Rook {
                    out.minors |= att;
                }
            }
            let free = (att & !own & !their_pawn_att).len() as i32;
            score += match p {
                Piece::Knight => S(4, 4) * (free - 4),
                Piece::Bishop => S(4, 5) * (free - 6),
                Piece::Rook => S(2, 5) * (free - 7),
                _ => S(1, 3) * (free - 13),
            };
            let hits = (att & ring).len() as i32;
            if hits > 0 {
                attackers += 1;
                out.helpers += i32::from(p != Piece::Queen);
                pressure += hits
                    * match p {
                        Piece::Knight => p::KING_BY_KNIGHT.get(),
                        Piece::Bishop => p::KING_BY_BISHOP.get(),
                        Piece::Rook => p::KING_BY_ROOK.get(),
                        _ => p::KING_BY_QUEEN.get(),
                    };
            }
            if p == Piece::Rook {
                let file = sq.file().bitboard();
                if (my_pawns & file).is_empty() {
                    score += if (their_pawns & file).is_empty() {
                        ROOK_OPEN
                    } else {
                        ROOK_HALF_OPEN
                    };
                }
            }
        }
    }
    if b.colored_pieces(us, Piece::Bishop).len() >= 2 {
        score += BISHOP_PAIR;
    }

    score += PST[5][king.relative_to(us) as usize];
    let centre = p::KING_CENTRE.get();
    if centre > 0
        && !b.colored_pieces(them, Piece::Queen).is_empty()
        && (File::D as usize..=File::F as usize).contains(&(king.file() as usize))
    {
        let rights = b.castle_rights(us);
        let can = rights.short.is_some() || rights.long.is_some();
        score += S(if can { -centre / 3 } else { -centre }, 0);
    }
    // Holes in front of their king make our pressure on it worth more.
    let mut holes = 0;
    let kf = their_king.file();
    for f in (kf.adjacent() | kf.bitboard()) & Rank::First.bitboard() {
        let file = f.file().bitboard();
        let shield = their_pawns & file & front_span(their_king, them);
        if shield.is_empty() {
            holes += if (my_pawns & file).is_empty() { 3 } else { 2 };
        }
    }
    score += S(holes * p::KING_HOLE_ALONE.get(), 0);
    if attackers >= 2 {
        let defenders =
            (ring & b.colors(them) & !b.pieces(Piece::Pawn) & !b.pieces(Piece::King)).len() as i32;
        let danger = (pressure + holes * p::KING_HOLE.get() + attackers * p::KING_ATTACKER.get()
            - defenders * p::KING_DEFENDER.get())
        .max(0)
            / 10;
        score += S(
            (danger * danger * p::KING_DANGER.get() / 600).min(p::KING_DANGER_MOST.get()),
            danger.min(40),
        );
    }

    let targets = b.colors(them) & !their_pawns & !their_king.bitboard();
    score += PAWN_THREAT * (targets & my_pawn_att).len() as i32;
    score
}

/// Shrinks scores that look winning but cannot really be won.
fn scale(b: &Board, score: i32) -> i32 {
    let strong = if score > 0 {
        Color::White
    } else {
        Color::Black
    };
    let side = |c: Color| {
        let count = |p| b.colored_pieces(c, p).len() as i32;
        3 * (count(Piece::Knight) + count(Piece::Bishop))
            + 5 * count(Piece::Rook)
            + 9 * count(Piece::Queen)
    };
    if b.colored_pieces(strong, Piece::Pawn).is_empty() {
        let (mine, theirs) = (side(strong), side(!strong));
        let only_knights = b.colored_pieces(strong, Piece::Knight).len() as i32 * 3 == mine;
        if mine - theirs <= 3 || (mine == 6 && only_knights) {
            return score / 8;
        }
        return score;
    }
    let bishops = b.pieces(Piece::Bishop);
    let only_bishops =
        (b.occupied() & !(bishops | b.pieces(Piece::Pawn) | b.pieces(Piece::King))).is_empty();
    if only_bishops
        && b.colored_pieces(Color::White, Piece::Bishop).len() == 1
        && b.colored_pieces(Color::Black, Piece::Bishop).len() == 1
        && (bishops & BitBoard::DARK_SQUARES).len() == 1
    {
        return score / 2;
    }
    score
}

/// Static score in centipawns from the side to move's point of view.
pub fn evaluate(b: &Board, st: &Style) -> i32 {
    let pawns = [
        pawn_attacks(b.colored_pieces(Color::White, Piece::Pawn), Color::White),
        pawn_attacks(b.colored_pieces(Color::Black, Piece::Pawn), Color::Black),
    ];
    let mut att = [Attacks::default(); 2];
    let mut s = side_score(b, Color::White, pawns, &mut att[0]);
    s -= side_score(b, Color::Black, pawns, &mut att[1]);

    // Undefended pieces under attack.
    for (us, sign) in [(Color::White, 1), (Color::Black, -1)] {
        let them = !us;
        let loose = b.colors(them) & att[us as usize].all & !att[them as usize].all;
        s += HANGING * (sign * (loose & !b.pieces(Piece::King)).len() as i32);
        if p::KING_THREATS.get() > 0 {
            let danger = king_threats(b, us, &att[us as usize], &att[them as usize]);
            s += S(sign * danger * p::KING_THREATS.get() / 100, 0);
        }
    }

    let phase = phase(b);
    let score = (s.0 * phase + s.1 * (PHASE_MAX - phase)) / PHASE_MAX;

    finish(b, st, score, phase, &att)
}

/// Only the attacks, for the style terms when the network gives the score.
fn collect_attacks(b: &Board, us: Color, pawns: BitBoard) -> Attacks {
    let occ = b.occupied();
    let their_king = b.king(!us);
    let ring = get_king_moves(their_king) | their_king.bitboard();
    let light = pawns | get_king_moves(b.king(us));
    let mut out = Attacks {
        all: light,
        light,
        ..Attacks::default()
    };
    for p in [Piece::Knight, Piece::Bishop, Piece::Rook, Piece::Queen] {
        for sq in b.colored_pieces(us, p) {
            let att = piece_attacks(p, sq, occ);
            out.all |= att;
            if p != Piece::Queen {
                out.light |= att;
                out.helpers += i32::from(!(att & ring).is_empty());
                if p != Piece::Rook {
                    out.minors |= att;
                }
            }
        }
    }
    out
}

fn phase(b: &Board) -> i32 {
    [Piece::Knight, Piece::Bishop, Piece::Rook, Piece::Queen]
        .iter()
        .map(|&p| PHASE[p as usize] * b.pieces(p).len() as i32)
        .sum::<i32>()
        .min(PHASE_MAX)
}

/// Like `evaluate`, with the network's score in place of the hand-written terms.
/// The queen-first style and its safety terms stay on top.
pub fn evaluate_net(
    b: &Board,
    st: &Style,
    net: &Network,
    acc: &mut Accumulator,
    ply: usize,
) -> i32 {
    let stm = acc.score(net, b, ply);
    let white = if b.side_to_move() == Color::White {
        stm
    } else {
        -stm
    };
    let white = if p::NET_MATERIAL.on() {
        white * (75 + 25 * phase(b) / PHASE_MAX) / 100
    } else {
        white
    };
    let mut att = [Attacks::default(); 2];
    if st.level > 0 {
        for us in Color::ALL {
            let pawns = pawn_attacks(b.colored_pieces(us, Piece::Pawn), us);
            att[us as usize] = collect_attacks(b, us, pawns);
        }
    }
    finish(b, st, white, phase(b), &att)
}

/// A passed pawn that the enemy king cannot catch, when he has no pieces left to stop it.
fn runner(b: &Board, us: Color) -> i32 {
    let them = !us;
    let pawns = b.pieces(Piece::Pawn);
    if b.colors(them) != (b.colors(them) & (pawns | b.pieces(Piece::King))) {
        return 0;
    }
    let theirs = b.colored_pieces(them, Piece::Pawn);
    let wait = i32::from(b.side_to_move() != us);
    let mut fastest = i32::MAX;
    for sq in b.colored_pieces(us, Piece::Pawn) {
        let span = front_span(sq, us);
        let way = span & sq.file().bitboard();
        if !(theirs & span).is_empty() || !(way & b.occupied()).is_empty() {
            continue;
        }
        let goal = Square::new(sq.file(), Rank::Eighth.relative_to(us));
        let rank = sq.relative_to(us).rank() as i32;
        let steps = if rank == 1 { 5 } else { 7 - rank };
        if distance(b.king(them), goal) - i32::from(wait == 1) > steps {
            fastest = fastest.min(steps);
        }
    }
    if fastest == i32::MAX {
        0
    } else {
        500 - 20 * fastest
    }
}

/// Endgames: how close our king is to the pawns, passed ones counting most.
fn king_near_pawns(b: &Board, us: Color) -> i32 {
    let king = b.king(us);
    let (mut total, mut weights) = (0, 0);
    for colour in Color::ALL {
        let others = b.colored_pieces(!colour, Piece::Pawn);
        for sq in b.colored_pieces(colour, Piece::Pawn) {
            let weight = if (others & front_span(sq, colour)).is_empty() {
                3
            } else {
                1
            };
            total += weight * distance(king, sq);
            weights += weight;
        }
    }
    if weights == 0 {
        0
    } else {
        -8 * total / weights
    }
}

/// Endgame corrections, the style, and the fifty-move fade. `score` is White's.
fn finish(b: &Board, st: &Style, mut score: i32, phase: i32, att: &[Attacks; 2]) -> i32 {
    // Drive a bare king to the edge so basic mates get finished.
    for (us, sign) in [(Color::White, 1), (Color::Black, -1)] {
        let them = !us;
        if b.colors(them).len() == 1 && b.pieces(Piece::Pawn).is_empty() {
            let k = b.king(them);
            let edge = 6 - inner(k.file() as i32) - inner(k.rank() as i32);
            score += sign * (edge * 14 + (7 - distance(b.king(us), k)) * 10);
        }
    }

    if p::KPK.on()
        && let Some((strong, wins)) = kpk::probe(b)
    {
        // Known exactly: a sure win still prefers the pawn further up the board.
        let pawn = b.pieces(Piece::Pawn).into_iter().next().unwrap();
        score = if wins {
            700 + 20 * pawn.relative_to(strong).rank() as i32
        } else {
            0
        };
        return if strong == b.side_to_move() {
            score
        } else {
            -score
        };
    }
    if p::RUNNER.on() {
        score += runner(b, Color::White) - runner(b, Color::Black);
    }
    if p::KING_PAWNS.on() {
        let near = king_near_pawns(b, Color::White) - king_near_pawns(b, Color::Black);
        score += near * (PHASE_MAX - phase) / PHASE_MAX;
    }
    score = scale(b, score);
    // Against a bare king the only goal is mate.
    if st.level > 0 && b.colors(!st.side).len() > 1 {
        let us = st.side;
        let facts = Facts {
            enemy_light: att[!us as usize].light,
            helpers: att[us as usize].helpers,
            phase,
            enemy_all: att[!us as usize].all,
            minors: att[us as usize].minors,
            score: if us == Color::White { score } else { -score },
        };
        let extra = style::bonus(b, st, &facts);
        score += if us == Color::White { extra } else { -extra };
    }
    let stm = if b.side_to_move() == Color::White {
        score
    } else {
        -score
    };
    let quiet = i32::from(b.halfmove_clock().min(100));
    (stm + TEMPO) * (220 - quiet) / 220
}

#[cfg(test)]
mod tests {
    use super::*;

    fn eval(fen: &str) -> i32 {
        evaluate(&fen.parse().unwrap(), &Style::default())
    }

    #[test]
    fn start_is_balanced_and_colour_symmetric() {
        assert_eq!(evaluate(&Board::startpos(), &Style::default()), TEMPO);
        let pairs = [
            (
                "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 0 1",
                "rnbqk2r/pppp1ppp/5n2/2b1p3/4P3/2N5/PPPP1PPP/R1BQKBNR w KQkq - 0 1",
            ),
            (
                "8/5k2/3p4/1P6/8/4K3/8/2R5 w - - 0 1",
                "2r5/8/4k3/8/1p6/3P4/5K2/8 b - - 0 1",
            ),
        ];
        for (a, b) in pairs {
            assert_eq!(eval(a), eval(b), "{a}");
        }
    }

    #[test]
    fn terms_point_the_right_way() {
        // Extra queen, advanced passed pawn, bare-king cornering.
        assert!(eval("4k3/8/8/8/8/8/8/3QK3 w - - 0 1") > 700);
        assert!(eval("4k3/1P6/8/8/8/8/8/4K3 w - - 0 1") > eval("4k3/8/8/8/1P6/8/8/4K3 w - - 0 1"));
        assert!(eval("k7/8/1K6/8/8/8/8/7R w - - 0 1") > eval("8/8/3k4/8/8/1K6/8/7R w - - 0 1"));
        // A lone extra knight cannot win.
        assert!(eval("4k3/8/8/8/8/8/8/3NK3 w - - 0 1") < 80);
    }
}
