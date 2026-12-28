//! Draw rules that the board library leaves to us.

use cozy_chess::{BitBoard, Board, Color, Move, Piece, Rank, Square, get_pawn_attacks};

/// True when neither side can possibly give mate (FIDE dead positions by material).
pub fn insufficient_material(b: &Board) -> bool {
    let heavy = b.pieces(Piece::Pawn) | b.pieces(Piece::Rook) | b.pieces(Piece::Queen);
    if !heavy.is_empty() {
        return false;
    }
    let knights = b.pieces(Piece::Knight);
    let bishops = b.pieces(Piece::Bishop);
    if knights.len() + bishops.len() <= 1 {
        return true;
    }
    // Any number of bishops all on one colour of square can never mate.
    knights.is_empty()
        && ((bishops & BitBoard::DARK_SQUARES).is_empty()
            || (bishops & BitBoard::LIGHT_SQUARES).is_empty())
}

/// Key used for repetition: the en passant file only counts if the capture is legal.
pub fn repetition_key(b: &Board) -> u64 {
    let Some(file) = b.en_passant() else {
        return b.hash();
    };
    let us = b.side_to_move();
    let target = Square::new(file, Rank::Sixth.relative_to(us));
    let capturers = get_pawn_attacks(target, !us) & b.colored_pieces(us, Piece::Pawn);
    let legal = capturers.into_iter().any(|from| {
        b.is_legal(Move {
            from,
            to: target,
            promotion: None,
        })
    });
    if legal { b.hash() } else { b.hash_without_ep() }
}

pub fn has_non_pawn_material(b: &Board, c: Color) -> bool {
    !(b.colors(c) & !(b.pieces(Piece::Pawn) | b.pieces(Piece::King))).is_empty()
}

pub fn has_legal_move(b: &Board) -> bool {
    b.generate_moves(|_| true)
}
