//! Iterative deepening principal variation search.

use crate::draw::{has_legal_move, has_non_pawn_material, insufficient_material, repetition_key};
use crate::eval::{evaluate, evaluate_net, king_pressed};
use crate::nnue::{self, Accumulator, Network, Role};
use crate::params::{self as p};
use crate::see::{is_en_passant, loses_material, see, value};
use crate::style::{Style, root_groups};
use crate::tb::{self, TABLE_WIN};
use crate::time::Budget;
use crate::tt::{Bound, Entry, Tt};
use cozy_chess::util::display_uci_move;
use cozy_chess::*;
use std::sync::atomic::{
    AtomicBool, AtomicPtr, AtomicU64,
    Ordering::{Acquire, Relaxed, Release},
};
use std::time::Instant;

pub const MAX_PLY: usize = 120;
pub const INF: i32 = 32_000;
pub const MATE: i32 = 31_000;
pub const MATE_BOUND: i32 = MATE - 1_000;

#[derive(Clone, Copy, Debug, Default)]
pub struct Limits {
    pub depth: Option<i32>,
    pub nodes: Option<u64>,
    pub budget: Option<Budget>,
    /// Hold the answer until `stop` (or `ponderhit`), even if the search is done.
    pub infinite: bool,
    pub style: Style,
    /// With a network for endgames: it is used from this many pieces down. 0: never.
    pub endgame_pieces: u32,
}

/// State shared between the UCI thread and every search thread.
pub struct Signals {
    pub stop: AtomicBool,
    pub pondering: AtomicBool,
    started: Instant,
    /// Milliseconds after `started` at which our own clock began to run.
    clock_from: AtomicU64,
    nodes: AtomicU64,
}

impl Signals {
    pub fn new(pondering: bool) -> Self {
        Signals {
            stop: AtomicBool::new(false),
            pondering: AtomicBool::new(pondering),
            started: Instant::now(),
            clock_from: AtomicU64::new(0),
            nodes: AtomicU64::new(0),
        }
    }

    pub fn elapsed(&self) -> u64 {
        self.started.elapsed().as_millis() as u64
    }

    /// The expected move was played: our clock runs from now on. If we already
    /// thought long enough on the opponent's time, answer at once.
    pub fn ponder_hit(&self, budget: Option<Budget>) {
        let now = self.elapsed();
        self.clock_from.store(now, Relaxed);
        self.pondering.store(false, Relaxed);
        if budget.is_some_and(|b| now >= b.soft) {
            self.stop.store(true, Relaxed);
        }
    }
}

pub struct SearchResult {
    pub best: Option<Move>,
    pub ponder: Option<Move>,
    pub score: i32,
    pub depth: i32,
    pub nodes: u64,
}

type Reductions = [[i32; 64]; 64];
static REDUCTIONS: AtomicPtr<Reductions> = AtomicPtr::new(std::ptr::null_mut());

/// Fills the table of late move reductions again, after one of its numbers has changed.
pub fn refresh_reductions() {
    let mut t = Box::new([[0; 64]; 64]);
    for (d, row) in t.iter_mut().enumerate().skip(1) {
        for (m, r) in row.iter_mut().enumerate().skip(1) {
            *r = (f64::from(p::LMR_BASE.get()) / 100.0
                + (d as f64).ln() * (m as f64).ln() * 100.0 / f64::from(p::LMR_DIVISOR.get()))
                as i32;
        }
    }
    // The old table is never freed: a search might still read it, and it is small.
    REDUCTIONS.store(Box::leak(t), Release);
}

fn reductions() -> &'static Reductions {
    let mut table = REDUCTIONS.load(Acquire);
    if table.is_null() {
        refresh_reductions();
        table = REDUCTIONS.load(Acquire);
    }
    // SAFETY: it is not null and was leaked above, so it lives as long as the program.
    unsafe { &*table }
}

type Scored = (Move, i32);
const NO_PIECE: usize = 12 * 64;
const HISTORY_MAX: i32 = 16_384;
/// Entries for each kind of score correction, and its fixed point.
const ERRORS: usize = 1 << 14;
const ERROR_UNIT: i32 = 256;
const PAWN_PLACES: usize = 1 << 10;
/// Most time for one move, looking for a mate where the tables already know the result.
const SURE_MS: u64 = 1_000;
/// From this score on we do not go back to earlier positions.
const AHEAD: i32 = 120;

/// Memory one search thread keeps between moves.
pub struct Worker {
    /// By side; with HISTORY_DANGER also by whether the piece leaves or enters an attacked square.
    history: Box<[[[i32; 64]; 64]; 8]>,
    /// Indexed by (previous piece, its square), then (piece, square).
    follow: Vec<[i16; 6 * 64]>,
    killers: [[Option<Move>; 2]; MAX_PLY + 2],
    /// The squares the other side attacks, at each ply.
    danger: [BitBoard; MAX_PLY + 2],
    /// How many moves at this ply were refuted since its parent began.
    refuted: [i32; MAX_PLY + 3],
    /// How well captures did: (moving piece, target square, captured piece).
    takes: Vec<[i32; 6]>,
    /// How far the static score was off, by pawns and by each side's pieces.
    errors: Vec<[[i32; ERRORS]; 3]>,
    /// The same by the last two moves.
    move_errors: Vec<[i32; ERRORS]>,
    /// How well quiet moves did with the same pawns: (pawns, then piece and square).
    with_pawns: Vec<[i16; 12 * 64]>,
    /// The quiet move that led to each ply.
    quiet_before: [Option<Move>; MAX_PLY + 2],
    /// The one move left out while testing whether it is the only good one.
    excluded: [Option<Move>; MAX_PLY + 2],
    /// Which quiet moves worked at each distance from the root, in this search only.
    early: Vec<[i16; 64 * 64]>,
    /// How much less deep the move leading here was looked at.
    reduced: [i32; MAX_PLY + 2],
    /// Where one good answer is expected to refute the move before.
    cut: [bool; MAX_PLY + 2],
    /// Positions searched below each move at the root.
    work: Vec<(Move, u64)>,
    keys: Vec<u64>,
    path: [usize; MAX_PLY + 2],
    evals: [i32; MAX_PLY + 2],
    lists: Vec<Vec<Scored>>,
    tried: Vec<Vec<Move>>,
    pv: Vec<Vec<Move>>,
    nodes: u64,
    root_depth: i32,
    main: bool,
    /// Set for a whole search when we were clearly winning at its start.
    ahead: bool,
    /// What a repetition costs the side at the root; see DRAW_DISLIKE.
    dislike: i32,
    net: Option<(&'static Network, Box<Accumulator>)>,
    /// Takes over from `net` when at most this many pieces are left.
    endgame: Option<(&'static Network, Box<Accumulator>, u32)>,
    /// Ask the endgame tables inside the search. Off when the root is in them already.
    tables: bool,
    /// The only moves allowed at the root, or empty for all.
    only: Vec<Move>,
}

impl Default for Worker {
    fn default() -> Self {
        Self::new()
    }
}

impl Worker {
    pub fn new() -> Self {
        Worker {
            history: Box::new([[[0; 64]; 64]; 8]),
            danger: [BitBoard::EMPTY; MAX_PLY + 2],
            refuted: [0; MAX_PLY + 3],
            follow: vec![[0; 6 * 64]; NO_PIECE + 1],
            killers: [[None; 2]; MAX_PLY + 2],
            takes: vec![[0; 6]; 12 * 64],
            errors: vec![[[0; ERRORS]; 3]; 2],
            move_errors: vec![[0; ERRORS]; 2],
            with_pawns: vec![[0; 12 * 64]; PAWN_PLACES],
            quiet_before: [None; MAX_PLY + 2],
            excluded: [None; MAX_PLY + 2],
            early: vec![[0; 64 * 64]; EARLY],
            reduced: [0; MAX_PLY + 2],
            cut: [false; MAX_PLY + 2],
            work: Vec::new(),
            keys: Vec::with_capacity(1024),
            path: [NO_PIECE; MAX_PLY + 2],
            evals: [0; MAX_PLY + 2],
            lists: vec![Vec::new(); MAX_PLY + 2],
            tried: vec![Vec::new(); MAX_PLY + 2],
            pv: vec![Vec::new(); MAX_PLY + 2],
            nodes: 0,
            root_depth: 0,
            main: true,
            ahead: false,
            dislike: 0,
            net: None,
            endgame: None,
            tables: false,
            only: Vec::new(),
        }
    }

    fn evaluate(&mut self, b: &Board, style: &Style, ply: usize) -> i32 {
        if let Some((net, acc, most)) = &mut self.endgame
            && b.occupied().len() <= *most
        {
            return evaluate_net(b, style, net, acc, ply);
        }
        match &mut self.net {
            Some((net, acc)) => evaluate_net(b, style, net, acc, ply),
            None => evaluate(b, style),
        }
    }

    /// Which part of the move memory belongs to this move.
    fn part(&self, us: usize, ply: usize, mv: Move) -> usize {
        let d = self.danger[ply];
        us + 2 * usize::from(d.has(mv.from)) + 4 * usize::from(d.has(mv.to))
    }

    fn age(&mut self) {
        self.danger = [BitBoard::EMPTY; MAX_PLY + 2];
        self.refuted = [0; MAX_PLY + 3];
        self.killers = [[None; 2]; MAX_PLY + 2];
        self.excluded = [None; MAX_PLY + 2];
        self.cut = [false; MAX_PLY + 2];
        self.work.clear();
        self.early.fill([0; 64 * 64]);
        self.reduced = [0; MAX_PLY + 2];
        for v in self.takes.iter_mut().flatten() {
            *v /= 2;
        }
        for side in self.history.iter_mut() {
            for v in side.iter_mut().flatten() {
                *v /= 2;
            }
        }
    }
}

struct Ctx<'a> {
    w: &'a mut Worker,
    tt: &'a Tt,
    sig: &'a Signals,
    limits: Limits,
    stopped: bool,
}

struct Plans<'a> {
    one: &'a [i16; 6 * 64],
    two: Option<&'a [i16; 6 * 64]>,
    any: bool,
    more: [Option<&'a [i16; 6 * 64]>; 4],
}

impl Plans<'_> {
    fn score(&self, idx: usize) -> i32 {
        let near = i32::from(self.one[idx]) + self.two.map_or(0, |t| i32::from(t[idx]));
        if !self.any {
            return near;
        }
        near + self
            .more
            .iter()
            .flatten()
            .map(|t| i32::from(t[idx]) / 2)
            .sum::<i32>()
    }
}

