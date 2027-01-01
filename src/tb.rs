//! Endgame tables (Syzygy, up to five pieces): exact win, draw or loss, with the 50-move rule.
//! The files are read by the `pyrrhic-rs` library; how the search uses the answers is here.

#[cfg(feature = "tb")]
mod inner {
    use cozy_chess::*;
    use pyrrhic_rs::{DtzProbeValue, EngineAdapter, TableBases, WdlProbeResult};
    use std::sync::OnceLock;

    /// Score of a sure win from the tables: below every found mate, above everything else.
    pub const TABLE_WIN: i32 = 29_000;

    #[derive(Clone)]
    struct Attacks;

    impl EngineAdapter for Attacks {
        fn pawn_attacks(color: pyrrhic_rs::Color, sq: u64) -> u64 {
            let c = if color == pyrrhic_rs::Color::White {
                Color::White
            } else {
                Color::Black
            };
            get_pawn_attacks(Square::index(sq as usize), c).0
        }
        fn knight_attacks(sq: u64) -> u64 {
            get_knight_moves(Square::index(sq as usize)).0
        }
        fn bishop_attacks(sq: u64, occ: u64) -> u64 {
            get_bishop_moves(Square::index(sq as usize), BitBoard(occ)).0
        }
        fn rook_attacks(sq: u64, occ: u64) -> u64 {
            get_rook_moves(Square::index(sq as usize), BitBoard(occ)).0
        }
        fn queen_attacks(sq: u64, occ: u64) -> u64 {
            Self::bishop_attacks(sq, occ) | Self::rook_attacks(sq, occ)
        }
        fn king_attacks(sq: u64) -> u64 {
            get_king_moves(Square::index(sq as usize)).0
        }
    }

    static TABLES: OnceLock<TableBases<Attacks>> = OnceLock::new();

    /// Opens the tables once for the life of the program. Several folders are separated by ";".
    pub fn load(path: &str) -> Result<u32, String> {
        if TABLES.get().is_none() {
            // The library separates folders with ":", so a drive letter has to go.
            let folders: Vec<&str> = path
                .split(';')
                .map(|p| p.split_once(':').map_or(p, |(_, rest)| rest))
                .collect();
            let found = TableBases::new(folders.join(":")).map_err(|e| format!("{e:?}"))?;
            let _ = TABLES.set(found);
        }
        Ok(most())
    }

    /// Most pieces, kings included, that the open tables know. 0 without tables.
    pub fn most() -> u32 {
        TABLES.get().map_or(0, TableBases::max_pieces)
    }

    fn known(b: &Board) -> bool {
        b.occupied().len() <= most()
            && Color::ALL
                .iter()
                .all(|&c| b.castle_rights(c) == &CastleRights::EMPTY)
    }

    fn en_passant(b: &Board) -> u32 {
        b.en_passant().map_or(0, |f| {
            Square::new(f, Rank::Sixth.relative_to(b.side_to_move())) as u32
        })
    }

    fn sign(w: WdlProbeResult) -> i32 {
        match w {
            WdlProbeResult::Win => 1,
            WdlProbeResult::Loss => -1,
            _ => 0, // the 50-move rule turns the others into draws
        }
    }

    /// 1, 0 or -1 for the side to move. Only right after a capture or pawn move, because the
    /// answer does not know how many quiet moves were made before.
    pub fn probe(b: &Board) -> Option<i32> {
        if b.halfmove_clock() != 0 || !known(b) {
            return None;
        }
        let p = |x| b.pieces(x).0;
        TABLES
            .get()?
            .probe_wdl(
                b.colors(Color::White).0,
                b.colors(Color::Black).0,
                p(Piece::King),
                p(Piece::Queen),
                p(Piece::Rook),
                p(Piece::Bishop),
                p(Piece::Knight),
                p(Piece::Pawn),
                en_passant(b),
                b.side_to_move() == Color::White,
            )
            .ok()
            .map(sign)
    }

    pub struct Root {
        /// 1, 0 or -1 for the side to move.
        pub result: i32,
        /// The move that makes progress soonest when winning, or resists longest when losing.
        pub best: Move,
        /// Every move that keeps the result, the quickest progress first.
        pub keep: Vec<Move>,
    }

    /// The exact answer for the position on the board. Not for use inside the search.
    pub fn root(b: &Board) -> Option<Root> {
        if !known(b) {
            return None;
        }
        let p = |x| b.pieces(x).0;
        let found = TABLES
            .get()?
            .probe_root(
                b.colors(Color::White).0,
                b.colors(Color::Black).0,
                p(Piece::King),
                p(Piece::Queen),
                p(Piece::Rook),
                p(Piece::Bishop),
                p(Piece::Knight),
                p(Piece::Pawn),
                b.halfmove_clock().into(),
                en_passant(b),
                b.side_to_move() == Color::White,
            )
            .ok()?;
        let read = |v: &DtzProbeValue| {
            let DtzProbeValue::DtzResult(r) = v else {
                return None;
            };
            let promotion = match r.promotion {
                pyrrhic_rs::Piece::Queen => Some(Piece::Queen),
                pyrrhic_rs::Piece::Rook => Some(Piece::Rook),
                pyrrhic_rs::Piece::Bishop => Some(Piece::Bishop),
                pyrrhic_rs::Piece::Knight => Some(Piece::Knight),
                _ => None,
            };
            let mv = Move {
                from: Square::index(r.from_square.into()),
                to: Square::index(r.to_square.into()),
                promotion,
            };
            b.is_legal(mv).then_some((mv, sign(r.wdl), r.dtz))
        };
        let (mut best, mut result, _) = read(&found.root)?;
        let mut all: Vec<_> = found.moves[..found.num_moves]
            .iter()
            .filter_map(read)
            .collect();
        // The library overlooks that a pawn which moved two squares can be taken in passing, and
        // calls such a move better than it is. Asked about the position after it, it is right.
        for (mv, w, _) in &mut all {
            let mut after = b.clone();
            after.play_unchecked(*mv);
            if after.en_passant().is_some()
                && let Some(theirs) = probe(&after)
            {
                *w = (*w).min(-theirs);
            }
        }
        result = result.min(all.iter().map(|&(_, w, _)| w).max()?);
        all.retain(|&(_, w, _)| w >= result);
        all.sort_by_key(|&(m, _, moves)| (m != best, moves));
        let keep: Vec<Move> = all.into_iter().map(|(m, _, _)| m).collect();
        if !keep.contains(&best) {
            best = *keep.first()?;
        }
        Some(Root { result, best, keep })
    }
}

#[cfg(feature = "tb")]
pub use inner::*;

#[cfg(not(feature = "tb"))]
mod disabled {
    use cozy_chess::{Board, Move};

    pub const TABLE_WIN: i32 = 29_000;

    pub fn load(_path: &str) -> Result<u32, String> {
        Ok(0)
    }

    pub fn most() -> u32 {
        0
    }

    pub fn probe(_b: &Board) -> Option<i32> {
        None
    }

    pub struct Root {
        pub result: i32,
        pub best: Move,
        pub keep: Vec<Move>,
    }

    pub fn root(_b: &Board) -> Option<Root> {
        None
    }
}

#[cfg(not(feature = "tb"))]
pub use disabled::*;
