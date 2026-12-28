//! Static exchange evaluation: what a capture sequence on one square nets.

use cozy_chess::*;

pub fn value(p: Piece) -> i32 {
    match p {
        Piece::Pawn => 100,
        Piece::Knight => 320,
        Piece::Bishop => 330,
        Piece::Rook => 500,
        Piece::Queen => 950,
        Piece::King => 20_000,
    }
}

pub fn attackers_to(b: &Board, sq: Square, occ: BitBoard) -> BitBoard {
    let diagonal = b.pieces(Piece::Bishop) | b.pieces(Piece::Queen);
    let straight = b.pieces(Piece::Rook) | b.pieces(Piece::Queen);
    (get_pawn_attacks(sq, Color::Black) & b.colored_pieces(Color::White, Piece::Pawn))
        | (get_pawn_attacks(sq, Color::White) & b.colored_pieces(Color::Black, Piece::Pawn))
        | (get_knight_moves(sq) & b.pieces(Piece::Knight))
        | (get_king_moves(sq) & b.pieces(Piece::King))
        | (get_bishop_moves(sq, occ) & diagonal)
        | (get_rook_moves(sq, occ) & straight)
}

pub fn is_en_passant(b: &Board, mv: Move) -> bool {
    b.piece_on(mv.from) == Some(Piece::Pawn)
        && mv.from.file() != mv.to.file()
        && b.piece_on(mv.to).is_none()
}

/// Is `see` below zero? Taking something worth at least as much as the taker never is.
pub fn loses_material(b: &Board, mv: Move) -> bool {
    let taken = b.piece_on(mv.to).map_or(0, value);
    if let Some(piece) = b.piece_on(mv.from)
        && taken >= value(piece)
        && mv.promotion.is_none()
    {
        return false;
    }
    see(b, mv) < 0
}

/// Material the side to move gains (or loses, if negative) by playing `mv`,
/// assuming both sides keep recapturing with their cheapest piece.
pub fn see(b: &Board, mv: Move) -> i32 {
    let us = b.side_to_move();
    if b.colors(us).has(mv.to) {
        return 0; // castling is written as king takes own rook
    }
    let Some(piece) = b.piece_on(mv.from) else {
        return 0;
    };
    let mut gain = [0i32; 34];
    let mut occ = b.occupied() ^ mv.from.bitboard();
    gain[0] = b.piece_on(mv.to).map_or(0, value);
    if is_en_passant(b, mv) {
        gain[0] = value(Piece::Pawn);
        occ ^= Square::new(mv.to.file(), mv.from.rank()).bitboard();
    }
    let mut on_square = value(piece);
    if let Some(p) = mv.promotion {
        gain[0] += value(p) - value(Piece::Pawn);
        on_square = value(p);
    }
    let diagonal = b.pieces(Piece::Bishop) | b.pieces(Piece::Queen);
    let straight = b.pieces(Piece::Rook) | b.pieces(Piece::Queen);
    let mut attackers = attackers_to(b, mv.to, occ) & occ;
    let mut side = !us;
    let mut d = 0;
    loop {
        let mine = attackers & b.colors(side);
        let Some((p, from)) = Piece::ALL
            .iter()
            .find_map(|&p| (mine & b.pieces(p)).next_square().map(|s| (p, s)))
        else {
            break;
        };
        if p == Piece::King && !(attackers & b.colors(!side)).is_empty() {
            break; // the king may not step into an attack
        }
        d += 1;
        gain[d] = on_square - gain[d - 1];
        on_square = value(p);
        occ ^= from.bitboard();
        attackers |=
            (get_bishop_moves(mv.to, occ) & diagonal) | (get_rook_moves(mv.to, occ) & straight);
        attackers &= occ;
        side = !side;
    }
    while d > 0 {
        gain[d - 1] = -(-gain[d - 1]).max(gain[d]);
        d -= 1;
    }
    gain[0]
}