/// Moves this close to the root have a memory of their own.
const EARLY: usize = 4;

/// How many moves back, besides the last two, a move is remembered to fit a plan.
fn long_plans(ply: usize) -> impl Iterator<Item = usize> {
    let which: &[usize] = match p::FOLLOW_LONG.get() {
        1 => &[2],
        2 => &[5],
        3 => &[2, 3, 5],
        _ => &[],
    };
    which.iter().copied().filter(move |&back| back <= ply)
}

/// Key for stored scores. Close to the fifty-move limit the same position is worth
/// something else, so each stretch of eight half moves gets its own entries.
fn table_key(b: &Board) -> u64 {
    let quiet = u64::from(b.halfmove_clock());
    if !p::HASH_FIFTY.on() {
        return b.hash();
    }
    let stretch = quiet.saturating_sub(30).div_ceil(8);
    b.hash() ^ stretch.wrapping_mul(0x9E37_79B9_7F4A_7C15)
}

fn mated_in(ply: usize) -> i32 {
    -MATE + ply as i32
}

fn to_tt(score: i32, ply: usize) -> i32 {
    if score >= MATE_BOUND {
        score + ply as i32
    } else if score <= -MATE_BOUND {
        score - ply as i32
    } else {
        score
    }
}

fn from_tt(score: i32, ply: usize) -> i32 {
    if score >= MATE_BOUND {
        score - ply as i32
    } else if score <= -MATE_BOUND {
        score + ply as i32
    } else {
        score
    }
}

/// Table places for the score correction: pawns, White's pieces, Black's pieces.
fn error_places(b: &Board) -> [usize; 3] {
    let mix = |h: u64, bits: BitBoard, salt: u64| {
        (h ^ bits.0.wrapping_mul(salt))
            .rotate_left(23)
            .wrapping_mul(0x9E37_79B9_7F4A_7C15)
    };
    let pawns = mix(
        mix(
            1,
            b.colored_pieces(Color::White, Piece::Pawn),
            0xD6E8_FEB8_6659_FD93,
        ),
        b.colored_pieces(Color::Black, Piece::Pawn),
        0xA076_1D64_78BD_642F,
    );
    let men = |c: Color| {
        [
            Piece::Knight,
            Piece::Bishop,
            Piece::Rook,
            Piece::Queen,
            Piece::King,
        ]
        .into_iter()
        .fold(2, |h, p| {
            mix(h, b.colored_pieces(c, p), 0xE703_7ED1_A0B4_28DB)
        })
    };
    [pawns, men(Color::White), men(Color::Black)].map(|h| (h >> 50) as usize)
}

fn pawn_place(b: &Board) -> usize {
    let [white, black] = [Color::White, Color::Black].map(|c| b.colored_pieces(c, Piece::Pawn).0);
    let h = (white.wrapping_mul(0xD6E8_FEB8_6659_FD93) ^ black.rotate_left(29))
        .wrapping_mul(0xA076_1D64_78BD_642F);
    (h >> 54) as usize
}

/// Every square this side attacks.
fn attacked(b: &Board, side: Color) -> BitBoard {
    let occupied = b.occupied();
    let mut all = BitBoard::EMPTY;
    for from in b.colors(side) {
        all |= match b.piece_on(from).unwrap() {
            Piece::Pawn => get_pawn_attacks(from, side),
            Piece::Knight => get_knight_moves(from),
            Piece::Bishop => get_bishop_moves(from, occupied),
            Piece::Rook => get_rook_moves(from, occupied),
            Piece::Queen => get_bishop_moves(from, occupied) | get_rook_moves(from, occupied),
            Piece::King => get_king_moves(from),
        };
    }
    all
}

fn is_capture(b: &Board, mv: Move) -> bool {
    b.colors(!b.side_to_move()).has(mv.to) || is_en_passant(b, mv)
}

fn bump(v: i32, bonus: i32) -> i32 {
    v + bonus - v * bonus.abs() / HISTORY_MAX
}

