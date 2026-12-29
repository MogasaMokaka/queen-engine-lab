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

/// The network in use, if any. It lives until the program ends, so readers need no lock.
fn slot() -> &'static RwLock<Option<&'static Network>> {
    static NET: OnceLock<RwLock<Option<&'static Network>>> = OnceLock::new();
    NET.get_or_init(|| RwLock::new(None))
}

pub fn current() -> Option<&'static Network> {
    *slot().read().unwrap()
}

/// Loads a network file. An empty path goes back to the hand-written evaluation.
pub fn load(path: &str) -> Result<(), String> {
    let net = if path.is_empty() {
        None
    } else {
        let data = std::fs::read(Path::new(path)).map_err(|e| e.to_string())?;
        Some(&*Box::leak(Box::new(Network::from_bytes(&data)?)))
    };
    *slot().write().unwrap() = net;
    Ok(())
}

type Men = [[BitBoard; 6]; 2];

/// The hidden layer of one position as one side sees it.
#[derive(Clone)]
struct Side {
    values: [Block; MAX_HIDDEN / BLOCK],
    /// The pieces counted in, and the weights they were counted with.
    men: Men,
    place: (usize, bool),
}

/// Pieces to add and to take away, as rows of weights.
#[derive(Default)]
struct Steps {
    add: Vec<usize>,
    remove: Vec<usize>,
}

fn men(b: &Board) -> Men {
    Color::ALL.map(|c| Piece::ALL.map(|p| b.colored_pieces(c, p)))
}

fn difference(a: &Men, b: &Men) -> u32 {
    let pairs = a.iter().flatten().zip(b.iter().flatten());
    pairs.map(|(x, y)| (x.0 ^ y.0).count_ones()).sum()
}

impl Side {
    fn empty(net: &Network, place: (usize, bool)) -> Self {
        let mut values = [Block([0; BLOCK]); MAX_HIDDEN / BLOCK];
        values[..net.blocks].copy_from_slice(&net.bias);
        Side {
            values,
            men: [[BitBoard::EMPTY; 6]; 2],
            place,
        }
    }

    /// Finds which rows lead from this position to the one with `now` on the board.
    fn steps(&self, view: Color, now: &Men, steps: &mut Steps) {
        steps.add.clear();
        steps.remove.clear();
        let (area, turn) = self.place;
        for colour in Color::ALL {
            for piece in Piece::ALL {
                let old = self.men[colour as usize][piece as usize];
                let new = now[colour as usize][piece as usize];
                let row = |sq| area * INPUTS + feature(view, piece, colour, sq, turn);
                steps.add.extend((new & !old).into_iter().map(row));
                steps.remove.extend((old & !new).into_iter().map(row));
            }
        }
    }
}

/// `to` = `from` with all steps done, two rows at a time.
fn walk(net: &Network, from: &[Block], to: &mut [Block], steps: &Steps) {
    let both = steps.add.len().min(steps.remove.len());
    let mut done = false;
    for (&a, &r) in steps.add.iter().zip(&steps.remove) {
        for (k, (x, y)) in net.row(a).iter().zip(net.row(r)).enumerate() {
            let old = if done { to[k] } else { from[k] };
            for i in 0..BLOCK {
                to[k].0[i] = old.0[i].wrapping_add(x.0[i]).wrapping_sub(y.0[i]);
            }
        }
        done = true;
    }
    if !done {
        to.copy_from_slice(from);
    }
    for &a in &steps.add[both..] {
        for (t, x) in to.iter_mut().zip(net.row(a)) {
            for i in 0..BLOCK {
                t.0[i] = t.0[i].wrapping_add(x.0[i]);
            }
        }
    }
    for &r in &steps.remove[both..] {
        for (t, x) in to.iter_mut().zip(net.row(r)) {
            for i in 0..BLOCK {
                t.0[i] = t.0[i].wrapping_sub(x.0[i]);
            }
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

#[cfg(not(target_feature = "avx2"))]
fn squares(values: &Block, weights: &Block) -> i32 {
    squares_plain(values, weights)
}

#[cfg(any(test, not(target_feature = "avx2")))]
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
    /// For White and Black, by the number of moves from the root.
    kept: [Vec<Side>; 2],
    /// The last position with the king in each area, turned or not.
    by_area: [Vec<Side>; 2],
    steps: Steps,
}

impl Accumulator {
    pub fn new(net: &Network) -> Self {
        let kept = || vec![Side::empty(net, (0, false)); KEPT];
        let by_area = || {
            let places = (0..MOST_AREAS).flat_map(|a| [(a, false), (a, true)]);
            places.map(|p| Side::empty(net, p)).collect()
        };
        Accumulator {
            kept: [kept(), kept()],
            by_area: [by_area(), by_area()],
            steps: Steps::default(),
        }
    }

    fn update(&mut self, net: &Network, b: &Board, at: usize) {
        let now = men(b);
        for view in Color::ALL {
            let place = net.place(b, view);
            let kept = &mut self.kept[view as usize];
            // Usually the position one move earlier, or a neighbour looked at just before.
            let near = [(at + KEPT - 1) % KEPT, at];
            let best = near
                .into_iter()
                .filter(|&i| kept[i].place == place)
                .map(|i| (difference(&kept[i].men, &now), i))
                .min();
            let old = &mut self.by_area[view as usize][2 * place.0 + usize::from(place.1)];
            if let Some((_, from)) = best.filter(|x| x.0 <= difference(&old.men, &now)) {
                kept[from].steps(view, &now, &mut self.steps);
                if from == at {
                    let side = &mut kept[at];
                    let before = side.values;
                    walk(
                        net,
                        &before[..net.blocks],
                        &mut side.values[..net.blocks],
                        &self.steps,
                    );
                } else {
                    let [from, to] = kept.get_disjoint_mut([from, at]).unwrap();
                    let values = &mut to.values[..net.blocks];
                    walk(net, &from.values[..net.blocks], values, &self.steps);
                }
            } else {
                old.steps(view, &now, &mut self.steps);
                let to = &mut kept[at].values[..net.blocks];
                walk(net, &old.values[..net.blocks], to, &self.steps);
                old.values[..net.blocks].copy_from_slice(to);
                old.men = now;
            }
            kept[at].men = now;
            kept[at].place = place;
        }
    }

    /// Centipawns for the side to move, `ply` moves away from the root.
    pub fn score(&mut self, net: &Network, b: &Board, ply: usize) -> i32 {
        let at = ply % KEPT;
        self.update(net, b, at);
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
