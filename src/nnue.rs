//! Our own small neural network: 768 inputs seen from both sides, one hidden layer, and
//! one output for each stage of the game. Trained by `trainer` on our own games, and by
//! `kaggle/trainer.rs` on public Leela games.
//!
//! A board and its left-right mirror image are worth the same, so each side sees the board
//! turned until its king stands on the left. Networks of the first round do not do that.
//! Networks of the third kind have their own weights for each area the king stands in.
//!
//! The hidden layer of every position on the way to the current one is kept. For a new
//! position only the pieces that differ from the nearest kept one are added or taken away,
//! which is what makes it fast enough on a CPU. When the king enters another area, the
//! last position with the king there is the starting point.

use cozy_chess::{BitBoard, Board, Color, Piece, Square};
use std::path::Path;
use std::sync::{OnceLock, RwLock};

pub const INPUTS: usize = 768;
/// The hidden layer is made of whole blocks; memory for a position is kept for the widest one.
pub const BLOCK: usize = 256;
pub const MAX_HIDDEN: usize = 4 * BLOCK;
/// Fixed-point steps for the hidden layer and for the output weights.
pub const QA: i32 = 255;
pub const QB: i32 = 64;
/// Network output 1.0 means this many centipawns.
pub const SCALE: i32 = 400;
/// Outputs, chosen by the number of pieces on the board.
pub const STAGES: usize = 8;
/// Areas for the king, by its rank and its distance from the edge file.
#[rustfmt::skip]
const AREAS: [u8; 32] = [
    0, 1, 2, 3,
    4, 4, 5, 5,
    6, 6, 6, 6,
    7, 7, 7, 7,
    7, 7, 7, 7,
    7, 7, 7, 7,
    7, 7, 7, 7,
    7, 7, 7, 7,
];
const MOST_AREAS: usize = 8;
/// Positions kept, one for each move of a line. Longer lines use them again from the start.
const KEPT: usize = 128;
const FIRST: &[u8; 8] = b"QUEENNN1";
const SECOND: &[u8; 8] = b"QUEENNN2";
const THIRD: &[u8; 8] = b"QUEENNN3";

#[derive(Clone, Copy)]
#[repr(C, align(64))]
struct Block([i16; BLOCK]);

pub struct Network {
    pub hidden: usize,
    /// Each side's king is always on the left.
    pub mirrored: bool,
    /// 1, or `MOST_AREAS` when the weights depend on where the king stands.
    pub areas: usize,
    pub scale: i32,
    blocks: usize,
    /// One row for each input.
    weights: Vec<Block>,
    bias: Vec<Block>,
    /// For each stage the weights for the side to move, then for the other side.
    out: Vec<Block>,
    out_bias: [i32; STAGES],
}

pub fn stage(pieces: usize) -> usize {
    (pieces.saturating_sub(2) / 4).min(STAGES - 1)
}

/// Input number of a piece as `view` sees it: own pieces first, board turned for Black.
pub fn feature(view: Color, piece: Piece, colour: Color, sq: Square, turned: bool) -> usize {
    let side = usize::from(colour != view);
    let place = sq.relative_to(view) as usize ^ if turned { 7 } else { 0 };
    side * 384 + piece as usize * 64 + place
}

/// Whether the board is turned left to right for the side with this king.
pub fn turned(king: Square) -> bool {
    king.file() as usize >= 4
}

fn in_blocks(values: &[i16]) -> Vec<Block> {
    let whole = values.as_chunks::<BLOCK>();
    assert!(whole.1.is_empty());
    whole.0.iter().map(|v| Block(*v)).collect()
}

impl Network {
    /// `weights`: a row for each input; `out`: for each stage the two rows for both sides.
    pub fn new(
        hidden: usize,
        (areas, mirrored, scale): (usize, bool, i32),
        weights: &[i16],
        bias: &[i16],
        out: &[i16],
        out_bias: [i32; STAGES],
    ) -> Self {
        assert!(hidden.is_multiple_of(BLOCK) && hidden <= MAX_HIDDEN);
        assert_eq!(weights.len(), areas * INPUTS * hidden);
        assert_eq!((bias.len(), out.len()), (hidden, 2 * STAGES * hidden));
        Network {
            hidden,
            mirrored,
            areas,
            scale,
            blocks: hidden / BLOCK,
            weights: in_blocks(weights),
            bias: in_blocks(bias),
            out: in_blocks(out),
            out_bias,
        }
    }

