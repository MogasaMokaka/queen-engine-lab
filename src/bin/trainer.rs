//! Trains our network on the positions made by `datagen`. Everything is written here:
//! forward pass, gradients, the Adam rule and the conversion to whole numbers.
//!
//! trainer DATA_FOLDER OUT_FOLDER THREADS EPOCHS
//!
//! A checkpoint is saved every few minutes and the last three are kept. Starting again
//! continues from the newest one that is whole.

use cozy_chess::{Color, Piece, Square};
use queen_engine::nnue::{HIDDEN, INPUTS, Network, QA, QB, SCALE, STAGES, feature, stage, turned};
use queen_engine::record::{RECORD, Record, fen};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Instant;

const BATCH: usize = 16_384;
const RESULT_PART: f32 = 0.3; // how much the game result counts next to our own score
const FIRST_RATE: f32 = 1e-3;
const CHECKPOINT_SECONDS: u64 = 300;
const HOLD_OUT: usize = 50; // one position in this many is never trained on
/// Weights, bias, then for each stage the output weights, and last each stage's output bias.
const SIZE: usize = OUT + STAGES * 2 * HIDDEN + STAGES;
const OUT_BIAS: usize = SIZE - STAGES;
const BIAS: usize = INPUTS * HIDDEN;
const OUT: usize = BIAS + HIDDEN;

struct Sample {
    /// Active inputs as the side to move and as the other side see them.
    own: [u16; 32],
    other: [u16; 32],
    count: usize,
    target: f32,
}

fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + (-x).exp())
}

fn unpack(r: &Record) -> Sample {
    let mut occupied = u64::from_le_bytes(r[..8].try_into().unwrap());
    let stm = if r[27] == 0 {
        Color::White
    } else {
        Color::Black
    };
    let mut s = Sample {
        own: [0; 32],
        other: [0; 32],
        count: 0,
        target: 0.0,
    };
    let mut men = [(Piece::Pawn, Color::White, Square::A1); 32];
    let mut turn = [false; 2];
    while occupied != 0 && s.count < 32 {
        let sq = Square::index(occupied.trailing_zeros() as usize);
        occupied &= occupied - 1;
        let code = r[8 + s.count / 2] >> (4 * (s.count % 2)) & 15;
        let piece = Piece::index(usize::from(code & 7));
        let colour = if code & 8 == 0 {
            Color::White
        } else {
            Color::Black
        };
        men[s.count] = (piece, colour, sq);
        if piece == Piece::King {
            turn[usize::from(colour != stm)] = turned(sq);
        }
        s.count += 1;
    }
    for (i, &(piece, colour, sq)) in men[..s.count].iter().enumerate() {
        s.own[i] = feature(stm, piece, colour, sq, turn[0]) as u16;
        s.other[i] = feature(!stm, piece, colour, sq, turn[1]) as u16;
    }
    let sign = if stm == Color::White { 1.0 } else { -1.0 };
    let score = f32::from(i16::from_le_bytes([r[24], r[25]])) * sign;
    let result = f32::from(r[26] as i8) * sign / 2.0 + 0.5;
    s.target = (1.0 - RESULT_PART) * sigmoid(score / SCALE as f32) + RESULT_PART * result;
    s
}

