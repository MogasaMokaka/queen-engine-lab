//! Our own small neural network: 768 inputs seen from both sides, one hidden layer,
//! one output. Trained by `trainer` on our own games only.
//!
//! The hidden layer is kept from the last scored position and only the pieces that
//! differ are added or taken away, which is what makes it fast enough on a CPU.

use cozy_chess::{BitBoard, Board, Color, Piece, Square};
use std::path::Path;
use std::sync::{OnceLock, RwLock};

pub const INPUTS: usize = 768;
pub const HIDDEN: usize = 256;
/// Fixed-point steps for the hidden layer and for the output weights.
pub const QA: i32 = 255;
pub const QB: i32 = 64;
/// Network output 1.0 means this many centipawns.
pub const SCALE: i32 = 400;
const MAGIC: &[u8; 8] = b"QUEENNN1";

pub struct Network {
    pub weights: Vec<[i16; HIDDEN]>,
    pub bias: [i16; HIDDEN],
    pub out: [[i16; HIDDEN]; 2],
    pub out_bias: i32,
}

/// Input number of a piece as `view` sees it: own pieces first, board turned for Black.
pub fn feature(view: Color, piece: Piece, colour: Color, sq: Square) -> usize {
    let side = usize::from(colour != view);
    side * 384 + piece as usize * 64 + sq.relative_to(view) as usize
}

impl Network {
    pub fn to_bytes(&self) -> Vec<u8> {
        let mut out = MAGIC.to_vec();
        out.extend((HIDDEN as u32).to_le_bytes());
        let rows = self.weights.iter().chain([&self.bias]).chain(&self.out);
        out.extend(rows.flatten().flat_map(|v| v.to_le_bytes()));
        out.extend(self.out_bias.to_le_bytes());
        out
    }

    pub fn from_bytes(data: &[u8]) -> Result<Self, String> {
        let size = 12 + (INPUTS + 3) * HIDDEN * 2 + 4;
        if data.len() != size || &data[..8] != MAGIC || data[8..12] != (HIDDEN as u32).to_le_bytes()
        {
            return Err("not a network of this engine version".into());
        }
        let mut words = data[12..size - 4]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|c| i16::from_le_bytes(*c));
        let mut row = || std::array::from_fn(|_| words.next().unwrap());
        Ok(Network {
            weights: (0..INPUTS).map(|_| row()).collect(),
            bias: row(),
            out: [row(), row()],
            out_bias: i32::from_le_bytes(data[size - 4..].try_into().unwrap()),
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

/// Hidden layer of the last scored position, for White and Black.
#[repr(C, align(64))]
pub struct Accumulator {
    values: [[i16; HIDDEN]; 2],
    pieces: [[BitBoard; 6]; 2],
}

impl Accumulator {
    pub fn new(net: &Network) -> Self {
        Accumulator {
            values: [net.bias; 2],
            pieces: [[BitBoard::EMPTY; 6]; 2],
        }
    }

    fn update(&mut self, net: &Network, b: &Board) {
        for colour in Color::ALL {
            for piece in Piece::ALL {
                let now = b.colored_pieces(colour, piece);
                let old = std::mem::replace(&mut self.pieces[colour as usize][piece as usize], now);
                for view in Color::ALL {
                    let values = &mut self.values[view as usize];
                    for sq in now & !old {
                        let row = &net.weights[feature(view, piece, colour, sq)];
                        for (v, w) in values.iter_mut().zip(row) {
                            *v = v.wrapping_add(*w);
                        }
                    }
                    for sq in old & !now {
                        let row = &net.weights[feature(view, piece, colour, sq)];
                        for (v, w) in values.iter_mut().zip(row) {
                            *v = v.wrapping_sub(*w);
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
        let mut total = 0i64; // both halves together could be too large for 32 bits
        for (values, weights) in [us, 1 - us].iter().map(|&v| &self.values[v]).zip(&net.out) {
            let mut sum = 0i32;
            for (v, w) in values.iter().zip(weights) {
                // v * w fits in 16 bits because the trainer keeps |w| at or below 127.
                let v = (*v).clamp(0, QA as i16);
                sum += i32::from(v.wrapping_mul(*w)) * i32::from(v);
            }
            total += i64::from(sum);
        }
        let unit = i64::from(QA * QB);
        ((total / i64::from(QA) + i64::from(net.out_bias)) * i64::from(SCALE) / unit) as i32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn random_net() -> Network {
        let mut x = 12345u32;
        let mut next = |limit: i32| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            ((x >> 16) as i32 % (2 * limit + 1) - limit) as i16
        };
        Network {
            weights: (0..INPUTS)
                .map(|_| std::array::from_fn(|_| next(60)))
                .collect(),
            bias: std::array::from_fn(|_| next(100)),
            out: std::array::from_fn(|_| std::array::from_fn(|_| next(127))),
            out_bias: 77,
        }
    }

    #[test]
    fn stepwise_equals_fresh_and_colours_mirror() {
        let net = Network::from_bytes(&random_net().to_bytes()).unwrap();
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
    fn damaged_files_are_refused() {
        let mut data = random_net().to_bytes();
        data.pop();
        assert!(Network::from_bytes(&data).is_err());
    }
}