    pub fn to_bytes(&self) -> Vec<u8> {
        let mut out = if self.areas == 1 { SECOND } else { THIRD }.to_vec();
        out.extend((self.hidden as u32).to_le_bytes());
        if self.areas > 1 {
            out.extend((self.areas as u32).to_le_bytes());
            out.extend((self.scale as u32).to_le_bytes());
        }
        let rows = self.weights.iter().chain(&self.bias).chain(&self.out);
        out.extend(rows.flat_map(|r| r.0).flat_map(i16::to_le_bytes));
        out.extend(self.out_bias.iter().flat_map(|v| v.to_le_bytes()));
        out
    }

    pub fn from_bytes(data: &[u8]) -> Result<Self, String> {
        let number = |at: usize| {
            data.get(at..at + 4)
                .map_or(0, |x| u32::from_le_bytes(x.try_into().unwrap()) as usize)
        };
        let first = data.starts_with(FIRST);
        let third = data.starts_with(THIRD);
        let stages = if first { 1 } else { STAGES };
        let hidden = number(8);
        let (areas, scale, head) = if third {
            (number(12), number(16), 20)
        } else {
            (1, SCALE as usize, 12)
        };
        let known = first || third || data.starts_with(SECOND);
        if !known
            || hidden == 0
            || !hidden.is_multiple_of(BLOCK)
            || hidden > MAX_HIDDEN
            || ![1, MOST_AREAS].contains(&areas)
            || !(1..=10_000).contains(&scale)
        {
            return Err("not a network of this engine version".into());
        }
        let words_end = head + (areas * INPUTS + 1 + 2 * stages) * hidden * 2;
        if data.len() != words_end + 4 * stages {
            return Err("the network file is damaged".into());
        }
        let words: Vec<i16> = data[head..words_end]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|c| i16::from_le_bytes(*c))
            .collect();
        let (weights, rest) = words.split_at(areas * INPUTS * hidden);
        let (bias, out) = rest.split_at(hidden);
        let mut out_bias = [0; STAGES];
        for (b, c) in out_bias
            .iter_mut()
            .zip(data[words_end..].as_chunks::<4>().0)
        {
            *b = i32::from_le_bytes(*c);
        }
        let mut out = out.to_vec();
        if first {
            out = out.repeat(STAGES);
            out_bias = [out_bias[0]; STAGES];
        }
        let shape = (areas, !first, scale as i32);
        Ok(Network::new(hidden, shape, weights, bias, &out, out_bias))
    }

    fn row(&self, input: usize) -> &[Block] {
        &self.weights[input * self.blocks..][..self.blocks]
    }

    /// Which weights a side uses: its king's area, and whether it sees the board turned.
    fn place(&self, b: &Board, view: Color) -> (usize, bool) {
        let king = b.king(view);
        let turn = self.mirrored && turned(king);
        if self.areas == 1 {
            return (0, turn);
        }
        let from_edge = (king.file() as usize).min(7 - king.file() as usize);
        let rank = king.relative_to(view).rank() as usize;
        (usize::from(AREAS[rank * 4 + from_edge]), turn)
    }
}

/// What a network is for. Only the first is needed; without the others nothing changes.
#[derive(Clone, Copy)]
pub enum Role {
    /// Every position.
    Main,
    /// The same, for every second search thread.
    Second,
    /// Positions with few pieces, in all threads.
    Endgame,
}

type Slots = RwLock<[Option<&'static Network>; 3]>;

/// The networks in use, if any. They live until the program ends, so readers need no lock.
fn slots() -> &'static Slots {
    static NETS: OnceLock<Slots> = OnceLock::new();
    NETS.get_or_init(|| RwLock::new([None; 3]))
}

pub fn current() -> Option<&'static Network> {
    used_as(Role::Main)
}