/// Adds the gradient of the squared error to `grad` (when given) and returns the error.
fn one(p: &[f32], s: &Sample, grad: Option<&mut [f32]>) -> f64 {
    let mut hidden = [[0f32; HIDDEN]; 2];
    for (h, inputs) in hidden.iter_mut().zip([&s.own, &s.other]) {
        h.copy_from_slice(&p[BIAS..OUT]);
        for &i in &inputs[..s.count] {
            let row = &p[usize::from(i) * HIDDEN..][..HIDDEN];
            for (a, w) in h.iter_mut().zip(row) {
                *a += w;
            }
        }
    }
    let stage = stage(s.count);
    let out_at = OUT + stage * 2 * HIDDEN;
    let mut y = p[OUT_BIAS + stage];
    for (side, h) in hidden.iter().enumerate() {
        let weights = &p[out_at + side * HIDDEN..][..HIDDEN];
        // Lanes keep the sum fast without changing the meaning.
        let mut lanes = [0f32; 8];
        for (a, w) in h.as_chunks::<8>().0.iter().zip(weights.as_chunks::<8>().0) {
            for k in 0..8 {
                let c = a[k].clamp(0.0, 1.0);
                lanes[k] += c * c * w[k];
            }
        }
        y += lanes.iter().sum::<f32>();
    }
    let out = sigmoid(y);
    let miss = out - s.target;
    if let Some(grad) = grad {
        let d = 2.0 * miss * out * (1.0 - out);
        grad[OUT_BIAS + stage] += d;
        for (side, (h, inputs)) in hidden.iter().zip([&s.own, &s.other]).enumerate() {
            let mut back = [0f32; HIDDEN];
            for k in 0..HIDDEN {
                let c = h[k].clamp(0.0, 1.0);
                let inside = f32::from(u8::from(h[k] > 0.0 && h[k] < 1.0));
                back[k] = d * p[out_at + side * HIDDEN + k] * 2.0 * c * inside;
                grad[out_at + side * HIDDEN + k] += d * c * c;
                grad[BIAS + k] += back[k];
            }
            for &i in &inputs[..s.count] {
                let row = &mut grad[usize::from(i) * HIDDEN..][..HIDDEN];
                for (g, b) in row.iter_mut().zip(&back) {
                    *g += b;
                }
            }
        }
    }
    f64::from(miss * miss)
}

struct State {
    p: Vec<f32>,
    m: Vec<f32>,
    v: Vec<f32>,
    step: u64,
}

impl State {
    fn new() -> Self {
        let mut x = 0x1234_5678_9ABC_DEFFu64;
        let mut noise = |limit: f32| {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            ((x >> 40) as f32 / (1u32 << 24) as f32 * 2.0 - 1.0) * limit
        };
        let mut p: Vec<f32> = (0..BIAS).map(|_| noise(0.08)).collect();
        p.extend((0..HIDDEN).map(|_| 0.2 + noise(0.1)));
        // All stages start alike.
        let out: Vec<f32> = (0..2 * HIDDEN).map(|_| noise(0.1)).collect();
        for _ in 0..STAGES {
            p.extend(&out);
        }
        p.extend([0.0; STAGES]);
        State {
            m: vec![0.0; SIZE],
            v: vec![0.0; SIZE],
            p,
            step: 0,
        }
    }

    fn to_bytes(&self) -> Vec<u8> {
        let mut out = self.step.to_le_bytes().to_vec();
        for x in [&self.p, &self.m, &self.v].into_iter().flatten() {
            out.extend(x.to_le_bytes());
        }
        let sum = checksum(&out);
        out.extend(sum.to_le_bytes());
        out
    }

    fn from_bytes(data: &[u8]) -> Option<Self> {
        if data.len() != 8 + 12 * SIZE + 8 {
            return None;
        }
        let (body, sum) = data.split_at(data.len() - 8);
        if checksum(body).to_le_bytes() != sum {
            return None;
        }
        let all: Vec<f32> = body[8..]
            .as_chunks::<4>()
            .0
            .iter()
            .map(|c| f32::from_le_bytes(*c))
            .collect();
        Some(State {
            step: u64::from_le_bytes(body[..8].try_into().unwrap()),
            p: all[..SIZE].to_vec(),
            m: all[SIZE..2 * SIZE].to_vec(),
            v: all[2 * SIZE..].to_vec(),
        })
    }

