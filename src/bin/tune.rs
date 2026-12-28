//! Fits evaluation numbers to scored positions. Written here from scratch: one number at a
//! time is moved up or down as long as the error on the training part shrinks.
//!
//! tune LABELS OUT THREADS NAME NAME ...
//!
//! LABELS has lines "fen|tag|score for White|best move" from `teacher fens`. A tag looks like
//! "king:GAME" or "other:GAME". One game in five is kept aside and never used for fitting;
//! OUT is only written when the error on those games shrinks too.

use cozy_chess::{Board, Color};
use queen_engine::eval::evaluate;
use queen_engine::params;
use queen_engine::style::Style;

struct Item {
    b: Board,
    want: f64,
    king: bool,
    aside: bool,
}

fn expected(cp: f64) -> f64 {
    1.0 / (1.0 + (-cp / 400.0).exp())
}

fn read(path: &str) -> Vec<Item> {
    let text = std::fs::read_to_string(path).expect("cannot read the labels");
    text.lines()
        .filter_map(|line| {
            let mut parts = line.split('|');
            let b: Board = parts.next()?.parse().ok()?;
            let tag = parts.next()?;
            let score: f64 = parts.next()?.parse().ok()?;
            let best = parts.next()?;
            // The evaluation is for quiet positions: no check, no capture to be made.
            let to = best.get(2..4)?.parse().ok()?;
            if !b.checkers().is_empty() || b.piece_on(to).is_some() || score.abs() > 1_200.0 {
                return None;
            }
            let (kind, game) = tag.split_once(':')?;
            let hash = game
                .bytes()
                .fold(7u32, |h, c| h.wrapping_mul(31).wrapping_add(c.into()));
            Some(Item {
                b,
                want: expected(score),
                king: kind == "king",
                aside: hash.is_multiple_of(5),
            })
        })
        .collect()
}

/// Mean squared error for [king positions, others].
fn error(items: &[&Item], scale: f64, threads: usize) -> [f64; 2] {
    let part = items.len().div_ceil(threads).max(1);
    let sums = std::thread::scope(|s| {
        let jobs: Vec<_> = items
            .chunks(part)
            .map(|rows| {
                s.spawn(move || {
                    let mut out = [(0.0, 0.0); 2];
                    for x in rows {
                        let score = evaluate(&x.b, &Style::default());
                        let white = if x.b.side_to_move() == Color::White {
                            score
                        } else {
                            -score
                        };
                        let miss = expected(f64::from(white) * scale) - x.want;
                        let slot = &mut out[usize::from(!x.king)];
                        slot.0 += miss * miss;
                        slot.1 += 1.0;
                    }
                    out
                })
            })
            .collect();
        jobs.into_iter()
            .map(|j| j.join().unwrap())
            .fold([(0.0, 0.0); 2], |a, b| {
                [0, 1].map(|i| (a[i].0 + b[i].0, a[i].1 + b[i].1))
            })
    });
    sums.map(|(sum, n)| if n > 0.0 { sum / n } else { 0.0 })
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let threads: usize = args[2].parse().expect("threads");
    let names = &args[3..];
    let items = read(&args[0]);
    let (aside, train): (Vec<&Item>, Vec<&Item>) = items.iter().partition(|x| x.aside);
    println!(
        "{} positions to fit, {} kept aside",
        train.len(),
        aside.len()
    );
    // King positions and all others count the same, so one does not ruin the other.
    let total = |e: [f64; 2]| e[0] + e[1];
    let scale = (4..=30)
        .map(|k| f64::from(k) / 10.0)
        .min_by(|a, b| {
            total(error(&train, *a, threads)).total_cmp(&total(error(&train, *b, threads)))
        })
        .unwrap();
    println!("our scores fit best multiplied by {scale}");
    let before = [error(&train, scale, threads), error(&aside, scale, threads)];

    let chosen: Vec<&params::Param> = names
        .iter()
        .map(|n| {
            *params::ALL
                .iter()
                .find(|p| p.name == n)
                .expect("unknown name")
        })
        .collect();
    let first: Vec<i32> = chosen.iter().map(|p| p.get()).collect();
    let mut best = total(before[0]);
    let mut steps: Vec<i32> = chosen
        .iter()
        .map(|p| ((p.max - p.min) / 10).max(1))
        .collect();
    for round in 1..=60 {
        let old = best;
        for (p, step) in chosen.iter().zip(&mut steps) {
            let now = p.get();
            let better = [now + *step, now - *step].into_iter().find(|&v| {
                if v < p.min || v > p.max {
                    return false;
                }
                params::set(p.name, v.into());
                let e = total(error(&train, scale, threads));
                if e < best - 1e-9 {
                    best = e;
                    return true;
                }
                false
            });
            match better {
                Some(_) => *step = (*step * 3 / 2).clamp(1, (p.max - p.min) / 4),
                None => {
                    params::set(p.name, now.into());
                    *step = (*step / 2).max(1);
                }
            }
        }
        println!("round {round}: error {best:.6}");
        if best >= old - 1e-7 && steps.iter().all(|&s| s == 1) {
            break;
        }
    }
    let after = [error(&train, scale, threads), error(&aside, scale, threads)];
    for (i, part) in ["fitted", "kept aside"].iter().enumerate() {
        for (k, kind) in ["king attacks", "other positions"].iter().enumerate() {
            println!(
                "{part}, {kind}: error {:.6} -> {:.6}",
                before[i][k], after[i][k]
            );
        }
    }
    for (p, old) in chosen.iter().zip(&first) {
        println!("{} {old} -> {}", p.name, p.get());
    }
    if total(after[1]) < total(before[1]) && after[1][0] < before[1][0] {
        let text: String = chosen
            .iter()
            .map(|p| format!("P {}={}\n", p.name, p.get()))
            .collect();
        std::fs::write(&args[1], text).expect("cannot save");
        println!("saved: the positions kept aside agree");
    } else {
        println!("not saved: no gain on the positions kept aside");
        std::process::exit(3);
    }
}
