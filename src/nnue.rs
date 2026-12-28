//! Our own small neural network: 768 inputs seen from both sides, one hidden layer, and
//! one output for each stage of the game. Trained by `trainer` on our own games.
//!
//! A board and its left-right mirror image are worth the same, so each side sees the board
//! turned until its king stands on the left. Networks of the first round do not do that.
//!
//! The hidden layer is kept from the last scored position and only the pieces that
//! differ are added or taken away, which is what makes it fast enough on a CPU.

use cozy_chess::{BitBoard, Board, Color, Piece, Square};
use std::path::Path;
use std::sync::{OnceLock, RwLock};

pub const INPUTS: usize = 768;
/// The hidden layer has one or two blocks; memory is kept for the wider one.
pub const BLOCK: usize = 256;
pub const MAX_HIDDEN: usize = 2 * BLOCK;
/// Fixed-point steps for the hidden layer and for the output weights.
pub const QA: i32 = 255;
pub const QB: i32 = 64;
/// Network output 1.0 means this many centipawns.
pub const SCALE: i32 = 400;
/// Outputs, chosen by the number of pieces on the board.
pub const STAGES: usize = 8;
const FIRST: &[u8; 8] = b"QUEENNN1";
const MAGIC: &[u8; 8] = b"QUEENNN2";

pub struct Network {
    pub hidden: usize,
    pub weights: Vec<[i16; MAX_HIDDEN]>,
    pub bias: [i16; MAX_HIDDEN],
    pub out: [[[i16; MAX_HIDDEN]; 2]; STAGES],
    pub out_bias: [i32; STAGES],
    /// Each side's king is always on the left.
    pub mirrored: bool,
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

impl Network {
    pub fn to_bytes(&self) -> Vec<u8> {
        let mut out = MAGIC.to_vec();
        out.extend((self.hidden as u32).to_le_bytes());
        let rows = self.weights.iter().chain([&self.bias]);
        let rows = rows.chain(self.out.iter().flatten());
        out.extend(
            rows.flat_map(|r| &r[..self.hidden])
                .flat_map(|v| v.to_le_bytes()),
        );
        out.extend(self.out_bias.iter().flat_map(|v| v.to_le_bytes()));
        out
    }

    pub fn from_bytes(data: &[u8]) -> Result<Self, String> {
        let first = data.starts_with(FIRST);
        let stages = if first { 1 } else { STAGES };
        let hidden = data
            .get(8..12)
            .map_or(0, |x| u32::from_le_bytes(x.try_into().unwrap()) as usize);
        let words_end = 12 + (INPUTS + 1 + 2 * stages) * hidden * 2;
        if !(first || data.starts_with(MAGIC))
            || ![BLOCK, MAX_HIDDEN].contains(&hidden)
            || data.len() != words_end + 4 * stages
        {
            return Err("not a network of this engine version".into());
        }
        let mut words = data[12..words_end]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|c| i16::from_le_bytes(*c));
        let mut row =
            || std::array::from_fn(|k| if k < hidden { words.next().unwrap() } else { 0 });
        let weights = (0..INPUTS).map(|_| row()).collect();
        let bias = row();
        let mut out = [[[0; MAX_HIDDEN]; 2]; STAGES];
        for o in out.iter_mut().take(stages) {
            *o = [row(), row()];
        }
        let mut out_bias = [0; STAGES];
        for (b, c) in out_bias
            .iter_mut()
            .zip(data[words_end..].as_chunks::<4>().0)
        {
            *b = i32::from_le_bytes(*c);
        }
        if first {
            out = [out[0]; STAGES];
            out_bias = [out_bias[0]; STAGES];
        }
        Ok(Network {
            hidden,
            weights,
            bias,
            out,
            out_bias,
            mirrored: !first,
        })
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

/// The part of a row that this network uses, in blocks of fixed size: that is fastest.
fn blocks<'a>(row: &'a [i16; MAX_HIDDEN], net: &Network) -> impl Iterator<Item = &'a [i16; BLOCK]> {
    row.as_chunks::<BLOCK>().0.iter().take(net.hidden / BLOCK)
}

fn blocks_mut<'a>(
    row: &'a mut [i16; MAX_HIDDEN],
    net: &Network,
) -> impl Iterator<Item = &'a mut [i16; BLOCK]> {
    let used = net.hidden / BLOCK;
    row.as_chunks_mut::<BLOCK>().0.iter_mut().take(used)
}

/// Hidden layer of the last scored position, for White and Black.
#[repr(C, align(64))]
pub struct Accumulator {
    values: [[i16; MAX_HIDDEN]; 2],
    /// The pieces counted in, for each view.
    pieces: [[[BitBoard; 6]; 2]; 2],
    turned: [bool; 2],
}

impl Accumulator {
    pub fn new(net: &Network) -> Self {
        Accumulator {
            values: [net.bias; 2],
            pieces: [[[BitBoard::EMPTY; 6]; 2]; 2],
            turned: [false; 2],
        }
    }