impl Ctx<'_> {
    /// The static score with what the search has learned about similar positions.
    /// Table place for the last two moves.
    fn move_place(&self, ply: usize) -> usize {
        let before = if ply > 0 { self.w.path[ply - 1] } else { 0 };
        (self.w.path[ply] * 31 + before * 1_009) % ERRORS
    }

    fn corrected(&self, b: &Board, ply: usize, mut raw: i32) -> i32 {
        if p::FADE.on() && raw.abs() < MATE_BOUND {
            raw = raw * (220 - i32::from(b.halfmove_clock()).min(100)) / 220;
        }
        if !p::CORRECTION.on() {
            return raw;
        }
        let tables = &self.w.errors[b.side_to_move() as usize];
        let mut sum: i32 = error_places(b).iter().zip(tables).map(|(&i, t)| t[i]).sum();
        if p::CORRECTION_MOVES.on() {
            sum += self.w.move_errors[b.side_to_move() as usize][self.move_place(ply)];
        }
        (raw + sum / (2 * ERROR_UNIT)).clamp(-MATE_BOUND + 1, MATE_BOUND - 1)
    }

    fn learn_error(&mut self, b: &Board, ply: usize, miss: i32, depth: i32) {
        let weight = (depth + 1).min(16);
        let miss = miss.clamp(-256, 256) * ERROR_UNIT;
        let tables = &mut self.w.errors[b.side_to_move() as usize];
        for (i, t) in error_places(b).into_iter().zip(tables) {
            let e = (t[i] * (256 - weight) + miss * weight) / 256;
            t[i] = e.clamp(-64 * ERROR_UNIT, 64 * ERROR_UNIT);
        }
        if p::CORRECTION_MOVES.on() {
            let place = self.move_place(ply);
            let t = &mut self.w.move_errors[b.side_to_move() as usize][place];
            let e = (*t * (256 - weight) + miss * weight) / 256;
            *t = e.clamp(-64 * ERROR_UNIT, 64 * ERROR_UNIT);
        }
    }

    fn take_index(b: &Board, piece: Piece, mv: Move) -> (usize, usize) {
        let us = b.side_to_move() as usize;
        let victim = b.piece_on(mv.to).unwrap_or(Piece::Pawn) as usize;
        ((us * 6 + piece as usize) * 64 + mv.to as usize, victim)
    }

    fn reward_take(&mut self, b: &Board, mv: Move, bonus: i32) {
        let (i, v) = Self::take_index(b, b.piece_on(mv.from).unwrap(), mv);
        let e = &mut self.w.takes[i][v];
        *e = bump(*e, bonus);
    }

    fn count_node(&mut self) {
        self.w.nodes += 1;
        if self.w.nodes & 1023 != 0 {
            return;
        }
        let total = self.sig.nodes.fetch_add(1024, Relaxed) + 1024;
        if self.sig.stop.load(Relaxed) {
            self.stopped = true;
            return;
        }
        if !self.w.main {
            return;
        }
        let out_of_nodes = self.limits.nodes.is_some_and(|n| total >= n);
        let out_of_time = self.limits.budget.is_some_and(|b| {
            !self.sig.pondering.load(Relaxed)
                && self
                    .sig
                    .elapsed()
                    .saturating_sub(self.sig.clock_from.load(Relaxed))
                    >= b.hard
        });
        if (out_of_nodes || out_of_time) && self.w.root_depth > 1 {
            self.stopped = true;
            self.sig.stop.store(true, Relaxed);
        }
    }

    fn is_repetition(&self, b: &Board, ply: usize) -> bool {
        let keys = &self.w.keys;
        let last = keys.len() - 1;
        let reach = (b.halfmove_clock() as usize).min(last);
        let mut seen = 0;
        let mut back = 4;
        while back <= reach {
            if keys[last - back] == keys[last] {
                // Once inside the search tree is enough; before it we need two, except
                // when clearly ahead: then going back even once is no progress.
                seen += 1;
                if back < ply || seen >= 2 || self.w.ahead {
                    return true;
                }
            }
            back += 2;
        }
        false
    }

    /// The memories of what fits our last moves. Fetched once for a position, not for each move.
    fn plans(&self, ply: usize) -> Plans<'_> {
        let at = |back: usize| &self.w.follow[self.w.path[ply - back]];
        let mut more = [None; 4];
        let wanted = (ply > 2 && p::FOLLOW_MORE.on()).then_some(3);
        for (slot, back) in more
            .iter_mut()
            .zip(wanted.into_iter().chain(long_plans(ply)))
        {
            *slot = Some(at(back));
        }
        Plans {
            one: at(0),
            two: (ply > 0).then(|| at(1)),
            any: more[0].is_some(),
            more,
        }
    }

    /// What this quiet move did at the same distance from the root.
    fn early_score(&self, ply: usize, mv: Move) -> i32 {
        let at = mv.from as usize * 64 + mv.to as usize;
        4 * i32::from(self.w.early[ply][at]) / (1 + ply as i32)
    }

    fn reward(&mut self, b: &Board, ply: usize, mv: Move, bonus: i32) {
        let us = b.side_to_move() as usize;
        let part = self.w.part(us, ply, mv);
        let h = &mut self.w.history[part][mv.from as usize][mv.to as usize];
        *h = bump(*h, bonus);
        let piece = b.piece_on(mv.from).unwrap() as usize;
        let idx = piece * 64 + mv.to as usize;
        let deep = ply > 2 && p::FOLLOW_MORE.on();
        let near = (0..=ply.min(1)).chain(deep.then_some(3));
        for back in near.chain(long_plans(ply)) {
            let prev = self.w.path[ply - back];
            let f = &mut self.w.follow[prev][idx];
            *f = bump(i32::from(*f), bonus) as i16;
        }
        if ply < EARLY && p::EARLY_HISTORY.on() {
            let f = &mut self.w.early[ply][mv.from as usize * 64 + mv.to as usize];
            *f = bump(i32::from(*f), bonus) as i16;
        }
        if p::HISTORY_PAWNS.on() {
            let f = &mut self.w.with_pawns[pawn_place(b)][us * 384 + idx];
            *f = bump(i32::from(*f), bonus) as i16;
        }
    }

    fn score_moves(&self, b: &Board, ply: usize, hash_move: Option<Move>, list: &mut Vec<Scored>) {
        let us = b.side_to_move() as usize;
        let pawns = p::HISTORY_PAWNS
            .on()
            .then(|| &self.w.with_pawns[pawn_place(b)]);
        let plans = self.plans(ply);
        let early = ply < EARLY && p::EARLY_HISTORY.on();
        b.generate_moves(|pm| {
            for mv in pm {
                let s = if Some(mv) == hash_move {
                    1 << 30
                } else if is_capture(b, mv) || mv.promotion == Some(Piece::Queen) {
                    let victim = b.piece_on(mv.to).map_or(100, value);
                    let mut gain = victim * 16 - value(pm.piece) / 16;
                    if p::CAPTURE_HISTORY.on() {
                        let (i, v) = Self::take_index(b, pm.piece, mv);
                        gain += self.w.takes[i][v] / 6;
                    }
                    if loses_material(b, mv) {
                        -(1 << 24) + gain
                    } else {
                        (1 << 24) + gain
                    }
                } else if mv.promotion == Some(Piece::Knight)
                    && p::KNIGHT_PROMOTION.get() > 1
                    && checks(b, mv)
                {
                    (1 << 24) - 1
                } else if mv.promotion.is_some() {
                    -(1 << 25)
                } else if self.w.killers[ply][0] == Some(mv) {
                    1 << 21
                } else if self.w.killers[ply][1] == Some(mv) {
                    (1 << 21) - 1
                } else {
                    self.w.history[self.w.part(us, ply, mv)][mv.from as usize][mv.to as usize]
                        + plans.score(pm.piece as usize * 64 + mv.to as usize)
                        + if early { self.early_score(ply, mv) } else { 0 }
                        + pawns.map_or(0, |t| {
                            i32::from(t[us * 384 + pm.piece as usize * 64 + mv.to as usize])
                        })
                };
                list.push((mv, s));
            }
            false
        });
    }

    fn quiesce(&mut self, b: &Board, mut alpha: i32, beta: i32, ply: usize) -> i32 {
        self.count_node();
        if self.stopped || insufficient_material(b) {
            return 0;
        }
        let in_check = !b.checkers().is_empty();
        if ply >= MAX_PLY {
            return if in_check {
                0
            } else {
                self.w.evaluate(b, &self.limits.style, ply)
            };
        }
        let entry = self.tt.probe(table_key(b));
        if let Some(e) = entry {
            let s = from_tt(e.score, ply);
            let usable = match e.bound {
                Bound::Exact => true,
                Bound::Lower => s >= beta,
                Bound::Upper => s <= alpha,
            };
            if usable && beta - alpha == 1 {
                return s;
            }
        }
        let mut best = -INF;
        let mut stand = -INF;
        let mut raw = -INF;
        if !in_check {
            raw = entry.map_or_else(|| self.w.evaluate(b, &self.limits.style, ply), |e| e.eval);
            stand = self.corrected(b, ply, raw);
            best = stand;
            if stand >= beta {
                return stand;
            }
            alpha = alpha.max(stand);
        }
        let us = b.side_to_move();
        let mut list = std::mem::take(&mut self.w.lists[ply]);
        list.clear();
        if in_check {
            self.score_moves(b, ply, entry.and_then(|e| e.mv), &mut list);
        } else {
            let enemy = b.colors(!us);
            let ep = b.en_passant().map_or(BitBoard::EMPTY, |f| {
                Square::new(f, Rank::Sixth.relative_to(us)).bitboard()
            });
            let last = Rank::Eighth.relative_to(us).bitboard();
            let stored = entry.and_then(|e| e.mv).filter(|_| p::QS_HASH.on());
            b.generate_moves(|mut pm| {
                pm.to &= if pm.piece == Piece::Pawn {
                    enemy | ep | last
                } else {
                    enemy
                };
                for mv in pm {
                    let knight = mv.promotion == Some(Piece::Knight)
                        && p::KNIGHT_PROMOTION.on()
                        && checks(b, mv);
                    if mv.promotion.is_some_and(|p| p != Piece::Queen) && !knight {
                        continue;
                    }
                    let mut victim = b.piece_on(mv.to).map_or(100, value);
                    if mv.promotion.is_some() {
                        victim += if knight { 220 } else { 850 };
                    }
                    let first = if Some(mv) == stored { 1 << 30 } else { 0 };
                    list.push((mv, victim * 16 - value(pm.piece) / 16 + first));
                }
                false
            });
        }
        let mut best_move = None;
        for i in 0..list.len() {
            let mv = pick(&mut list, i);
            if best > -MATE_BOUND {
                if !in_check {
                    let gain = b.piece_on(mv.to).map_or(100, value);
                    if mv.promotion.is_none() && stand + gain + p::DELTA.get() <= alpha {
                        best = best.max((stand + gain + p::DELTA.get()).min(alpha));
                        continue;
                    }
                }
                if loses_material(b, mv) {
                    continue;
                }
            }
            let mut child = b.clone();
            child.play_unchecked(mv);
            self.tt.prefetch(table_key(&child));
            self.w.path[ply + 1] = NO_PIECE;
            let score = -self.quiesce(&child, -beta, -alpha, ply + 1);
            if self.stopped {
                break;
            }
            if score > best {
                best = score;
                if score > alpha {
                    alpha = score;
                    best_move = Some(mv);
                    if score >= beta {
                        break;
                    }
                }
            }
        }
        let empty = list.is_empty();
        self.w.lists[ply] = list;
        if self.stopped {
            return 0;
        }
        if in_check && empty {
            return mated_in(ply);
        }
        let bound = if best >= beta {
            Bound::Lower
        } else {
            Bound::Upper
        };
        self.tt.store(
            table_key(b),
            Entry {
                mv: best_move,
                score: to_tt(best, ply),
                line: false,
                eval: if in_check { 0 } else { raw },
                depth: 0,
                bound,
            },
        );
        best
    }

    /// Alpha-beta. `ply` is the distance from the root position.
    fn search(&mut self, b: &Board, depth: i32, alpha: i32, beta: i32, ply: usize) -> i32 {
        self.w.pv[ply].clear();
        if ply > 0 {
            if insufficient_material(b) {
                return 0;
            }
            if self.is_repetition(b, ply) {
                return if ply.is_multiple_of(2) {
                    -self.w.dislike
                } else {
                    self.w.dislike
                };
            }
            if b.halfmove_clock() >= 100 {
                return if !b.checkers().is_empty() && !has_legal_move(b) {
                    mated_in(ply)
                } else {
                    0
                };
            }
            if self.w.tables
                && let Some(result) = tb::probe(b)
            {
                if result == 0 {
                    return 0;
                }
                // Won means at least this much: there may be a mate, which counts more. Only
                // where that could matter is it worth looking.
                let sure = result * (TABLE_WIN - ply as i32);
                if (result > 0 && sure >= beta) || (result < 0 && sure <= alpha) {
                    return sure;
                }
                let score = self.deeper(b, depth, alpha, beta, ply);
                return if result > 0 {
                    score.max(sure)
                } else {
                    score.min(sure)
                };
            }
        }
        self.deeper(b, depth, alpha, beta, ply)
    }

    /// The search itself, after everything that needs no search.
    fn deeper(
        &mut self,
        b: &Board,
        mut depth: i32,
        mut alpha: i32,
        mut beta: i32,
        ply: usize,
    ) -> i32 {
        let pv_node = beta - alpha > 1;
        let in_check = !b.checkers().is_empty();
        if ply > 0 {
            alpha = alpha.max(mated_in(ply));
            beta = beta.min(MATE - ply as i32 - 1);
            if alpha >= beta {
                return alpha;
            }
        }
        if depth <= 0 {
            return self.quiesce(b, alpha, beta, ply);
        }
        self.count_node();
        if self.stopped {
            return 0;
        }
        if ply >= MAX_PLY {
            return if in_check {
                0
            } else {
                self.w.evaluate(b, &self.limits.style, ply)
            };
        }

        if p::HISTORY_DANGER.on() {
            self.w.danger[ply] = attacked(b, !b.side_to_move());
        }
        self.w.refuted[ply + 1] = 0;
        let entry = self.tt.probe(table_key(b));
        let line = pv_node || entry.is_some_and(|e| e.line);
        let hash_move = entry.and_then(|e| e.mv).filter(|&m| b.is_legal(m));
        let excluded = self.w.excluded[ply];
        if let Some(e) = entry
            && !pv_node
            && ply > 0
            && excluded.is_none()
            && e.depth >= depth
            && b.halfmove_clock() < 90
        {
            let s = from_tt(e.score, ply);
            let usable = match e.bound {
                Bound::Exact => true,
                Bound::Lower => s >= beta,
                Bound::Upper => s <= alpha,
            };
            if usable {
                if p::HISTORY_BY_TABLE.on()
                    && s >= beta
                    && let Some(m) = hash_move
                    && !is_capture(b, m)
                    && m.promotion.is_none()
                {
                    self.reward(b, ply, m, (80 * depth).min(800));
                }
                return s;
            }
        }

        let raw_eval = if in_check {
            0
        } else {
            entry.map_or_else(|| self.w.evaluate(b, &self.limits.style, ply), |e| e.eval)
        };
        // While in check there is no static score; reuse the one from two plies ago.
        let before = if ply >= 2 {
            self.w.evals[ply - 2]
        } else {
            -INF
        };
        let own_eval = if in_check {
            0
        } else {
            self.corrected(b, ply, raw_eval)
        };
        self.w.evals[ply] = if in_check { before } else { own_eval };
        let improving = !in_check && own_eval > before;
        let hurried = std::mem::take(&mut self.w.reduced[ply]);
        if p::HINDSIGHT.on() && !in_check && ply > 0 && excluded.is_none() {
            // Both scores are from the view of the side to move: above zero, the last move was
            // a bad one for the opponent.
            let last = self.w.evals[ply - 1];
            if last.abs() < MATE_BOUND {
                let gain = last + own_eval;
                depth += i32::from(hurried >= 3 && gain < 0);
                depth -= i32::from(hurried >= 2 && depth >= 2 && gain > 170);
            }
        }
        if p::HISTORY_BY_SCORE.on()
            && !in_check
            && ply > 0
            && excluded.is_none()
            && self.w.evals[ply - 1].abs() < MATE_BOUND
            && let Some(m) = self.w.quiet_before[ply]
        {
            // Both scores are from the view of the side to move, so their sum is what the
            // opponent's quiet move lost.
            let bonus = (-6 * (self.w.evals[ply - 1] + own_eval)).clamp(-900, 900);
            let part = self.w.part(!b.side_to_move() as usize, ply - 1, m);
            let h = &mut self.w.history[part][m.from as usize][m.to as usize];
            *h = bump(*h, bonus);
        }
        let mut eval = own_eval;
        if let Some(e) = entry
            && !in_check
        {
            // A searched score is a better guess than the static one.
            let s = from_tt(e.score, ply);
            let better = match e.bound {
                Bound::Exact => true,
                Bound::Lower => s > eval,
                Bound::Upper => s < eval,
            };
            if better && s.abs() < MATE_BOUND {
                eval = s;
            }
        }
        let us = b.side_to_move();
        let pieces_left = has_non_pawn_material(b, us);
        let cut = self.w.cut[ply] && !pv_node;

        if !pv_node && !in_check && ply > 0 && excluded.is_none() && beta.abs() < MATE_BOUND {
            // Far above beta near the leaves: assume it holds.
            if depth <= 7 && eval - p::RFP_MARGIN.get() * (depth - i32::from(improving)) >= beta {
                return if p::RFP_HALF.on() && eval < MATE_BOUND {
                    i32::midpoint(eval, beta)
                } else {
                    eval
                };
            }
            if p::RAZOR.on() && depth <= 3 && eval + 230 * depth <= alpha {
                let score = self.quiesce(b, alpha, beta, ply);
                if self.stopped || score <= alpha {
                    return score;
                }
            }
            // Null move: if passing still beats beta, a real move will too.
            if depth >= 3
                && (cut || !p::NULL_CUT.on())
                && eval >= beta
                && own_eval >= beta - 20 * depth
                && pieces_left
                && self.w.path[ply] != NO_PIECE
                && let Some(mut child) = b.null_move()
            {
                let r = p::NULL_BASE.get() + depth / 4 + ((eval - beta) / 200).min(3);
                child.set_halfmove_clock(0);
                self.w.path[ply + 1] = NO_PIECE;
                self.w.cut[ply + 1] = !cut;
                self.w.quiet_before[ply + 1] = None;
                self.w.keys.push(child.hash());
                let score = -self.search(&child, depth - 1 - r, -beta, -beta + 1, ply + 1);
                self.w.keys.pop();
                if self.stopped {
                    return 0;
                }
                if score >= beta {
                    return if score >= MATE_BOUND { beta } else { score };
                }
            }
            let bar = beta + 170;
            if p::PROBCUT.on()
                && depth >= 5
                && !entry.is_some_and(|e| e.depth >= depth - 3 && from_tt(e.score, ply) < bar)
                && let Some(score) =
                    self.try_captures(b, depth, bar, (own_eval, raw_eval), ply, hash_move)
            {
                return score;
            }
            if self.stopped {
                return 0;
            }
        }
        if depth >= 4 && hash_move.is_none() {
            depth -= 1; // no idea where to look: find a hash move first
        }

        let mut list = std::mem::take(&mut self.w.lists[ply]);
        list.clear();
        self.score_moves(b, ply, hash_move, &mut list);
        if ply == 0 && !self.w.only.is_empty() {
            list.retain(|(m, _)| self.w.only.contains(m));
        }
        if list.is_empty() {
            self.w.lists[ply] = list;
            return if in_check { mated_in(ply) } else { 0 };
        }
        let mut tried = std::mem::take(&mut self.w.tried[ply]);
        tried.clear();
        self.w.killers[ply + 1] = [None; 2];

        let start_alpha = alpha;
        let full_depth = depth;
        let careful = p::KING_CARE.on() && !in_check && king_pressed(b, us);
        let mut best = -INF;
        let mut best_move = None;
        let mut searched = 0;
        let best_takes = hash_move.is_some_and(|m| is_capture(b, m));
        for i in 0..list.len() {
            let mv = pick(&mut list, i);
            let order = list[i].1;
            let before = self.w.nodes;
            if Some(mv) == excluded {
                continue;
            }
            let piece = b.piece_on(mv.from).unwrap();
            let quiet = !is_capture(b, mv) && mv.promotion.is_none();
            let gives_check = checks(b, mv);

            if ply > 0 && best > -MATE_BOUND && pieces_left {
                if quiet && !in_check && !gives_check && !careful {
                    let enough = (3 + depth * depth) / if improving { 1 } else { 2 };
                    if depth <= 8 && tried.len() as i32 >= enough {
                        continue;
                    }
                    let real = if p::PRUNE_BY_REAL_DEPTH.on() {
                        let r = reductions()[depth.min(63) as usize][searched.min(63)];
                        (depth - r + i32::from(improving)).clamp(1, depth)
                    } else {
                        depth
                    };
                    if real <= 7
                        && eval + p::FUTILITY_BASE.get() + p::FUTILITY_STEP.get() * real <= alpha
                    {
                        continue;
                    }
                    if p::HISTORY_PRUNING.on()
                        && depth <= 5
                        && order < (1 << 21) - 1
                        && order < -p::HISTORY_STEP.get() * depth
                    {
                        continue;
                    }
                }
                let floor = if quiet {
                    -p::SEE_QUIET.get() * depth
                } else {
                    -p::SEE_CAPTURE.get() * depth
                };
                if depth <= 8 && order < (1 << 21) - 1 && see(b, mv) < floor {
                    continue;
                }
            }

            let mut child = b.clone();
            child.play_unchecked(mv);
            debug_assert_eq!(gives_check, !child.checkers().is_empty());
            self.tt.prefetch(table_key(&child));

            let room = (ply as i32) < 2 * self.w.root_depth;
            let mut extend =
                i32::from(gives_check && room && p::CHECK_EXTENSION.on() && !loses_material(b, mv));
            if p::SINGULAR.on()
                && ply > 0
                && room
                && depth >= p::SINGULAR_FROM.get()
                && Some(mv) == hash_move
                && excluded.is_none()
                && let Some(e) = entry
                && e.depth >= depth - 3
                && e.bound != Bound::Upper
                && e.score.abs() < MATE_BOUND
            {
                // Search the other moves shallowly: if none comes close to the hash move, it
                // is the only good one and deserves a deeper look.
                let known = from_tt(e.score, ply);
                let bar = known - 2 * depth;
                self.w.excluded[ply] = Some(mv);
                let others = self.search(b, (depth - 1) / 2, bar - 1, bar, ply);
                self.w.excluded[ply] = None;
                if self.stopped {
                    break;
                }
                if others < bar {
                    extend = 1 + i32::from(!pv_node && others < bar - 24);
                    extend += i32::from(p::TRIPLE.on() && !pv_node && quiet && others < bar - 100);
                } else if bar >= beta && !pv_node {
                    // Several moves beat beta: no need to look further.
                    self.w.lists[ply] = list;
                    self.w.tried[ply] = tried;
                    return bar;
                } else if known >= beta {
                    extend = -1;
                }
            }
            if p::TRADE_EXTENSION.on()
                && extend < 1
                && room
                && !quiet
                && !has_non_pawn_material(&child, us)
                && !has_non_pawn_material(&child, !us)
            {
                extend = 1;
            }
            let next = depth - 1 + extend;
            self.w.path[ply + 1] = (us as usize * 6 + piece as usize) * 64 + mv.to as usize;
            self.w.quiet_before[ply + 1] = quiet.then_some(mv);
            self.w.keys.push(repetition_key(&child));

            let mut score;
            if searched == 0 {
                self.w.cut[ply + 1] = !pv_node && !cut;
                score = -self.search(&child, next, -beta, -alpha, ply + 1);
            } else {
                let mut r = 0;
                if depth >= 3
                    && searched >= 2 + usize::from(pv_node)
                    && (quiet || order < 0 || p::LMR_CAPTURES.on())
                {
                    r = reductions()[depth.min(63) as usize][searched.min(63)];
                    r -= i32::from(pv_node) + i32::from(gives_check) + i32::from(in_check);
                    r += i32::from(!improving) - i32::from(careful);
                    r += i32::from(cut) * p::LMR_CUT.get();
                    r -= i32::from(!quiet && order >= 0);
                    r += i32::from(quiet && best_takes && p::LMR_TAKE.on());
                    r -= i32::from(line && !pv_node && p::KEEP_LINE.on());
                    r += i32::from(p::REFUTED.on() && self.w.refuted[ply + 1] > 3);
                    if quiet {
                        r -= (order.min(1 << 20) / p::LMR_HISTORY.get()).clamp(-2, 2);
                    }
                    r = r.clamp(0, (next - 1).max(0));
                }
                self.w.cut[ply + 1] = true;
                self.w.reduced[ply + 1] = r;
                score = -self.search(&child, next - r, -alpha - 1, -alpha, ply + 1);
                self.w.reduced[ply + 1] = 0;
                if score > alpha && r > 0 {
                    self.w.cut[ply + 1] = !cut;
                    // Much better than expected deserves more depth, barely better less.
                    let mut again = next;
                    if p::RESEARCH_DEPTH.on() {
                        again += i32::from(score > best + 60) - i32::from(score < best + 8);
                    }
                    if again > next - r {
                        score = -self.search(&child, again, -alpha - 1, -alpha, ply + 1);
                    }
                }
                if score > alpha && score < beta {
                    score = -self.search(&child, next, -beta, -alpha, ply + 1);
                }
            }
            self.w.keys.pop();
            if ply == 0 {
                let spent = self.w.nodes - before;
                match self.w.work.iter_mut().find(|(m, _)| *m == mv) {
                    Some((_, n)) => *n += spent,
                    None => self.w.work.push((mv, spent)),
                }
            }
            if self.stopped {
                break;
            }
            searched += 1;
            if score > best {
                best = score;
                if score > alpha {
                    alpha = score;
                    best_move = Some(mv);
                    let (head, tail) = self.w.pv.split_at_mut(ply + 1);
                    head[ply].clear();
                    head[ply].push(mv);
                    head[ply].extend_from_slice(&tail[0]);
                    if score >= beta {
                        self.w.refuted[ply] += 1;
                        if quiet {
                            let bonus = (170 * depth - 100).min(1_700);
                            self.reward(b, ply, mv, bonus);
                            for &t in &tried {
                                self.reward(b, ply, t, -bonus);
                            }
                            let k = &mut self.w.killers[ply];
                            if k[0] != Some(mv) {
                                k[1] = k[0];
                                k[0] = Some(mv);
                            }
                        }
                        if p::CAPTURE_HISTORY.on() {
                            let bonus = (170 * depth - 100).min(1_700);
                            if !quiet {
                                self.reward_take(b, mv, bonus);
                            }
                            for &(t, _) in &list[..i] {
                                if is_capture(b, t) {
                                    self.reward_take(b, t, -bonus);
                                }
                            }
                        }
                        break;
                    }
                    if p::LESS_AFTER_BEST.on() && ply > 0 && (3..12).contains(&depth) {
                        depth -= 1;
                    }
                }
            }
            if quiet {
                tried.push(mv);
            }
        }
        self.w.lists[ply] = list;
        self.w.tried[ply] = tried;
        if self.stopped {
            return 0;
        }
        if excluded.is_some() {
            return if best == -INF { alpha } else { best };
        }
        let bound = if best >= beta {
            Bound::Lower
        } else if best > start_alpha {
            Bound::Exact
        } else {
            Bound::Upper
        };
        // Learn how far the static score was off, when the search result says so clearly.
        if p::CORRECTION.on()
            && !in_check
            && best.abs() < MATE_BOUND
            && best_move.is_none_or(|m| !is_capture(b, m) && m.promotion.is_none())
            && !(bound == Bound::Lower && best <= own_eval)
            && !(bound == Bound::Upper && best >= own_eval)
        {
            self.learn_error(b, ply, best - raw_eval, depth);
        }
        self.tt.store(
            table_key(b),
            Entry {
                mv: best_move.or(hash_move),
                score: to_tt(best, ply),
                eval: raw_eval,
                depth: full_depth,
                bound,
                line,
            },
        );
        best
    }

    /// Looks for a capture that stays above `bar`, first in the capture search and then with
    /// four plies less. Then the full search would very likely end above beta too.
    fn try_captures(
        &mut self,
        b: &Board,
        depth: i32,
        bar: i32,
        (own_eval, raw_eval): (i32, i32),
        ply: usize,
        hash_move: Option<Move>,
    ) -> Option<i32> {
        let mut list = std::mem::take(&mut self.w.lists[ply]);
        list.clear();
        self.score_moves(b, ply, hash_move, &mut list);
        list.retain(|&(m, s)| s >= 1 << 23 && (is_capture(b, m) || m.promotion.is_some()));
        let us = b.side_to_move() as usize;
        let mut found = None;
        for i in 0..list.len() {
            let mv = pick(&mut list, i);
            if see(b, mv) < bar - own_eval {
                continue;
            }
            let mut child = b.clone();
            child.play_unchecked(mv);
            let piece = b.piece_on(mv.from).unwrap() as usize;
            self.w.path[ply + 1] = (us * 6 + piece) * 64 + mv.to as usize;
            self.w.cut[ply + 1] = false;
            self.w.quiet_before[ply + 1] = None;
            self.w.keys.push(repetition_key(&child));
            let mut score = -self.quiesce(&child, -bar, -bar + 1, ply + 1);
            if score >= bar && !self.stopped {
                // The capture search above has changed the path.
                self.w.path[ply + 1] = (us * 6 + piece) * 64 + mv.to as usize;
                score = -self.search(&child, depth - 4, -bar, -bar + 1, ply + 1);
            }
            self.w.keys.pop();
            if self.stopped {
                break;
            }
            if score >= bar {
                found = Some((mv, score));
                break;
            }
        }
        self.w.lists[ply] = list;
        let (mv, score) = found?;
        let entry = Entry {
            mv: Some(mv),
            score: to_tt(score, ply),
            line: false,
            eval: raw_eval,
            depth: depth - 3,
            bound: Bound::Lower,
        };
        self.tt.store(table_key(b), entry);
        Some(score)
    }

    /// One full iteration with a narrow window that widens when it is missed.
    fn aspirate(&mut self, b: &Board, depth: i32, guess: i32) -> i32 {
        let mut delta = p::ASPIRATION.get();
        let (mut alpha, mut beta) = (-INF, INF);
        if depth >= 5 && guess.abs() < MATE_BOUND {
            alpha = guess - delta;
            beta = guess + delta;
        }
        loop {
            let score = self.search(b, depth, alpha, beta, 0);
            if self.stopped {
                return score;
            }
            delta *= 3;
            if score <= alpha && alpha > -INF {
                beta = i32::midpoint(alpha, beta);
                alpha = if delta > 800 {
                    -INF
                } else {
                    (score - delta).max(-INF)
                };
            } else if score >= beta && beta < INF {
                beta = if delta > 800 {
                    INF
                } else {
                    (score + delta).min(INF)
                };
            } else {
                return score;
            }
        }
    }
}

