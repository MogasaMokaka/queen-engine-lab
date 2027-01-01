//! Idea C, threats as inputs: what would it cost? Only a measurement, compiled with the feature
//! "threat-cost" alone; laboratory/THREATS.md has the results. It does everything such a network would have
//! to do in addition: find which piece attacks which, compare with the position before, add and take
//! away one row for each change as both sides see it, and join the result with the usual hidden layer.
//! The weights are noise and the score stays as it is, so the search looks at the same positions.

use crate::nnue::Network;
use cozy_chess::{
    BitBoard, Board, Color, Piece, Square, get_bishop_moves, get_king_moves, get_knight_moves,
    get_pawn_attacks, get_rook_moves,
};
use std::sync::OnceLock;

/// About as many as there are different threats: piece, its square, piece under attack, its square.
const ROWS: usize = 60_000;
const KEPT: usize = 128;

#[derive(Clone, Copy)]
struct Map {
    men: [u8; 64],
    hits: [u64; 64],
}

const EMPTY: Map = Map {
    men: [0; 64],
    hits: [0; 64],
};

fn map(b: &Board) -> Map {
    let (mut out, all) = (EMPTY, b.occupied());
    for sq in all {
        let (p, c) = (b.piece_on(sq).unwrap(), b.color_on(sq).unwrap());
        let hits = match p {
            Piece::Pawn => get_pawn_attacks(sq, c),
            Piece::Knight => get_knight_moves(sq),
            Piece::Bishop => get_bishop_moves(sq, all),
            Piece::Rook => get_rook_moves(sq, all),
            Piece::Queen => get_bishop_moves(sq, all) | get_rook_moves(sq, all),
            Piece::King => get_king_moves(sq),
        };
        out.men[sq as usize] = 1 + p as u8 + 6 * c as u8;
        out.hits[sq as usize] = (hits & all).0;
    }
    out
}

fn table(width: usize) -> &'static [i8] {
    static TABLE: OnceLock<Vec<i8>> = OnceLock::new();
    TABLE.get_or_init(|| {
        (0..ROWS * width)
            .map(|i| (i * 7919 % 31) as i8 - 15)
            .collect()
    })
}

pub struct Threats {
    maps: Vec<Map>,
    sums: [Vec<Vec<i16>>; 2],
    joined: Vec<i16>,
    pub changes: u64,
    pub positions: u64,
}

impl Threats {
    pub fn new(net: &Network) -> Self {
        let sums = || vec![vec![0; net.hidden]; KEPT];
        Threats {
            maps: vec![EMPTY; KEPT],
            sums: [sums(), sums()],
            joined: vec![0; net.hidden],
            changes: 0,
            positions: 0,
        }
    }

    pub fn work(&mut self, b: &Board, ply: usize, hidden: [&[i16]; 2]) -> i16 {
        let (at, from) = (ply % KEPT, (ply + KEPT - 1) % KEPT);
        let (now, old) = (map(b), self.maps[from]);
        let (mut add, mut remove) = ([(0u8, 0u8); 128], [(0u8, 0u8); 128]);
        let (mut adds, mut removes) = (0, 0);
        let mut moved = 0u64;
        for s in 0..64 {
            moved |= u64::from(now.men[s] != old.men[s]) << s;
        }
        for s in 0..64 {
            let same = moved >> s & 1 == 0;
            let (o, n) = (old.hits[s], now.hits[s]);
            let keep = if same { o & n & !moved } else { 0 };
            for t in BitBoard(o & !keep) {
                remove[removes & 127] = (s as u8, t as u8);
                removes += 1;
            }
            for t in BitBoard(n & !keep) {
                add[adds & 127] = (s as u8, t as u8);
                adds += 1;
            }
        }
        // A jump to another part of the tree: a real network would start from a kept position here.
        let (adds, removes) = (adds.min(24), removes.min(24));
        self.changes += (adds + removes) as u64;
        self.positions += 1;
        let (width, mut seen) = (self.joined.len(), 0);
        let table = table(width);
        for view in Color::ALL {
            let turn = if b.king(view).file() as usize >= 4 {
                7
            } else {
                0
            };
            let row = |m: &Map, (s, t): (u8, u8)| {
                let place = |x: u8| Square::index(x.into()).relative_to(view) as usize ^ turn;
                let kind =
                    usize::from(m.men[usize::from(s)]) * 13 + usize::from(m.men[usize::from(t)]);
                let number = (kind * 4096 + place(s) * 64 + place(t)) % ROWS;
                &table[number * width..][..width]
            };
            let [a, z] = self.sums[view as usize]
                .get_disjoint_mut([from, at])
                .unwrap();
            z.copy_from_slice(a);
            for x in &add[..adds] {
                for (v, w) in z.iter_mut().zip(row(&now, *x)) {
                    *v = v.wrapping_add(i16::from(*w));
                }
            }
            for x in &remove[..removes] {
                for (v, w) in z.iter_mut().zip(row(&old, *x)) {
                    *v = v.wrapping_sub(i16::from(*w));
                }
            }
            for ((j, v), h) in self.joined.iter_mut().zip(&*z).zip(hidden[view as usize]) {
                *j = v.wrapping_add(*h);
            }
            seen ^= self.joined[usize::from(now.men[0])];
        }
        self.maps[at] = now;
        seen
    }
}

impl Drop for Threats {
    fn drop(&mut self) {
        if self.positions > 50_000 {
            let each = self.changes as f64 / self.positions as f64;
            eprintln!("threats changed in each position: {each:.1}");
        }
    }
}