pub fn used_as(role: Role) -> Option<&'static Network> {
    slots().read().unwrap()[role as usize]
}

/// Loads a network file. An empty path goes back to the hand-written evaluation.
pub fn load(path: &str) -> Result<(), String> {
    load_as(Role::Main, path)
}

/// An empty path takes the network away again.
pub fn load_as(role: Role, path: &str) -> Result<(), String> {
    let net = if path.is_empty() {
        None
    } else {
        let data = std::fs::read(Path::new(path)).map_err(|e| e.to_string())?;
        Some(&*Box::leak(Box::new(Network::from_bytes(&data)?)))
    };
    slots().write().unwrap()[role as usize] = net;
    Ok(())
}

/// Where everything stands: a set of squares for each piece, then for White and Black.
type Men = [u64; 8];

fn men(b: &Board) -> Men {
    let [p, n, l, r, q, k] = Piece::ALL.map(|x| b.pieces(x).0);
    [
        p,
        n,
        l,
        r,
        q,
        k,
        b.colors(Color::White).0,
        b.colors(Color::Black).0,
    ]
}

/// The squares on which two positions differ.
fn changed(a: &Men, b: &Men) -> BitBoard {
    BitBoard(a.iter().zip(b).fold(0, |all, (x, y)| all | (x ^ y)))
}

fn man_on(men: &Men, sq: Square) -> Option<(Color, Piece)> {
    let has = |set: u64| set >> (sq as u32) & 1 != 0;
    let piece = Piece::ALL.into_iter().find(|&p| has(men[p as usize]))?;
    let colour = if has(men[6]) {
        Color::White
    } else {
        Color::Black
    };
    Some((colour, piece))
}

/// The hidden layer of one position as one side sees it.
#[derive(Clone)]
#[repr(C)]
struct Side {
    values: [Block; MAX_HIDDEN / BLOCK],
    /// The weights it was counted with.
    place: (usize, bool),
}

impl Side {
    fn empty(net: &Network, place: (usize, bool)) -> Self {
        let mut values = [Block([0; BLOCK]); MAX_HIDDEN / BLOCK];
        values[..net.blocks].copy_from_slice(&net.bias);
        Side { values, place }
    }
}

type Man = (Color, Piece, Square);

/// A list that lives as long as the search: at most all 32 pieces, never cleared.
struct Few {
    items: [Man; 32],
    count: usize,
}

impl Few {
    fn new() -> Self {
        Few {
            items: [(Color::White, Piece::Pawn, Square::A1); 32],
            count: 0,
        }
    }
    fn push(&mut self, item: Man) {
        self.items[self.count & 31] = item;
        self.count += 1;
    }
    fn all(&self) -> &[Man] {
        &self.items[..self.count.min(32)]
    }
}

/// Pieces to add and to take away to get from one position to another.
struct Steps {
    add: Few,
    remove: Few,
}

impl Steps {
    fn set(&mut self, from: &Men, to: &Men) {
        (self.add.count, self.remove.count) = (0, 0);
        for sq in changed(from, to) {
            if let Some((c, p)) = man_on(from, sq) {
                self.remove.push((c, p, sq));
            }
            if let Some((c, p)) = man_on(to, sq) {
                self.add.push((c, p, sq));
            }
        }
    }

    /// `to` = `from` with all steps done, as `view` sees them from its `place`. Without
    /// `from`, the steps are done on `to` itself.
    fn walk(
        &self,
        net: &Network,
        view: Color,
        (area, turn): (usize, bool),
        from: Option<&[Block]>,
        to: &mut [Block],
    ) {
        let row = |&(c, p, sq): &Man| net.row(area * INPUTS + feature(view, p, c, sq, turn));
        // Nearly always one of these: a move, a capture, castling, or a move and a capture.
        match (self.add.all(), self.remove.all()) {
            ([a], [r]) => pass(from, to, [row(a)], [row(r)]),
            ([a], [r, s]) => pass(from, to, [row(a)], [row(r), row(s)]),
            ([a, b], [r, s]) => pass(from, to, [row(a), row(b)], [row(r), row(s)]),
            ([a, b], [r, s, u]) => {
                pass(from, to, [row(a), row(b)], [row(r), row(s), row(u)]);
            }
            (add, remove) => {
                if let Some(from) = from {
                    to.copy_from_slice(from);
                }
                for a in add {
                    pass(None, to, [row(a)], []);
                }
                for r in remove {
                    pass(None, to, [], [row(r)]);
                }
            }
        }
    }
}