    fn update(&mut self, net: &Network, b: &Board) {
        for view in Color::ALL {
            let v = view as usize;
            let turn = net.mirrored && turned(b.king(view));
            if turn != self.turned[v] {
                // Every piece has another place now: start again for this view.
                self.turned[v] = turn;
                self.values[v] = net.bias;
                self.pieces[v] = [[BitBoard::EMPTY; 6]; 2];
            }
            let values = &mut self.values[v];
            for colour in Color::ALL {
                for piece in Piece::ALL {
                    let now = b.colored_pieces(colour, piece);
                    let place = &mut self.pieces[v][colour as usize][piece as usize];
                    let old = std::mem::replace(place, now);
                    for sq in now & !old {
                        let row = &net.weights[feature(view, piece, colour, sq, turn)];
                        for (vs, ws) in blocks_mut(values, net).zip(blocks(row, net)) {
                            for (v, w) in vs.iter_mut().zip(ws) {
                                *v = v.wrapping_add(*w);
                            }
                        }
                    }
                    for sq in old & !now {
                        let row = &net.weights[feature(view, piece, colour, sq, turn)];
                        for (vs, ws) in blocks_mut(values, net).zip(blocks(row, net)) {
                            for (v, w) in vs.iter_mut().zip(ws) {
                                *v = v.wrapping_sub(*w);
                            }
                        }
                    }
                }
            }
        }
    }

    /// Centipawns for the side to move.
    pub fn score(&mut self, net: &Network, b: &Board) -> i32 {
        self.update(net, b);
        let us = b.side_to_move() as usize;
        let stage = stage(b.occupied().len() as usize);
        let mut total = 0i64; // both halves together could be too large for 32 bits
        for (values, weights) in [us, 1 - us]
            .iter()
            .map(|&v| &self.values[v])
            .zip(&net.out[stage])
        {
            for (vs, ws) in blocks(values, net).zip(blocks(weights, net)) {
                let mut sum = 0i32;
                for (v, w) in vs.iter().zip(ws) {
                    // v * w fits in 16 bits because the trainer keeps |w| at or below 127.
                    let v = (*v).clamp(0, QA as i16);
                    sum += i32::from(v.wrapping_mul(*w)) * i32::from(v);
                }
                total += i64::from(sum);
            }
        }
        let unit = i64::from(QA * QB);
        ((total / i64::from(QA) + i64::from(net.out_bias[stage])) * i64::from(SCALE) / unit) as i32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn random_net(hidden: usize) -> Network {
        let mut x = 12345u32;
        let mut next = |limit: i32| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            ((x >> 16) as i32 % (2 * limit + 1) - limit) as i16
        };
        let mut net = Network {
            hidden,
            weights: (0..INPUTS)
                .map(|_| std::array::from_fn(|_| next(60)))
                .collect(),
            bias: std::array::from_fn(|_| next(100)),
            out: std::array::from_fn(|_| {
                std::array::from_fn(|_| std::array::from_fn(|_| next(127)))
            }),
            out_bias: std::array::from_fn(|i| 77 * i as i32),
            mirrored: true,
        };
        // The unused block is empty, as after reading a file.
        let rows = net.weights.iter_mut().chain([&mut net.bias]);
        for r in rows.chain(net.out.iter_mut().flatten()) {
            r[hidden..].fill(0);
        }
        net
    }

    #[test]
    fn stepwise_equals_fresh_and_colours_mirror() {
        for hidden in [BLOCK, MAX_HIDDEN] {
            stepwise(hidden);
        }
    }

    fn stepwise(hidden: usize) {
        let net = Network::from_bytes(&random_net(hidden).to_bytes()).unwrap();
        let mut running = Accumulator::new(&net);
        let mut b = Board::default();
        for mv in "e2e4 d7d5 e4d5 d8d5 b1c3 d5a5 g1f3 g8f6 f1c4 c7c6 e1h1 b7b5 a2a4".split(' ') {
            b.play(mv.parse().unwrap());
            assert_eq!(
                running.score(&net, &b),
                Accumulator::new(&net).score(&net, &b),
                "{mv}"
            );
        }
        let a: Board = "4k3/8/3q4/8/8/2N5/PP6/4K3 w - - 0 1".parse().unwrap();
        let c: Board = "4k3/pp6/2n5/8/8/3Q4/8/4K3 b - - 0 1".parse().unwrap();
        assert_eq!(
            Accumulator::new(&net).score(&net, &a),
            Accumulator::new(&net).score(&net, &c)
        );
    }

    #[test]
    fn left_and_right_are_the_same_and_kings_may_cross() {
        let net = random_net(MAX_HIDDEN);
        let fens = [
            "4k3/8/3q4/8/8/2N5/PP6/4K3 w - - 0 1",
            "3k4/8/4q3/8/8/5N2/6PP/3K4 w - - 0 1",
        ];
        let [a, c] = fens.map(|f| Accumulator::new(&net).score(&net, &f.parse().unwrap()));
        assert_eq!(a, c);
        let mut running = Accumulator::new(&net);
        let mut b: Board = fens[0].parse().unwrap();
        for mv in "e1e2 e8d8 e2f3 d6h6 f3e4 d8e8 e4d4 h6h1".split(' ') {
            b.play(mv.parse().unwrap());
            assert_eq!(
                running.score(&net, &b),
                Accumulator::new(&net).score(&net, &b),
                "{mv}"
            );
        }
    }

    #[test]
    fn networks_of_the_first_round_still_work() {
        let mut net = random_net(BLOCK);
        net.mirrored = false;
        net.out = [net.out[0]; STAGES];
        net.out_bias = [5; STAGES];
        let new = net.to_bytes();
        let mut old = FIRST.to_vec();
        old.extend(&new[8..12 + (INPUTS + 3) * BLOCK * 2]);
        old.extend(5i32.to_le_bytes());
        let read = Network::from_bytes(&old).unwrap();
        assert!(!read.mirrored);
        let b = Board::default();
        assert_eq!(
            Accumulator::new(&read).score(&read, &b),
            Accumulator::new(&net).score(&net, &b)
        );
    }

    #[test]
    fn damaged_files_are_refused() {
        let mut data = random_net(BLOCK).to_bytes();
        data.pop();
        assert!(Network::from_bytes(&data).is_err());
    }
}
