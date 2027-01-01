//! Lock-free transposition table shared by all search threads.

use crate::params;
use cozy_chess::{Move, Piece, Square};
use std::sync::atomic::{AtomicU8, AtomicU64, Ordering::Relaxed};

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Bound {
    Upper = 1,
    Lower = 2,
    Exact = 3,
}

#[derive(Clone, Copy, Debug)]
pub struct Entry {
    pub mv: Option<Move>,
    pub score: i32,
    pub eval: i32,
    pub depth: i32,
    pub bound: Bound,
    /// This position was once part of a main line.
    pub line: bool,
}

/// One cache line: four places of (key xor data, data). A torn write fails the key check
/// and is ignored.
#[repr(C, align(64))]
struct Row([[AtomicU64; 2]; 4]);

pub struct Tt {
    rows: Vec<Row>,
    generation: AtomicU8,
}

/// The one bit of a packed move that is free.
const LINE: u16 = 1 << 15;

pub fn pack_move(mv: Option<Move>) -> u16 {
    let Some(m) = mv else { return 0 };
    let promotion = m.promotion.map_or(0, |p| p as u16);
    (m.from as u16) | ((m.to as u16) << 6) | (promotion << 12)
}

pub fn unpack_move(v: u16) -> Option<Move> {
    if v == 0 {
        return None;
    }
    let promotion = match (v >> 12) & 7 {
        0 => None,
        i => Piece::try_index(i as usize),
    };
    Some(Move {
        from: Square::index((v & 63) as usize),
        to: Square::index(((v >> 6) & 63) as usize),
        promotion,
    })
}

impl Tt {
    pub fn new(megabytes: usize) -> Self {
        let n = (megabytes.max(1) << 20) / size_of::<Row>();
        let mut rows = Vec::with_capacity(n);
        rows.resize_with(n, || {
            Row(std::array::from_fn(|_| {
                [AtomicU64::new(0), AtomicU64::new(0)]
            }))
        });
        Tt {
            rows,
            generation: AtomicU8::new(0),
        }
    }

    pub fn clear(&self) {
        for s in self.rows.iter().flat_map(|r| &r.0) {
            s[0].store(0, Relaxed);
            s[1].store(0, Relaxed);
        }
        self.generation.store(0, Relaxed);
    }

    pub fn new_search(&self) {
        self.generation.fetch_add(1, Relaxed);
    }

    fn age(&self) -> u64 {
        u64::from(self.generation.load(Relaxed) & 63)
    }

    /// Number of the place out of `n` that belongs to this key.
    fn place(key: u64, n: usize) -> usize {
        ((u128::from(key) * n as u128) >> 64) as usize
    }

    /// Where this position may be stored: a whole row, or one place in it.
    fn places(&self, key: u64) -> &[[AtomicU64; 2]] {
        if params::BUCKETS.on() {
            return &self.rows[Self::place(key, self.rows.len())].0;
        }
        let i = Self::place(key, 4 * self.rows.len());
        &self.rows[i / 4].0[i % 4..=i % 4]
    }

    /// Asks the processor to fetch this position's row from memory ahead of its use.
    #[inline]
    pub fn prefetch(&self, key: u64) {
        #[cfg(target_arch = "x86_64")]
        {
            use std::arch::x86_64::{_MM_HINT_T0, _mm_prefetch};
            // Both layouts put a key in the same row.
            let row = &raw const self.rows[Self::place(key, self.rows.len())];
            // SAFETY: only a hint, and the address is a valid row.
            unsafe { _mm_prefetch::<_MM_HINT_T0>(row.cast()) };
        }
    }

    pub fn probe(&self, key: u64) -> Option<Entry> {
        let data = self.places(key).iter().find_map(|s| {
            let data = s[1].load(Relaxed);
            (data != 0 && s[0].load(Relaxed) ^ data == key).then_some(data)
        })?;
        let bound = match (data >> 56) & 3 {
            1 => Bound::Upper,
            2 => Bound::Lower,
            3 => Bound::Exact,
            _ => return None,
        };
        Some(Entry {
            mv: unpack_move(data as u16 & !LINE),
            line: data as u16 & LINE != 0,
            score: i32::from((data >> 16) as i16),
            eval: i32::from((data >> 32) as i16),
            depth: i32::from((data >> 48) as u8),
            bound,
        })
    }

    pub fn store(&self, key: u64, mut e: Entry) {
        // The place that holds this position already, or the one with the least useful entry.
        let worth = |s: &[AtomicU64; 2]| {
            let old = s[1].load(Relaxed);
            if old == 0 {
                return -1_000;
            }
            if s[0].load(Relaxed) ^ old == key {
                return -2_000;
            }
            let searches_ago = (64 + self.age() - (old >> 58)) % 64;
            ((old >> 48) & 255) as i32 - 6 * searches_ago as i32
        };
        let s = self.places(key).iter().min_by_key(|s| worth(s)).unwrap();
        let old = s[1].load(Relaxed);
        let same = old != 0 && s[0].load(Relaxed) ^ old == key;
        let old_depth = ((old >> 48) & 255) as i32;
        let current = old != 0 && (old >> 58) == self.age();
        if current && e.bound != Bound::Exact && e.depth + if same { 3 } else { 2 } < old_depth {
            return;
        }
        if same && e.mv.is_none() {
            e.mv = unpack_move(old as u16 & !LINE);
        }
        let data = u64::from(pack_move(e.mv) | if e.line { LINE } else { 0 })
            | (u64::from(e.score as i16 as u16) << 16)
            | (u64::from(e.eval as i16 as u16) << 32)
            | ((e.depth.clamp(0, 255) as u64) << 48)
            | ((e.bound as u64) << 56)
            | (self.age() << 58);
        s[0].store(key ^ data, Relaxed);
        s[1].store(data, Relaxed);
    }

    /// How full the table is, in thousandths, counting this search's entries only.
    pub fn hashfull(&self) -> usize {
        let age = self.age();
        self.rows
            .iter()
            .flat_map(|r| &r.0)
            .take(1000)
            .filter(|s| {
                let d = s[1].load(Relaxed);
                d != 0 && d >> 58 == age
            })
            .count()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_full_row_keeps_the_deep_entries() {
        params::set("BUCKETS", 1);
        let tt = Tt::new(1);
        let entry = |depth| Entry {
            mv: None,
            score: depth * 10,
            eval: 0,
            depth,
            bound: Bound::Lower,
            line: false,
        };
        // Keys this close together share a row.
        for (key, depth) in [(1, 9), (2, 3), (3, 12), (4, 8), (5, 7)] {
            tt.store(key, entry(depth));
        }
        let found = [1, 2, 3, 4, 5].map(|k| tt.probe(k).map(|e| e.depth));
        assert_eq!(found, [Some(9), None, Some(12), Some(8), Some(7)]);
        params::set("BUCKETS", 0);
        tt.clear();
        tt.store(1, entry(9));
        assert_eq!(tt.probe(1).map(|e| e.score), Some(90));
    }
}