/// All rows at once, so that every number is loaded and stored only once.
fn pass<const A: usize, const R: usize>(
    from: Option<&[Block]>,
    to: &mut [Block],
    add: [&[Block]; A],
    remove: [&[Block]; R],
) {
    for (k, t) in to.iter_mut().enumerate() {
        let own;
        let f = if let Some(from) = from {
            &from[k]
        } else {
            own = *t;
            &own
        };
        let (add, remove) = (add.map(|r| &r[k].0), remove.map(|r| &r[k].0));
        for i in 0..BLOCK {
            let mut x = f.0[i];
            for a in add {
                x = x.wrapping_add(a[i]);
            }
            for r in remove {
                x = x.wrapping_sub(r[i]);
            }
            t.0[i] = x;
        }
    }
}

/// Sum of clamp(v)² · w. v · w fits in 16 bits because |w| is at most 127 in every network.
#[cfg(target_feature = "avx2")]
fn squares(values: &Block, weights: &Block) -> i32 {
    use std::arch::x86_64::*;
    // SAFETY: AVX2 is there when this is compiled, and both blocks are aligned and whole.
    unsafe {
        let (v, w) = (
            values.0.as_ptr().cast::<__m256i>(),
            weights.0.as_ptr().cast::<__m256i>(),
        );
        let (zero, one) = (_mm256_setzero_si256(), _mm256_set1_epi16(QA as i16));
        let mut sums = [zero; 4];
        for i in (0..BLOCK / 16).step_by(4) {
            for (j, s) in sums.iter_mut().enumerate() {
                let x = _mm256_load_si256(v.add(i + j));
                let x = _mm256_min_epi16(_mm256_max_epi16(x, zero), one);
                let xw = _mm256_mullo_epi16(x, _mm256_load_si256(w.add(i + j)));
                *s = _mm256_add_epi32(*s, _mm256_madd_epi16(xw, x));
            }
        }
        let s = _mm256_add_epi32(
            _mm256_add_epi32(sums[0], sums[1]),
            _mm256_add_epi32(sums[2], sums[3]),
        );
        let s = _mm_add_epi32(_mm256_castsi256_si128(s), _mm256_extracti128_si256::<1>(s));
        let s = _mm_add_epi32(s, _mm_shuffle_epi32::<0b0100_1110>(s));
        let s = _mm_add_epi32(s, _mm_shuffle_epi32::<0b1011_0001>(s));
        _mm_cvtsi128_si32(s)
    }
}

#[cfg(all(target_arch = "aarch64", target_feature = "neon"))]
fn squares(values: &Block, weights: &Block) -> i32 {
    use std::arch::aarch64::*;
    // SAFETY: NEON is always available on aarch64 targets where this compiles,
    // and both blocks are 64-byte aligned and whole (BLOCK is a multiple of 32).
    unsafe {
        let v = values.0.as_ptr();
        let w = weights.0.as_ptr();
        let zero = vdupq_n_s16(0);
        let one = vdupq_n_s16(QA as i16);
        let mut s0 = vdupq_n_s32(0);
        let mut s1 = vdupq_n_s32(0);
        let mut s2 = vdupq_n_s32(0);
        let mut s3 = vdupq_n_s32(0);
        let mut i = 0;
        while i < BLOCK {
            let x0 = vminq_s16(vmaxq_s16(vld1q_s16(v.add(i)), zero), one);
            let xw0 = vmulq_s16(x0, vld1q_s16(w.add(i)));
            s0 = vmlal_s16(s0, vget_low_s16(xw0), vget_low_s16(x0));
            s0 = vmlal_high_s16(s0, xw0, x0);

            let x1 = vminq_s16(vmaxq_s16(vld1q_s16(v.add(i + 8)), zero), one);
            let xw1 = vmulq_s16(x1, vld1q_s16(w.add(i + 8)));
            s1 = vmlal_s16(s1, vget_low_s16(xw1), vget_low_s16(x1));
            s1 = vmlal_high_s16(s1, xw1, x1);

            let x2 = vminq_s16(vmaxq_s16(vld1q_s16(v.add(i + 16)), zero), one);
            let xw2 = vmulq_s16(x2, vld1q_s16(w.add(i + 16)));
            s2 = vmlal_s16(s2, vget_low_s16(xw2), vget_low_s16(x2));
            s2 = vmlal_high_s16(s2, xw2, x2);

            let x3 = vminq_s16(vmaxq_s16(vld1q_s16(v.add(i + 24)), zero), one);
            let xw3 = vmulq_s16(x3, vld1q_s16(w.add(i + 24)));
            s3 = vmlal_s16(s3, vget_low_s16(xw3), vget_low_s16(x3));
            s3 = vmlal_high_s16(s3, xw3, x3);

            i += 32;
        }
        vaddvq_s32(vaddq_s32(vaddq_s32(s0, s1), vaddq_s32(s2, s3)))
    }
}