/// A queen-first move the search accepted in place of the best move.
struct Preferred {
    mv: Move,
    score: i32,
    line: Vec<Move>,
}

impl Ctx<'_> {
    /// Looks for a queen-first move that scores within the margin of `best`.
    /// Candidates get the same depth as the best move, so a queen that would be
    /// trapped or lost is rejected here.
    fn prefer(
        &mut self,
        b: &Board,
        depth: i32,
        best: Move,
        score: i32,
        last: Option<Move>,
    ) -> Option<Preferred> {
        let margin = self.limits.style.margin * self.limits.style.level / 100;
        if depth < 4 || score.abs() >= MATE_BOUND {
            return None;
        }
        for mut group in root_groups(b, &self.limits.style) {
            if group.contains(&best) {
                return None;
            }
            group.sort_by_key(|&m| Some(m) != last);
            let mut alpha = score - margin - 1;
            let beta = score + 60;
            let mut found = None;
            for mv in group {
                let mut child = b.clone();
                child.play_unchecked(mv);
                let piece = b.piece_on(mv.from).unwrap() as usize;
                self.w.path[1] = (b.side_to_move() as usize * 6 + piece) * 64 + mv.to as usize;
                self.w.keys.push(repetition_key(&child));
                let s = -self.search(&child, depth - 1, -beta, -alpha, 1);
                self.w.keys.pop();
                if self.stopped {
                    return found;
                }
                if s > alpha {
                    alpha = s;
                    let mut line = vec![mv];
                    line.extend_from_slice(&self.w.pv[1]);
                    found = Some(Preferred { mv, score: s, line });
                    if s >= beta {
                        break;
                    }
                }
            }
            if found.is_some() {
                return found;
            }
        }
        None
    }
}

