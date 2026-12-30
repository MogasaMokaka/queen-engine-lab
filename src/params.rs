//! Numbers and switches that tests and automatic tuning may change through UCI options
//! named "P Something". A switch at 0 means the change is not (yet) proven.

use std::sync::atomic::{AtomicI32, Ordering::Relaxed};

pub struct Param {
    pub name: &'static str,
    pub value: AtomicI32,
    pub min: i32,
    pub max: i32,
}

impl Param {
    #[inline]
    pub fn get(&self) -> i32 {
        self.value.load(Relaxed)
    }

    #[inline]
    pub fn on(&self) -> bool {
        self.get() != 0
    }
}

macro_rules! params {
    ($($id:ident = $value:literal in $min:literal .. $max:literal;)*) => {
        $(pub static $id: Param = Param {
            name: stringify!($id),
            value: AtomicI32::new($value),
            min: $min,
            max: $max,
        };)*
        pub static ALL: &[&Param] = &[$(&$id),*];
    };
}

params! {
    // Clock: plan over the whole game instead of a fixed share.
    CLOCK_PLAN = 1 in 0..1;
    // Moves for which the delay is kept in reserve, and the least number kept later on.
    CLOCK_RESERVE = 180 in 60..240;
    CLOCK_LEAST = 80 in 30..120;
    // That least number is at most this many twentieths of the reserve.
    CLOCK_FLOOR = 9 in 5..18;
    // One move gets one part in so many of the free time.
    CLOCK_SHARE = 26 in 12..40;
    // Without an increment: the reserve follows the pieces on the board instead of the move number.
    CLOCK_BY_PIECES = 0 in 0..1;
    CLOCK_BASE = 50 in 20..90;
    CLOCK_ENDING = 130 in 50..150;
    // The first so many moves get a smaller share, the first of them the smallest.
    CLOCK_EARLY = 10 in 0..40;
    // Four places for each position in the hash table instead of one.
    BUCKETS = 0 in 0..1;
    // Try the stored move first in the capture search too.
    QS_HASH = 0 in 0..1;
    // A pawn that becomes a knight with check: 1 = the capture search looks at it too,
    // 2 = the main search also looks at it early instead of last.
    KNIGHT_PROMOTION = 0 in 0..2;
    // Clearly worse: among nearly equal moves, the one that is hardest to answer.
    TRAP = 0 in 0..1;
    // How much worse such a move may be, and how much harder to answer it has to be.
    TRAP_GIVE = 8 in 0..40;
    TRAP_HARDER = 60 in 10..200;
    // Level, with many pieces left: a repetition counts as this much worse than a draw for us.
    DRAW_DISLIKE = 0 in 0..50;
    // A draw either way: rather the move after which we stand at least this much better on the board.
    // 0 is off.
    DRAW_KEEP = 0 in 0..200;
    // Look one move deeper after every safe check.
    CHECK_EXTENSION = 1 in 0..1;
    // Fifty-move count kept apart in the hash table.
    HASH_FIFTY = 0 in 0..1;
    // When clearly ahead, any return to an earlier position counts as a draw.
    NO_GOING_BACK = 0 in 0..1;
    SINGULAR = 0 in 0..1;
    CORRECTION = 0 in 0..1;
    CAPTURE_HISTORY = 0 in 0..1;
    HISTORY_PRUNING = 0 in 0..1;
    RESEARCH_DEPTH = 0 in 0..1;
    // Hopeless near the leaves: only captures can still help, so look at those alone.
    RAZOR = 0 in 0..1;
    // A good capture that is far above beta in a shallow search will be in a deep one.
    PROBCUT = 0 in 0..1;
    // Look less deep at late moves: where a cutoff is expected, and where a capture is best.
    LMR_CUT = 0 in 0..2;
    LMR_TAKE = 0 in 0..1;
    // Learn which moves work after our move before the last one as well.
    FOLLOW_MORE = 0 in 0..1;
    // The same for longer plans: 1 = three half moves back, 2 = six, 3 = three, four and six.
    FOLLOW_LONG = 0 in 0..3;
    // Near the root, remember by itself which moves worked at this distance.
    EARLY_HISTORY = 0 in 0..1;
    // Reached with little depth, but the last move changed the picture: correct the depth.
    HINDSIGHT = 0 in 0..1;
    // When all other quiet moves are far worse, look three steps deeper.
    TRIPLE = 0 in 0..1;
    // From this depth on, test whether the stored move is the only good one.
    SINGULAR_FROM = 7 in 4..9;
    // A position that was once part of a main line deserves more care.
    KEEP_LINE = 0 in 0..1;
    // Where the moves before were refuted again and again, look less deep at the next.
    REFUTED = 0 in 0..1;
    // Learn moves apart by whether the piece leaves, or enters, an attacked square.
    HISTORY_DANGER = 0 in 0..1;
    // Skip quiet moves by the depth they would really be searched to.
    PRUNE_BY_REAL_DEPTH = 0 in 0..1;
    // Far above beta: return a score between the two.
    RFP_HALF = 0 in 0..1;
    // Less time when nearly all work went into the best move, more when it did not.
    CLOCK_BY_WORK = 0 in 0..1;
    // Scores of our network count less with fewer pieces on the board.
    NET_MATERIAL = 0 in 0..1;
    // Pass only where a cutoff is expected.
    NULL_CUT = 0 in 0..1;
    // Once a good move is found, look at the others a little less deep.
    LESS_AFTER_BEST = 0 in 0..1;
    // Learn wrong static scores by the last two moves as well.
    CORRECTION_MOVES = 0 in 0..1;
    // A quiet move is as good as what it does to the static score.
    HISTORY_BY_SCORE = 0 in 0..1;
    // Remember which moves work with these pawns.
    HISTORY_PAWNS = 0 in 0..1;
    // Late captures may be looked at less deep too.
    LMR_CAPTURES = 0 in 0..1;
    // A stored move that refutes at once is a good move elsewhere too.
    HISTORY_BY_TABLE = 0 in 0..1;
    // Scores shrink while nothing is captured and no pawn moves.
    FADE = 0 in 0..1;
    // Exact king and pawn against king.
    KPK = 0 in 0..1;
    // A passed pawn no king can catch.
    RUNNER = 0 in 0..1;
    // Kings near the pawns in endgames.
    KING_PAWNS = 0 in 0..1;
    // Look deeper when the last pieces are traded.
    TRADE_EXTENSION = 0 in 0..1;

    // No skipping of quiet moves, and less shallow search, while our king is under attack.
    KING_CARE = 0 in 0..1;
    // Centipawns off for a king in the centre while queens are on, most when it cannot castle.
    KING_CENTRE = 0 in 0..120;

    // Per cent of the term for weak squares beside the king and safe checks.
    KING_THREATS = 0 in 0..250;

    // Numbers for tuning.
    KING_DANGER = 100 in 20..300;
    KING_DANGER_MOST = 420 in 100..900;
    // Tenths: weight of each square beside the king that a piece attacks.
    KING_BY_KNIGHT = 30 in 0..120;
    KING_BY_BISHOP = 30 in 0..120;
    KING_BY_ROOK = 40 in 0..120;
    KING_BY_QUEEN = 60 in 0..160;
    KING_ATTACKER = 20 in 0..120;
    // Missing pawns in front of the king: in the danger sum (tenths), and on their own.
    KING_HOLE = 30 in 0..120;
    KING_HOLE_ALONE = 6 in 0..40;
    // Tenths off the danger for each defender beside the king.
    KING_DEFENDER = 0 in 0..120;
    // The parts of KING_THREATS.
    WEAK_SQUARE = 14 in 0..60;
    CHECK_KNIGHT = 22 in 0..90;
    CHECK_BISHOP = 14 in 0..90;
    CHECK_ROOK = 26 in 0..90;
    CHECK_QUEEN = 24 in 0..90;
    KING_THREATS_MOST = 350 in 50..900;
    HISTORY_STEP = 1200 in 300..5000;
    RFP_MARGIN = 80 in 30..150;
    NULL_BASE = 3 in 2..5;
    LMR_DIVISOR = 230 in 150..350;
    LMR_BASE = 60 in 0..150;
    LMR_HISTORY = 9000 in 3000..20000;
    FUTILITY_BASE = 100 in 0..250;
    FUTILITY_STEP = 90 in 40..180;
    SEE_QUIET = 60 in 20..120;
    SEE_CAPTURE = 110 in 40..200;
    DELTA = 180 in 60..350;
    ASPIRATION = 18 in 6..60;
}

/// Sets a parameter by its option name without the "P ". False when there is none.
pub fn set(name: &str, value: i64) -> bool {
    let Some(p) = ALL.iter().find(|p| p.name.eq_ignore_ascii_case(name)) else {
        return false;
    };
    p.value
        .store(value.clamp(p.min.into(), p.max.into()) as i32, Relaxed);
    if p.name.starts_with("LMR_") {
        crate::search::refresh_reductions();
    }
    true
}