#[cfg(not(any(
    target_feature = "avx2",
    all(target_arch = "aarch64", target_feature = "neon")
)))]
fn squares(values: &Block, weights: &Block) -> i32 {
    squares_plain(values, weights)
}

#[cfg(any(
    test,
    not(any(
        target_feature = "avx2",
        all(target_arch = "aarch64", target_feature = "neon")
    ))
))]
fn squares_plain(values: &Block, weights: &Block) -> i32 {
    let mut sum = 0i32;
    for (v, w) in values.0.iter().zip(&weights.0) {
        let v = (*v).clamp(0, QA as i16);
        sum += i32::from(v.wrapping_mul(*w)) * i32::from(v);
    }
    sum
}

/// The hidden layers of the positions on the way to the current one.
pub struct Accumulator {
    /// The positions, by the number of moves from the root, and what White and Black see.
    men: [Men; KEPT],
    kept: [Vec<Side>; 2],
    /// The last position with the king in each area, turned or not.
    by_area: [Vec<(Side, Men)>; 2],
    steps: Steps,
    #[cfg(feature = "threat-cost")]
    threats: crate::threat_cost::Threats,
}

impl Accumulator {
    pub fn new(net: &Network) -> Self {
        let kept = || vec![Side::empty(net, (0, false)); KEPT];
        let by_area = || {
            let places = (0..MOST_AREAS).flat_map(|a| [(a, false), (a, true)]);
            places.map(|p| (Side::empty(net, p), [0; 8])).collect()
        };
        Accumulator {
            men: [[0; 8]; KEPT],
            kept: [kept(), kept()],
            by_area: [by_area(), by_area()],
            steps: Steps {
                add: Few::new(),
                remove: Few::new(),
            },
            #[cfg(feature = "threat-cost")]
            threats: crate::threat_cost::Threats::new(net),
        }
    }

    fn update(&mut self, net: &Network, b: &Board, at: usize) {
        let now = men(b);
        // Usually the position one move earlier, or a neighbour looked at just before.
        let before = (at + KEPT - 1) % KEPT;
        let far = |i: usize| changed(&self.men[i], &now).len();
        let (one, two) = (far(before), far(at));
        let near = if one <= two {
            [(one, before), (two, at)]
        } else {
            [(two, at), (one, before)]
        };
        // Both sides nearly always start from the same position.
        let mut known = None;
        for view in Color::ALL {
            let place = net.place(b, view);
            let kept = &mut self.kept[view as usize];
            let best = near.into_iter().find(|&(_, i)| kept[i].place == place);
            // Close enough: looking for something even closer costs more than it saves.
            if let Some((_, from)) = best.filter(|x| x.0 <= 6) {
                if known != Some(from) {
                    known = Some(from);
                    self.steps.set(&self.men[from], &now);
                }
                if from == at {
                    let side = &mut kept[at].values[..net.blocks];
                    self.steps.walk(net, view, place, None, side);
                } else {
                    let [from, to] = kept.get_disjoint_mut([from, at]).unwrap();
                    let (from, to) = (&from.values[..net.blocks], &mut to.values[..net.blocks]);
                    self.steps.walk(net, view, place, Some(from), to);
                }
            } else {
                let (old, old_men) =
                    &mut self.by_area[view as usize][2 * place.0 + usize::from(place.1)];
                let to = &mut kept[at].values[..net.blocks];
                known = None;
                self.steps.set(old_men, &now);
                let from = Some(&old.values[..net.blocks]);
                self.steps.walk(net, view, place, from, to);
                old.values[..net.blocks].copy_from_slice(to);
                *old_men = now;
            }
            kept[at].place = place;
        }
        self.men[at] = now;
    }