/// An early draw in a level position: the score at most this far from zero, and at least so many
/// pieces besides kings and pawns.
const LEVEL: i32 = 60;
const MANY: u32 = 6;

/// We look for traps only when this much worse, but not when the game is as good as lost.
const WORSE: std::ops::RangeInclusive<i32> = -600..=-120;
/// How far the replies are compared; more is just "only one good answer".
const HARDEST: i32 = 300;

impl Ctx<'_> {
    /// When clearly worse: another move, nearly as good as `best`, after which fewer replies are
    /// good. Never a move that the search finds more than a little worse.
    fn trap(&mut self, b: &Board, depth: i32, best: Move, score: i32) -> Option<Preferred> {
        if depth < 8 || !WORSE.contains(&score) {
            return None;
        }
        let floor = score - p::TRAP_GIVE.get();
        let mut most = self.hardness(b, best, depth - 4)? + p::TRAP_HARDER.get();
        let mut moves = Vec::new();
        b.generate_moves(|m| {
            moves.extend(m);
            false
        });
        let mut found = None;
        for mv in moves {
            if mv == best || (!self.w.only.is_empty() && !self.w.only.contains(&mv)) {
                continue;
            }
            let s = -self.after(b, mv, depth - 1, -floor, 1 - floor)?;
            if s < floor {
                continue;
            }
            let mut line = vec![mv];
            line.extend_from_slice(&self.w.pv[1]);
            let hard = self.hardness(b, mv, depth - 4)?;
            if hard > most {
                most = hard;
                found = Some(Preferred { mv, score: s, line });
            }
        }
        found
    }

    /// The owner's idea: when the search says "draw", many moves are equal to it, and some of them
    /// give a pawn away for nothing. Rather one that leaves us more on the board and the opponent
    /// more to do. Only the search decides whether it still draws.
    fn keep(&mut self, b: &Board, depth: i32, best: Move, score: i32) -> Option<Preferred> {
        if depth < 10 || score != 0 && score != -self.w.dislike {
            return None;
        }
        let least = self.on_board(b, best)? + p::DRAW_KEEP.get();
        let mut moves = Vec::new();
        b.generate_moves(|m| {
            moves.extend(m);
            false
        });
        let mut better = Vec::new();
        for mv in moves {
            if mv == best || (!self.w.only.is_empty() && !self.w.only.contains(&mv)) {
                continue;
            }
            let value = self.on_board(b, mv)?;
            if value >= least {
                better.push((value, mv));
            }
        }
        better.sort_by_key(|x| std::cmp::Reverse(x.0));
        for (_, mv) in better.into_iter().take(4) {
            if -self.after(b, mv, depth - 1, -score, 1 - score)? >= score {
                let mut line = vec![mv];
                line.extend_from_slice(&self.w.pv[1]);
                return Some(Preferred { mv, score, line });
            }
        }
        None
    }

    /// What the position after `mv` looks like for us once the captures are over.
    fn on_board(&mut self, b: &Board, mv: Move) -> Option<i32> {
        let mut child = b.clone();
        child.play_unchecked(mv);
        self.w.keys.push(repetition_key(&child));
        let s = -self.quiesce(&child, -INF, INF, 1);
        self.w.keys.pop();
        (!self.stopped).then_some(s)
    }

    /// The score of the position after `mv`, for the opponent. None when the time is over.
    fn after(&mut self, b: &Board, mv: Move, depth: i32, alpha: i32, beta: i32) -> Option<i32> {
        let mut child = b.clone();
        child.play_unchecked(mv);
        let piece = b.piece_on(mv.from).unwrap() as usize;
        self.w.path[1] = (b.side_to_move() as usize * 6 + piece) * 64 + mv.to as usize;
        self.w.keys.push(repetition_key(&child));
        let s = self.search(&child, depth, alpha, beta, 1);
        self.w.keys.pop();
        (!self.stopped).then_some(s)
    }

    /// How much worse the opponent's second best reply to `mv` is than the best one. Nothing if
    /// the reply finds itself: the only legal move, or simply taking back.
    fn hardness(&mut self, b: &Board, mv: Move, depth: i32) -> Option<i32> {
        let first = self.after(b, mv, depth, -INF, INF)?;
        let Some(&reply) = self.w.pv[1].first() else {
            return Some(0);
        };
        let mut child = b.clone();
        child.play_unchecked(mv);
        let mut replies = 0;
        child.generate_moves(|m| {
            replies += m.len();
            false
        });
        if replies < 2 || (reply.to == mv.to && is_capture(&child, reply)) {
            return Some(0);
        }
        self.w.excluded[1] = Some(reply);
        let second = self.after(b, mv, depth, first - HARDEST, first);
        self.w.excluded[1] = None;
        Some((first - second?).clamp(0, HARDEST))
    }
}

