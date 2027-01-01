//! Asks Stockfish, as a separate program, for its score of our own positions.
//! Only its scores are used: none of its code and none of its network files.
//!
//! teacher records IN_FOLDER OUT_FOLDER STOCKFISH THREADS NODES
//!     every .bin file from datagen, with our scores replaced by Stockfish's
//! teacher fens IN.txt OUT.txt STOCKFISH THREADS NODES
//!     lines "fen|tag" become "fen|tag|score for White|best move"
//!
//! Every finished part is a file of its own, so it can be stopped at any time.

use queen_engine::record::{RECORD, Record, fen, set_score};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::time::Instant;

struct Stockfish {
    process: Child,
    ask: ChildStdin,
    answer: BufReader<ChildStdout>,
    nodes: String,
}

impl Stockfish {
    fn start(path: &str, nodes: &str) -> Self {
        let mut process = Command::new(path)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .expect("cannot start Stockfish");
        let mut s = Stockfish {
            ask: process.stdin.take().unwrap(),
            answer: BufReader::new(process.stdout.take().unwrap()),
            process,
            nodes: nodes.to_string(),
        };
        s.say("uci\nsetoption name Hash value 16\nisready\n");
        s.until("readyok");
        s
    }

    fn say(&mut self, text: &str) {
        self.ask
            .write_all(text.as_bytes())
            .expect("Stockfish has gone");
        self.ask.flush().expect("Stockfish has gone");
    }

    /// Reads up to the line that starts with `end` and returns all lines.
    fn until(&mut self, end: &str) -> Vec<String> {
        let mut lines = Vec::new();
        loop {
            let mut line = String::new();
            let read = self
                .answer
                .read_line(&mut line)
                .expect("Stockfish has gone");
            assert!(read > 0, "Stockfish has gone");
            let last = line.starts_with(end);
            lines.push(line);
            if last {
                return lines;
            }
        }
    }

    /// (score from White's side in centipawns, best move). None without legal moves.
    fn score(&mut self, fen: &str) -> Option<(i32, String)> {
        let nodes = self.nodes.clone();
        self.say(&format!("position fen {fen}\ngo nodes {nodes}\n"));
        let lines = self.until("bestmove");
        let best = lines.last()?.split_whitespace().nth(1)?.to_string();
        let info = lines.iter().rev().find(|l| {
            l.contains(" score ") && !l.contains("upperbound") && !l.contains("lowerbound")
        })?;
        let words: Vec<&str> = info.split_whitespace().collect();
        let at = words.iter().position(|w| *w == "score")?;
        let value: i32 = words.get(at + 2)?.parse().ok()?;
        let score = match words[at + 1] {
            "cp" => value.clamp(-3_000, 3_000),
            _ if value > 0 => 3_000,
            _ => -3_000,
        };
        let white = fen.split_whitespace().nth(1) == Some("w");
        (best != "(none)").then_some((if white { score } else { -score }, best))
    }
}

impl Drop for Stockfish {
    fn drop(&mut self) {
        let _ = self.ask.write_all(b"quit\n");
        let _ = self.process.wait();
    }
}

fn save(path: &Path, data: &[u8]) {
    let fresh = path.with_extension("new");
    let mut f = fs::File::create(&fresh).expect("cannot save");
    f.write_all(data).expect("cannot save");
    f.sync_all().expect("cannot save");
    drop(f);
    fs::rename(fresh, path).expect("cannot save");
}

/// Shares `jobs` between threads, each with its own Stockfish.
fn share(jobs: usize, args: &[String], work: impl Fn(&mut Stockfish, usize) -> usize + Sync) {
    let (path, threads, nodes) = (&args[3], args[4].parse::<usize>().unwrap(), &args[5]);
    let (next, total, began) = (AtomicUsize::new(0), AtomicUsize::new(0), Instant::now());
    std::thread::scope(|s| {
        for _ in 0..threads.min(jobs) {
            s.spawn(|| {
                let mut sf = Stockfish::start(path, nodes);
                loop {
                    let i = next.fetch_add(1, Relaxed);
                    if i >= jobs {
                        break;
                    }
                    let n = work(&mut sf, i);
                    let now = total.fetch_add(n, Relaxed) + n;
                    let speed = now as f64 / began.elapsed().as_secs_f64();
                    println!(
                        "part {} of {jobs}, {now} positions, {speed:.0} a second",
                        i + 1
                    );
                }
            });
        }
    });
}

fn records(args: &[String]) {
    let (from, to) = (Path::new(&args[1]), Path::new(&args[2]));
    fs::create_dir_all(to).expect("cannot make the folder");
    let mut files: Vec<PathBuf> = fs::read_dir(from)
        .expect("no such folder")
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "bin"))
        .filter(|p| !to.join(p.file_name().unwrap()).exists())
        .collect();
    files.sort();
    share(files.len(), args, |sf, i| {
        let data = fs::read(&files[i]).expect("cannot read");
        let mut out = Vec::with_capacity(data.len());
        for r in data.as_chunks::<RECORD>().0 {
            let mut r: Record = *r;
            if let Some((score, _)) = sf.score(&fen(&r)) {
                set_score(&mut r, score);
                out.extend_from_slice(&r);
            }
        }
        save(&to.join(files[i].file_name().unwrap()), &out);
        out.len() / RECORD
    });
}

fn fens(args: &[String]) {
    const PART: usize = 200;
    let text = fs::read_to_string(&args[1]).expect("cannot read");
    let lines: Vec<&str> = text.lines().filter(|l| l.contains('|')).collect();
    let out = Path::new(&args[2]);
    let folder = out.with_extension("parts");
    fs::create_dir_all(&folder).expect("cannot make the folder");
    let parts: Vec<&[&str]> = lines.chunks(PART).collect();
    let file = |i: usize| folder.join(format!("{i:06}.txt"));
    let todo: Vec<usize> = (0..parts.len()).filter(|&i| !file(i).exists()).collect();
    share(todo.len(), args, |sf, n| {
        let i = todo[n];
        let mut text = String::new();
        for line in parts[i] {
            let position = line.split('|').next().unwrap();
            if let Some((score, best)) = sf.score(position) {
                text += &format!("{line}|{score}|{best}\n");
            }
        }
        save(&file(i), text.as_bytes());
        parts[i].len()
    });
    let all: String = (0..parts.len())
        .map(|i| fs::read_to_string(file(i)).expect("a part is missing"))
        .collect();
    save(out, all.as_bytes());
    println!("{} positions with scores", all.lines().count());
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("records") if args.len() == 6 => records(&args),
        Some("fens") if args.len() == 6 => fens(&args),
        _ => println!("teacher records|fens IN OUT STOCKFISH THREADS NODES"),
    }
}