    fn adam(&mut self, grad: &[f32], rate: f32, threads: usize) {
        self.step += 1;
        let t = self.step.min(100_000) as i32;
        let (fix1, fix2) = (1.0 - 0.9f32.powi(t), 1.0 - 0.999f32.powi(t));
        let part = SIZE.div_ceil(threads);
        std::thread::scope(|s| {
            let rows = self.p.chunks_mut(part).zip(self.m.chunks_mut(part));
            let rows = rows.zip(self.v.chunks_mut(part)).zip(grad.chunks(part));
            for (n, (((p, m), v), g)) in rows.enumerate() {
                s.spawn(move || {
                    for i in 0..p.len() {
                        m[i] = 0.9 * m[i] + 0.1 * g[i];
                        v[i] = 0.999 * v[i] + 0.001 * g[i] * g[i];
                        p[i] -= rate * (m[i] / fix1) / ((v[i] / fix2).sqrt() + 1e-8);
                        // Keeps every product inside the whole-number ranges of the engine.
                        let at = n * part + i;
                        let limit = if (OUT..OUT_BIAS).contains(&at) {
                            127.0 / QB as f32
                        } else {
                            1.98
                        };
                        p[i] = p[i].clamp(-limit, limit);
                    }
                });
            }
        });
    }

    fn network(&self) -> Network {
        let whole = |x: f32, unit: i32| (x * unit as f32).round() as i16;
        let row = |at: usize, unit: i32| std::array::from_fn(|k| whole(self.p[at + k], unit));
        Network {
            weights: (0..INPUTS).map(|i| row(i * HIDDEN, QA)).collect(),
            bias: row(BIAS, QA),
            out: std::array::from_fn(|s| {
                let at = OUT + s * 2 * HIDDEN;
                [row(at, QB), row(at + HIDDEN, QB)]
            }),
            out_bias: std::array::from_fn(|s| {
                (self.p[OUT_BIAS + s] * (QA * QB) as f32).round() as i32
            }),
            mirrored: true,
        }
    }
}

fn checksum(data: &[u8]) -> u64 {
    data.iter().fold(0xCBF2_9CE4_8422_2325, |h, &b| {
        (h ^ u64::from(b)).wrapping_mul(0x100_0000_01B3)
    })
}

fn save(path: &Path, data: &[u8]) {
    let fresh = path.with_extension("new");
    let mut f = std::fs::File::create(&fresh).expect("cannot save");
    f.write_all(data).expect("cannot save");
    f.sync_all().expect("cannot save");
    drop(f);
    std::fs::rename(fresh, path).expect("cannot save");
}

fn checkpoints(folder: &Path) -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = std::fs::read_dir(folder)
        .expect("no output folder")
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "ckpt"))
        .collect();
    found.sort();
    found
}