/// Whether a legal move gives check, without playing it.
fn checks(b: &Board, mv: Move) -> bool {
    let us = b.side_to_move();
    let king = b.king(!us);
    let piece = b.piece_on(mv.from).unwrap();
    let special = mv.promotion.is_some()
        || b.colors(us).has(mv.to) // castling
        || (piece == Piece::Pawn && mv.from.file() != mv.to.file() && b.piece_on(mv.to).is_none());
    if special {
        let mut child = b.clone();
        child.play_unchecked(mv);
        return !child.checkers().is_empty();
    }
    let occupied = (b.occupied() ^ mv.from.bitboard()) | mv.to.bitboard();
    let direct = match piece {
        Piece::Pawn => get_pawn_attacks(king, !us),
        Piece::Knight => get_knight_moves(king),
        Piece::Bishop => get_bishop_moves(king, occupied),
        Piece::Rook => get_rook_moves(king, occupied),
        Piece::Queen => get_bishop_moves(king, occupied) | get_rook_moves(king, occupied),
        Piece::King => BitBoard::EMPTY,
    };
    if direct.has(mv.to) {
        return true;
    }
    // A piece behind the moving one may now look at the king.
    let ours = b.colors(us) ^ mv.from.bitboard();
    let queens = b.pieces(Piece::Queen);
    let straight = ours & (b.pieces(Piece::Rook) | queens);
    let slanted = ours & (b.pieces(Piece::Bishop) | queens);
    (get_rook_rays(king).has(mv.from) && !(get_rook_moves(king, occupied) & straight).is_empty())
        || (get_bishop_rays(king).has(mv.from)
            && !(get_bishop_moves(king, occupied) & slanted).is_empty())
}