    /// Centipawns for the side to move, `ply` moves away from the root.
    pub fn score(&mut self, net: &Network, b: &Board, ply: usize) -> i32 {
        let at = ply % KEPT;
        self.update(net, b, at);
        #[cfg(feature = "threat-cost")]
        {
            let sides = [0, 1].map(|v| {
                let blocks = &self.kept[v][at].values[..net.blocks];
                // SAFETY: a block is nothing but its numbers, one after the other.
                unsafe { std::slice::from_raw_parts(blocks.as_ptr().cast::<i16>(), net.hidden) }
            });
            std::hint::black_box(self.threats.work(b, ply, sides));
        }
        let us = b.side_to_move();
        let stage = stage(b.occupied().len() as usize);
        let weights = &net.out[2 * stage * net.blocks..][..2 * net.blocks];
        let ours = &self.kept[us as usize][at].values[..net.blocks];
        let theirs = &self.kept[!us as usize][at].values[..net.blocks];
        let values = ours.iter().chain(theirs);
        // All blocks together could be too large for 32 bits.
        let total: i64 = values
            .zip(weights)
            .map(|(v, w)| i64::from(squares(v, w)))
            .sum();
        let unit = i64::from(QA * QB);
        let bias = i64::from(net.out_bias[stage]);
        ((total / i64::from(QA) + bias) * i64::from(net.scale) / unit) as i32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn random_net(hidden: usize, areas: usize) -> Network {
        let mut x = 12345u32;
        let mut some = |limit: i32, count: usize| -> Vec<i16> {
            let mut next = || {
                x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                ((x >> 16) as i32 % (2 * limit + 1) - limit) as i16
            };
            (0..count).map(|_| next()).collect()
        };
        let weights = some(60, areas * INPUTS * hidden);
        let (bias, out) = (some(100, hidden), some(127, 2 * STAGES * hidden));
        let out_bias = std::array::from_fn(|i| 77 * i as i32);
        let scale = if areas == 1 { SCALE } else { 333 };
        Network::new(
            hidden,
            (areas, true, scale),
            &weights,
            &bias,
            &out,
            out_bias,
        )
    }

    fn fresh(net: &Network, b: &Board) -> i32 {
        Accumulator::new(net).score(net, b, 0)
    }

    const SHAPES: [(usize, usize); 5] = [
        (BLOCK, 1),
        (2 * BLOCK, 1),
        (2 * BLOCK, MOST_AREAS),
        (3 * BLOCK, MOST_AREAS),
        (MAX_HIDDEN, MOST_AREAS),
    ];

    #[test]
    fn stepwise_equals_fresh_and_colours_mirror() {
        for (hidden, areas) in SHAPES {
            let net = Network::from_bytes(&random_net(hidden, areas).to_bytes()).unwrap();
            let mut running = Accumulator::new(&net);
            let mut b = Board::default();
            let moves = "e2e4 d7d5 e4d5 d8d5 b1c3 d5a5 g1f3 g8f6 f1c4 c7c6 e1h1 b7b5 a2a4";
            for (ply, mv) in moves.split(' ').enumerate() {
                b.play(mv.parse().unwrap());
                assert_eq!(running.score(&net, &b, ply), fresh(&net, &b), "{mv}");
            }
            let a: Board = "4k3/8/3q4/8/8/2N5/PP6/4K3 w - - 0 1".parse().unwrap();
            let c: Board = "4k3/pp6/2n5/8/8/3Q4/8/4K3 b - - 0 1".parse().unwrap();
            assert_eq!(fresh(&net, &a), fresh(&net, &c));
        }
    }

    #[test]
    fn left_and_right_are_the_same_and_kings_may_cross() {
        for (hidden, areas) in SHAPES {
            let net = random_net(hidden, areas);
            let fens = [
                "4k3/8/3q4/8/8/2N5/PP6/4K3 w - - 0 1",
                "3k4/8/4q3/8/8/5N2/6PP/3K4 w - - 0 1",
            ];
            let [a, c] = fens.map(|f| fresh(&net, &f.parse().unwrap()));
            assert_eq!(a, c);
            let mut running = Accumulator::new(&net);
            let mut b: Board = fens[0].parse().unwrap();
            let moves = "e1e2 e8d8 e2f3 d6h6 f3e4 d8e8 e4d4 h6h1";
            for (ply, mv) in moves.split(' ').enumerate() {
                b.play(mv.parse().unwrap());
                assert_eq!(running.score(&net, &b, ply), fresh(&net, &b), "{mv}");
            }
        }
    }

    /// Walks up and down a tree as a search does, leaving out positions, with long lines.
    #[test]
    fn jumping_around_in_the_tree_changes_nothing() {
        fn walk(net: &Network, acc: &mut Accumulator, b: &Board, ply: usize, x: &mut u32) {
            let mut moves = Vec::new();
            b.generate_moves(|m| {
                moves.extend(m);
                false
            });
            for _ in 0..if ply < 6 { 3 } else { 1 } {
                if ply > 300 || moves.is_empty() {
                    return;
                }
                *x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                let mut child = b.clone();
                child.play(moves[(*x >> 16) as usize % moves.len()]);
                if !(*x >> 8).is_multiple_of(3) {
                    assert_eq!(acc.score(net, &child, ply), fresh(net, &child));
                }
                if !(8..100).contains(&ply) {
                    walk(net, acc, &child, ply + 1, x);
                }
            }
        }
        let net = random_net(BLOCK, MOST_AREAS);
        let mut acc = Accumulator::new(&net);
        let start = "r3k2r/pp3ppp/2n5/3q4/3Q4/2N5/PP3PPP/R3K2R w KQkq - 0 1";
        walk(&net, &mut acc, &start.parse().unwrap(), 1, &mut 7);
        walk(&net, &mut acc, &start.parse().unwrap(), 100, &mut 9);
    }

    #[test]
    fn the_quick_sum_is_the_plain_sum() {
        let mut x = 99u32;
        let mut next = |low: i32, high: i32| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (low + (x >> 8) as i32 % (high - low + 1)) as i16
        };
        for _ in 0..200 {
            let v = Block(std::array::from_fn(|_| next(-400, 700)));
            let w = Block(std::array::from_fn(|_| next(-127, 127)));
            assert_eq!(squares(&v, &w), squares_plain(&v, &w));
        }
        for w in [127, -127] {
            let (v, w) = (Block([300; BLOCK]), Block([w; BLOCK]));
            assert_eq!(squares(&v, &w), squares_plain(&v, &w));
        }
    }

    #[test]
    fn networks_of_the_first_round_still_work() {
        let new = random_net(BLOCK, 1).to_bytes();
        let mut old = FIRST.to_vec();
        old.extend(&new[8..12 + (INPUTS + 3) * BLOCK * 2]);
        old.extend(5i32.to_le_bytes());
        let read = Network::from_bytes(&old).unwrap();
        assert!(!read.mirrored);
        assert_eq!(read.out[..2].len(), 2);
        assert!((0..STAGES).all(|s| read.out[2 * s].0 == read.out[0].0));
        // The king on the right half is not turned by such a network.
        let b = Board::default();
        assert_eq!(read.place(&b, Color::White), (0, false));
        assert_eq!(fresh(&read, &b), fresh(&read, &b));
    }

    #[test]
    fn damaged_files_are_refused() {
        for areas in [1, MOST_AREAS] {
            let mut data = random_net(BLOCK, areas).to_bytes();
            data.pop();
            assert!(Network::from_bytes(&data).is_err());
        }
    }
}