/// Error over the samples, split between threads; with `grads`, also the summed gradient.
fn run(p: &[f32], batch: &[&Record], grads: Option<&mut [Vec<f32>]>, threads: usize) -> f64 {
    let part = batch.len().div_ceil(threads).max(1);
    std::thread::scope(|s| {
        let mut slots: Vec<Option<&mut Vec<f32>>> = match grads {
            Some(g) => g.iter_mut().map(Some).collect(),
            None => (0..threads).map(|_| None).collect(),
        };
        let jobs: Vec<_> = batch
            .chunks(part)
            .zip(slots.drain(..))
            .map(|(rows, mut grad)| {
                s.spawn(move || {
                    if let Some(g) = grad.as_deref_mut() {
                        g.fill(0.0);
                    }
                    rows.iter()
                        .map(|r| one(p, &unpack(r), grad.as_deref_mut().map(Vec::as_mut_slice)))
                        .sum::<f64>()
                })
            })
            .collect();
        jobs.into_iter().map(|j| j.join().unwrap()).sum()
    })
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (data, out) = (Path::new(&args[0]), Path::new(&args[1]));
    let threads: usize = args[2].parse().expect("threads");
    let epochs: usize = args[3].parse().expect("epochs");
    std::fs::create_dir_all(out).expect("cannot make the folder");

    let mut files: Vec<PathBuf> = std::fs::read_dir(data)
        .expect("no data folder")
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "bin"))
        .collect();
    files.sort();
    let mut records: Vec<Record> = Vec::new();
    for f in &files {
        records.extend_from_slice(
            std::fs::read(f)
                .expect("cannot read")
                .as_chunks::<RECORD>()
                .0,
        );
    }
    // Whole blocks are held out, so near-equal positions of one game are not on both sides.
    let held = |i: usize| (i / 500).is_multiple_of(HOLD_OUT);
    let test: Vec<&Record> = (0..records.len())
        .filter(|&i| held(i))
        .map(|i| &records[i])
        .collect();
    let train: Vec<u32> = (0..records.len())
        .filter(|&i| !held(i))
        .map(|i| i as u32)
        .collect();
    let batches = train.len() / BATCH;
    let total = (batches * epochs) as u64;
    println!(
        "{} to train on, {} held out, {total} steps",
        train.len(),
        test.len()
    );
    assert!(batches > 0, "not enough data");

    let mut st = checkpoints(out)
        .iter()
        .rev()
        .find_map(|p| State::from_bytes(&std::fs::read(p).ok()?))
        .unwrap_or_else(State::new);
    println!("starting at step {}", st.step);
    let mut grads: Vec<Vec<f32>> = (0..threads).map(|_| vec![0.0; SIZE]).collect();
    let mut saved = Instant::now();
    let checkpoint = |st: &State| {
        save(&out.join(format!("{:09}.ckpt", st.step)), &st.to_bytes());
        let all = checkpoints(out);
        for old in &all[..all.len().saturating_sub(3)] {
            let _ = std::fs::remove_file(old);
        }
    };
    // A shuffle that needs no memory: step through the list with a stride that shares no
    // factor with its length. Another start for each epoch.
    let n = train.len();
    let gcd = |mut a: usize, mut b: usize| {
        while b != 0 {
            (a, b) = (b, a % b);
        }
        a
    };
    while st.step < total {
        let epoch = st.step as usize / batches;
        let within = st.step as usize % batches;
        let mut stride = (n as f64 * 0.618) as usize + 1_009 * epoch + 1;
        while gcd(stride, n) != 1 {
            stride += 1;
        }
        let batch: Vec<&Record> = (0..BATCH)
            .map(|k| {
                let at = ((within * BATCH + k) as u128 * stride as u128 % n as u128) as usize;
                &records[train[at] as usize]
            })
            .collect();
        let error = run(&st.p, &batch, Some(&mut grads), threads);
        let (sum, rest) = grads.split_first_mut().unwrap();
        for g in rest.iter() {
            for (a, b) in sum.iter_mut().zip(g) {
                *a += b;
            }
        }
        for g in sum.iter_mut() {
            *g /= BATCH as f32;
        }
        let progress = st.step as f32 / total as f32;
        let rate = FIRST_RATE * (0.5 + 0.5 * (progress * std::f32::consts::PI).cos()).max(0.01);
        st.adam(&grads[0], rate, threads);
        if st.step.is_multiple_of(200) {
            println!(
                "step {} of {total}, error {:.6}",
                st.step,
                error / BATCH as f64
            );
        }
        if (st.step as usize).is_multiple_of(batches) {
            let e = run(&st.p, &test, None, threads) / test.len() as f64;
            println!(
                "epoch {} done, held-out error {e:.6}",
                st.step as usize / batches
            );
        }
        if saved.elapsed().as_secs() >= CHECKPOINT_SECONDS {
            checkpoint(&st);
            saved = Instant::now();
        }
    }
    checkpoint(&st);
    // The next round starts games from what this network got most wrong.
    let mut misses: Vec<(f64, u32)> = train
        .iter()
        .step_by((train.len() / 2_000_000).max(1))
        .map(|&i| (one(&st.p, &unpack(&records[i as usize]), None), i))
        .collect();
    misses.sort_by(|a, b| b.0.total_cmp(&a.0));
    let worst: String = misses
        .iter()
        .take(20_000)
        .map(|(_, i)| fen(&records[*i as usize]) + "\n")
        .collect();
    save(&out.join("worst.txt"), worst.as_bytes());
    save(&out.join("network.nn"), &st.network().to_bytes());
    println!("network saved");
}