/// Swaps the best remaining move into position `i` and returns it.
fn pick(list: &mut [Scored], i: usize) -> Move {
    // Two simple passes, because the processor does each on many moves at once.
    let best = list[i..].iter().fold(i32::MIN, |a, x| a.max(x.1));
    let top = i + list[i..].iter().position(|x| x.1 == best).unwrap_or(0);
    list.swap(i, top);
    list[i].0
}

pub fn score_text(score: i32) -> String {
    if score >= MATE_BOUND {
        format!("mate {}", (MATE - score + 1) / 2)
    } else if score <= -MATE_BOUND {
        format!("mate -{}", (MATE + score + 1) / 2)
    } else {
        format!("cp {score}")
    }
}

fn line_text(b: &Board, line: &[Move]) -> String {
    let mut b = b.clone();
    let mut out = String::new();
    for &mv in line {
        out.push_str(&format!(" {}", display_uci_move(&b, mv)));
        b.play_unchecked(mv);
    }
    out
}

fn report(b: &Board, r: &SearchResult, line: &[Move], own: u64, tt: &Tt, sig: &Signals) {
    let ms = sig.elapsed();
    let nodes = sig.nodes.load(Relaxed).max(own);
    println!(
        "info depth {} score {} nodes {nodes} nps {} hashfull {} time {ms} pv{}",
        r.depth,
        score_text(r.score),
        nodes * 1000 / ms.max(1),
        tt.hashfull(),
        line_text(b, line)
    );
}

/// The reply we expect, for pondering.
fn expected_reply(b: &Board, best: Move, line: &[Move], tt: &Tt) -> Option<Move> {
    let mut after = b.clone();
    after.play_unchecked(best);
    let from_line = (line.first() == Some(&best))
        .then(|| line.get(1).copied())
        .flatten();
    from_line
        .or_else(|| tt.probe(table_key(&after)).and_then(|e| e.mv))
        .filter(|&m| after.is_legal(m))
}

/// Searches `board`. `history` holds repetition keys of earlier game positions,
/// oldest first, not including `board` itself. One thread runs per worker.
pub fn go(
    board: &Board,
    history: &[u64],
    workers: &mut [Worker],
    tt: &Tt,
    sig: &Signals,
    limits: Limits,
    print: bool,
) -> SearchResult {
    tt.new_search();
    let exact = tb::root(board);
    for (i, w) in workers.iter_mut().enumerate() {
        w.age();
        w.main = i == 0;
        w.ahead = false;
        w.dislike = 0;
        let second = nnue::used_as(Role::Second).filter(|_| i % 2 == 1);
        let with_memory = |n| (n, Box::new(Accumulator::new(n)));
        w.net = nnue::current().map(|n| with_memory(second.unwrap_or(n)));
        let most = limits.endgame_pieces;
        w.endgame = nnue::used_as(Role::Endgame)
            .filter(|_| w.net.is_some() && most > 0)
            .map(with_memory)
            .map(|(n, a)| (n, a, most));
        w.nodes = 0;
        w.tables = tb::most() > 0 && exact.is_none();
        w.only.clear();
        // Drawn or won: only moves that keep it. The search picks the hardest for the opponent,
        // or finds the mate.
        w.only
            .extend(exact.iter().filter(|x| x.result >= 0).flat_map(|x| &x.keep));
        w.keys.clear();
        w.keys.extend_from_slice(history);
        w.keys.push(repetition_key(board));
        w.path = [NO_PIECE; MAX_PLY + 2];
        // The root may pass too: only positions right after a null move may not.
        w.path[0] = 0;
    }
    let (first, helpers) = workers.split_first_mut().expect("at least one worker");
    std::thread::scope(|scope| {
        for (i, w) in helpers.iter_mut().enumerate() {
            std::thread::Builder::new()
                .stack_size(16 << 20)
                .spawn_scoped(scope, move || {
                    let mut c = Ctx {
                        w,
                        tt,
                        sig,
                        limits,
                        stopped: false,
                    };
                    let mut score = 0;
                    for depth in 1 + (i as i32 & 1)..MAX_PLY as i32 {
                        c.w.root_depth = depth;
                        score = c.aspirate(board, depth, score);
                        if c.stopped {
                            break;
                        }
                    }
                })
                .expect("cannot start search thread");
        }
        // Won or lost for certain. The tables know a move that makes progress; one that brings
        // back a position of this game does not.
        let sure = exact.as_ref().filter(|x| x.result != 0).map(|x| {
            let new = |m: &&Move| {
                let mut after = board.clone();
                after.play_unchecked(**m);
                !history.contains(&repetition_key(&after))
            };
            let mv = if x.result > 0 {
                x.keep.iter().find(new).copied()
            } else {
                None
            };
            (mv.unwrap_or(x.best), x.result * TABLE_WIN)
        });
        let result = lead(board, first, tt, sig, limits, print, sure);
        sig.stop.store(true, Relaxed);
        result
    })
}

