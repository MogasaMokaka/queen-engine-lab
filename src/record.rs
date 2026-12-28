//! One training position in 32 bytes: occupied squares (8), piece codes (16), White's
//! score (2), result (1), side to move (1), half moves played (2), castling rights (1).

use cozy_chess::{Board, Color, Piece};

pub const RECORD: usize = 32;
pub type Record = [u8; RECORD];

pub fn pack(b: &Board, white_score: i32, ply: u16) -> Record {
    let mut out = [0; RECORD];
    out[..8].copy_from_slice(&b.occupied().0.to_le_bytes());
    for (i, sq) in b.occupied().into_iter().enumerate() {
        let code = b.piece_on(sq).unwrap() as u8 | (b.color_on(sq).unwrap() as u8) << 3;
        out[8 + i / 2] |= code << (4 * (i % 2));
    }
    set_score(&mut out, white_score);
    out[27] = b.side_to_move() as u8;
    out[28..30].copy_from_slice(&ply.to_le_bytes());
    for (i, c) in Color::ALL.into_iter().enumerate() {
        let r = b.castle_rights(c);
        out[30] |= (u8::from(r.short.is_some()) | u8::from(r.long.is_some()) << 1) << (2 * i);
    }
    out
}

pub fn set_score(r: &mut Record, white_score: i32) {
    r[24..26].copy_from_slice(&(white_score.clamp(-32_000, 32_000) as i16).to_le_bytes());
}

pub fn fen(r: &Record) -> String {
    let mut occupied = u64::from_le_bytes(r[..8].try_into().unwrap());
    let mut squares = [None; 64];
    for i in 0..32 {
        if occupied == 0 {
            break;
        }
        let sq = occupied.trailing_zeros() as usize;
        occupied &= occupied - 1;
        let code = r[8 + i / 2] >> (4 * (i % 2)) & 15;
        let letter = ['p', 'n', 'b', 'r', 'q', 'k'][Piece::index((code & 7).into()) as usize];
        squares[sq] = Some(if code & 8 == 0 {
            letter.to_ascii_uppercase()
        } else {
            letter
        });
    }
    let mut out = String::new();
    for rank in (0..8).rev() {
        let mut empty = 0;
        for file in 0..8 {
            match squares[rank * 8 + file] {
                None => empty += 1,
                Some(c) => {
                    if empty > 0 {
                        out += &empty.to_string();
                        empty = 0;
                    }
                    out.push(c);
                }
            }
        }
        if empty > 0 {
            out += &empty.to_string();
        }
        if rank > 0 {
            out.push('/');
        }
    }
    let castling: String = "KQkq"
        .chars()
        .enumerate()
        .filter(|(i, _)| r[30] >> i & 1 == 1)
        .map(|x| x.1)
        .collect();
    let side = if r[27] == 0 { 'w' } else { 'b' };
    let castling = if castling.is_empty() { "-" } else { &castling };
    format!("{out} {side} {castling} - 0 1")
}

pub fn board(r: &Record) -> Option<Board> {
    fen(r).parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_position_survives_packing() {
        for text in [
            "r3k2r/pppq1ppp/2npbn2/2b1p3/2B1P3/2NPBN2/PPPQ1PPP/R3K2R w KQkq - 0 1",
            "8/5pk1/1p2p1p1/p2rP2p/P2P1P1P/1P2R1P1/5K2/8 b - - 0 1",
            "r3k3/8/8/8/8/8/8/4K2R w Kq - 0 1",
        ] {
            let b: Board = text.parse().unwrap();
            let r = pack(&b, -321, 17);
            assert_eq!(fen(&r), text);
            assert_eq!(board(&r).unwrap().hash(), b.hash());
            assert_eq!(i16::from_le_bytes([r[24], r[25]]), -321);
        }
    }
}