fn lead(
    board: &Board,
    w: &mut Worker,
    tt: &Tt,
    sig: &Signals,
    limits: Limits,
    print: bool,
    sure: Option<(Move, i32)>,
) -> SearchResult {
    let mut legal = Vec::new();
    board.generate_moves(|m| {
        legal.extend(m);
        false
    });
    let mut out = SearchResult {
        best: legal.first().copied(),
        ponder: None,
        score: 0,
        depth: 0,
        nodes: 0,
    };
    let mut c = Ctx {
        w,
        tt,
        sig,
        limits,
        stopped: false,
    };
    let mut line: Vec<Move> = Vec::new();
    let mut steady = 0;
    // The search's own favourite and score; `out` may hold a queen-first move instead.
    let mut leader = out.best;
    let mut guess = 0;
    let mut preferred: Option<Move> = None;
    let max_depth = limits
        .depth
        .unwrap_or(MAX_PLY as i32 - 1)
        .clamp(1, MAX_PLY as i32 - 1);
    let forced = legal.len() == 1;
    if !c.w.only.is_empty() {
        legal.clone_from(&c.w.only);
        out.best = legal.first().copied();
        leader = out.best;
    }
    if let Some((mv, score)) = sure {
        // This is the answer unless the search proves a mate, see below.
        out.best = Some(mv);
        out.score = score;
        line.push(mv);
    }
    if !legal.is_empty() {
        for depth in 1..=max_depth {
            c.w.root_depth = depth;
            let score = c.aspirate(board, depth, guess);
            // An unfinished iteration is still useful if it settled on a move.
            if c.w.pv[0].is_empty() {
                break;
            }
            if c.stopped {
                if sure.is_none() && depth > 1 && leader != Some(c.w.pv[0][0]) {
                    out.best = Some(c.w.pv[0][0]);
                    line.clone_from(&c.w.pv[0]);
                    if print {
                        report(board, &out, &line, c.w.nodes, tt, sig);
                    }
                }
                break;
            }
            let choice = c.w.pv[0][0];
            steady = if leader == Some(choice) {
                steady + 1
            } else {
                0
            };
            let dropped = depth > 5 && score < guess - 30;
            leader = Some(choice);
            let fall = guess - score;
            guess = score;
            c.w.ahead = p::NO_GOING_BACK.on() && score >= AHEAD;
            let pieces = board.occupied() - board.pieces(Piece::Pawn) - board.pieces(Piece::King);
            c.w.dislike = if score.abs() <= LEVEL && pieces.len() >= MANY {
                p::DRAW_DISLIKE.get()
            } else {
                0
            };
            out.depth = depth;
            // Where the tables know the result, only a proven mate is better than their move.
            if sure.is_none_or(|(_, s)| score.abs() >= MATE_BOUND && (score > 0) == (s > 0)) {
                out.best = Some(choice);
                out.score = score;
                line.clone_from(&c.w.pv[0]);
            }
            if limits.style.level > 0 && sure.is_none() {
                match c.prefer(board, depth, choice, score, preferred) {
                    Some(p) => {
                        out.best = Some(p.mv);
                        out.score = p.score;
                        preferred = Some(p.mv);
                        line = p.line;
                    }
                    // Out of time before the last choice could be checked again.
                    None if c.stopped && preferred.is_some() && !dropped => {
                        out.best = preferred;
                        line = preferred.into_iter().collect();
                    }
                    None => preferred = None,
                }
            }
            if p::TRAP.on()
                && limits.style.level == 0
                && sure.is_none()
                && let Some(t) = c.trap(board, depth, choice, score)
            {
                out.best = Some(t.mv);
                out.score = t.score;
                line = t.line;
            }
            if p::DRAW_KEEP.on()
                && limits.style.level == 0
                && sure.is_none()
                && let Some(k) = c.keep(board, depth, choice, score)
            {
                out.best = Some(k.mv);
                line = k.line;
            }
            let ms = sig.elapsed();
            if print {
                report(board, &out, &line, c.w.nodes, tt, sig);
            }
            if c.stopped {
                break;
            }
            if limits.infinite || sig.pondering.load(Relaxed) {
                continue;
            }
            if let Some(b) = limits.budget {
                let mate_found = score.abs() >= MATE_BOUND && depth > 2 * (MATE - score.abs());
                if forced || mate_found || (legal.len() == 1 && sure.is_none()) {
                    break;
                }
                // The game is decided and a good move is known: no need to use much time.
                if sure.is_some() && ms >= SURE_MS {
                    break;
                }
                // Settled moves get less time, falling scores get more.
                let percent = if !p::CLOCK_PLAN.on() {
                    if dropped {
                        150
                    } else {
                        [120, 100, 85, 70, 60][steady.min(4)]
                    }
                } else if dropped {
                    (130 + fall.clamp(0, 120)) as u64
                } else {
                    [150, 120, 100, 80, 65, 50][steady.min(5)]
                };
                let percent = if p::CLOCK_BY_WORK.on() && depth > 6 {
                    let all: u64 = c.w.work.iter().map(|x| x.1).sum();
                    let own = c.w.work.iter().find(|x| x.0 == choice).map_or(0, |x| x.1);
                    percent * (150 - 100 * own / all.max(1)) * 13 / 1000
                } else {
                    percent
                };
                if ms >= b.soft * percent / 100 {
                    break;
                }
            }
            if limits.nodes.is_some_and(|n| c.w.nodes >= n) {
                break;
            }
        }
    }
    // UCI: never answer a ponder or infinite search before being told to.
    while (limits.infinite || sig.pondering.load(Relaxed)) && !sig.stop.load(Relaxed) {
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
    out.ponder = out.best.and_then(|m| expected_reply(board, m, &line, tt));
    out.nodes = sig.nodes.load(Relaxed).max(c.w.nodes);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_check_is_seen_without_playing_the_move() {
        let starts = [
            "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
            "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
            "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
            "4k3/8/8/3pP3/8/8/8/K3R2B w - d6 0 1",
            "5k2/8/8/8/8/8/8/4K2R w K - 0 1",
        ];
        let (mut x, mut seen, mut found) = (3u32, 0, 0);
        for round in 0..400 {
            let mut b: Board = starts[round % starts.len()].parse().unwrap();
            for _ in 0..60 {
                let mut moves = Vec::new();
                b.generate_moves(|m| {
                    moves.extend(m);
                    false
                });
                if moves.is_empty() {
                    break;
                }
                for &mv in &moves {
                    let mut child = b.clone();
                    child.play_unchecked(mv);
                    let real = !child.checkers().is_empty();
                    assert_eq!(checks(&b, mv), real, "{b} {mv}");
                    seen += 1;
                    found += u32::from(real);
                }
                x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                b.play_unchecked(moves[(x >> 16) as usize % moves.len()]);
            }
        }
        assert!(seen > 100_000 && found > 2_000, "{seen} {found}");
    }
}
