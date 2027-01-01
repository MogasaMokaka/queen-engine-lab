//! The UCI protocol: text commands in, moves out.

use crate::book;
use crate::draw::repetition_key;
use crate::nnue::{self, Role};
use crate::params;
use crate::perft::perft;
use crate::search::{Limits, SearchResult, Signals, Worker, go};
use crate::style::{MAX_MARGIN, Style};
use crate::tb;
use crate::time::{Budget, Clock, budget};
use crate::tt::Tt;
use cozy_chess::util::{display_uci_move, parse_uci_move};
use cozy_chess::{Board, Move};
use std::io::{BufRead, Write};
use std::sync::atomic::Ordering::Relaxed;
use std::sync::{Arc, Mutex, PoisonError};
use std::thread::JoinHandle;
use std::time::Instant;

pub const NAME: &str = concat!("Queen Engine ", env!("CARGO_PKG_VERSION"));

/// Everything a search needs that outlives a single move.
struct Memory {
    tt: Tt,
    workers: Vec<Worker>,
}

struct Running {
    handle: JoinHandle<()>,
    signals: Arc<Signals>,
    budget: Option<Budget>,
}

pub struct Uci {
    memory: Arc<Mutex<Memory>>,
    running: Option<Running>,
    board: Board,
    history: Vec<u64>,
    overhead: u64,
    move_cap: u64,
    style: Style,
    endgame_pieces: u32,
    use_book: bool,
    /// Our largest clock since the game began.
    first_clock: u64,
    /// After 1.e4 d5 2.exd5 Qxd5 3.Nc3: 0 mixes, 1 always Qa5, 2 always Qd6.
    scandinavian: i64,
    /// Fixed for one game, so the same line is not drawn twice in a row by habit.
    dice: u64,
}

impl Default for Uci {
    fn default() -> Self {
        Self::new()
    }
}

/// A number that differs from game to game.
fn roll() -> u64 {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as u64);
    (now ^ u64::from(std::process::id())).wrapping_mul(0x9E37_79B9_7F4A_7C15) >> 16
}

fn say(text: &str) {
    let mut out = std::io::stdout().lock();
    // A closed pipe means the GUI is gone; the read loop will end by itself.
    let _ = writeln!(out, "{text}").and_then(|()| out.flush());
}

/// Parses the text after `position`. Returns the board and earlier repetition keys.
pub fn parse_position(args: &str) -> Result<(Board, Vec<u64>), String> {
    let (setup, moves) = match args.split_once("moves") {
        Some((s, m)) => (s.trim(), m.trim()),
        None => (args.trim(), ""),
    };
    let mut board = if setup == "startpos" {
        Board::default()
    } else if let Some(fen) = setup.strip_prefix("fen") {
        Board::from_fen(fen.trim(), false).map_err(|e| format!("bad fen: {e}"))?
    } else {
        return Err(format!("unknown position: {setup}"));
    };
    let mut history = Vec::new();
    for text in moves.split_whitespace() {
        let mv = parse_uci_move(&board, text).map_err(|e| format!("bad move {text}: {e}"))?;
        let key = repetition_key(&board);
        board
            .try_play(mv)
            .map_err(|_| format!("illegal move {text}"))?;
        history.push(key);
    }
    Ok((board, history))
}

/// The tunable style weights, listed for GUIs and match tools.
fn style_options() -> String {
    let d = Style::default();
    [
        ("Margin", d.margin, MAX_MARGIN),
        ("Develop", d.develop, 200),
        ("Space", d.space, 200),
        ("Near", d.near, 200),
        ("Support", d.support, 200),
        ("Castle", d.castle, 200),
        ("Trapped", d.trapped, 200),
        ("Keep", d.keep, 200),
        ("Team", d.team, 200),
        ("Storm", d.storm, 200),
        ("Fork", d.fork, 200),
    ]
    .map(|(n, v, max)| format!("option name Style {n} type spin default {v} min 0 max {max}"))
    .join("\n")
}

fn best_move_text(board: &Board, r: &SearchResult) -> String {
    let Some(best) = r.best else {
        return "bestmove 0000".into();
    };
    let mut text = format!("bestmove {}", display_uci_move(board, best));
    if let Some(reply) = r.ponder {
        let mut after = board.clone();
        after.play_unchecked(best);
        text += &format!(" ponder {}", display_uci_move(&after, reply));
    }
    text
}

impl Uci {
    pub fn new() -> Self {
        Uci {
            memory: Arc::new(Mutex::new(Memory {
                tt: Tt::new(64),
                workers: vec![Worker::new()],
            })),
            running: None,
            board: Board::default(),
            history: Vec::new(),
            overhead: 30,
            move_cap: 0,
            style: Style {
                level: 100,
                ..Style::default()
            },
            endgame_pieces: 0,
            use_book: true,
            first_clock: 0,
            scandinavian: 0,
            dice: roll(),
        }
    }

    fn halt(&mut self) {
        if let Some(r) = self.running.take() {
            r.signals.stop.store(true, Relaxed);
            let _ = r.handle.join();
        }
    }

    /// Runs `f` on the search memory once no search is using it.
    fn with_memory(&mut self, f: impl FnOnce(&mut Memory)) {
        self.halt();
        f(&mut self.memory.lock().unwrap_or_else(PoisonError::into_inner));
    }

    fn set_option(&mut self, args: &str) {
        let Some(rest) = args.trim().strip_prefix("name") else {
            return;
        };
        let (name, value) = rest.split_once(" value ").unwrap_or((rest, ""));
        let (name, value) = (name.trim().to_ascii_lowercase(), value.trim());
        let number = value.parse::<i64>().ok();
        match (name.as_str(), number) {
            ("hash", Some(n)) => {
                let mb = n.clamp(1, 4096) as usize;
                self.with_memory(|m| {
                    m.tt = Tt::new(1); // free the old table first
                    m.tt = Tt::new(mb);
                });
            }
            ("threads", Some(n)) => {
                let n = n.clamp(1, 64) as usize;
                self.with_memory(|m| m.workers.resize_with(n, Worker::new));
            }
            ("move overhead", Some(n)) => self.overhead = n.clamp(0, 5_000) as u64,
            ("max move time", Some(n)) => self.move_cap = n.clamp(0, 600_000) as u64,
            ("queenstyle", Some(n)) => self.style_option(|s, v| s.level = v.min(100), n),
            ("style margin", Some(n)) => self.style_option(|s, v| s.margin = v.min(MAX_MARGIN), n),
            ("style develop", Some(n)) => self.style_option(|s, v| s.develop = v, n),
            ("style space", Some(n)) => self.style_option(|s, v| s.space = v, n),
            ("style near", Some(n)) => self.style_option(|s, v| s.near = v, n),
            ("style support", Some(n)) => self.style_option(|s, v| s.support = v, n),
            ("style castle", Some(n)) => self.style_option(|s, v| s.castle = v, n),
            ("style trapped", Some(n)) => self.style_option(|s, v| s.trapped = v, n),
            ("style keep", Some(n)) => self.style_option(|s, v| s.keep = v, n),
            ("style team", Some(n)) => self.style_option(|s, v| s.team = v, n),
            ("style storm", Some(n)) => self.style_option(|s, v| s.storm = v, n),
            ("style fork", Some(n)) => self.style_option(|s, v| s.fork = v, n),
            (name, Some(n)) if name.starts_with("p ") && params::set(&name[2..], n) => {
                self.with_memory(|m| m.tt.clear());
            }
            ("ownbook", _) => {
                self.use_book = value.eq_ignore_ascii_case("true");
                if self.use_book {
                    book::prepare();
                }
            }
            ("own book file", _) if !value.is_empty() && value != "<empty>" => {
                match book::load_own(value) {
                    Ok(n) => println!("info string own book with {n} positions"),
                    Err(e) => println!("info string own book not loaded: {e}"),
                }
            }
            ("network file", _) => self.network(Role::Main, value),
            ("second network file", _) => self.network(Role::Second, value),
            ("endgame network file", _) => self.network(Role::Endgame, value),
            ("endgame pieces", Some(n)) => {
                self.endgame_pieces = n.clamp(0, 32) as u32;
                self.with_memory(|m| m.tt.clear());
            }
            ("syzygy path", _) if !value.is_empty() && value != "<empty>" => {
                match tb::load(value) {
                    Ok(n) => println!("info string endgame tables up to {n} pieces"),
                    Err(e) => println!("info string endgame tables not loaded: {e}"),
                }
                self.with_memory(|m| m.tt.clear());
            }
            ("book file", _) if !value.is_empty() && value != "<empty>" => {
                if let Err(e) = book::load(value) {
                    println!("info string book not loaded: {e}");
                }
            }
            ("book scandinavian", Some(n)) => self.scandinavian = n,
            ("ponder", _) => {} // the GUI decides when to send `go ponder`
            _ => say(&format!("info string unknown option {name}")),
        }
    }

    fn network(&mut self, role: Role, value: &str) {
        let path = if value == "<empty>" { "" } else { value };
        if let Err(e) = nnue::load_as(role, path) {
            println!("info string network not loaded: {e}");
        }
        self.with_memory(|m| m.tt.clear());
    }

    /// The queen book for games with a queen style, our own sound book for all others.
    fn book_move(&self) -> Option<Move> {
        let dice = self.dice >> (self.history.len() as u32 % 32);
        if self.style.level > 0 {
            book::choose(&self.board, dice, self.scandinavian)
        } else {
            book::own(&self.board, dice)
        }
    }

    /// Changes a style setting. Stored scores depend on it, so forget them.
    fn style_option(&mut self, set: impl Fn(&mut Style, i32), n: i64) {
        set(&mut self.style, n.clamp(0, 200) as i32);
        self.with_memory(|m| m.tt.clear());
    }

    fn start(&mut self, args: &str) {
        self.halt();
        let side = self.board.side_to_move();
        if self.style.side != side {
            self.style.side = side;
            if self.style.level > 0 {
                self.with_memory(|m| m.tt.clear());
            }
        }
        let mut limits = Limits {
            style: Style {
                book: self.use_book,
                ..self.style
            },
            endgame_pieces: self.endgame_pieces,
            ..Limits::default()
        };
        let mut clock = Clock::default();
        let mut pondering = false;
        let white = self.board.side_to_move() == cozy_chess::Color::White;
        let mut words = args.split_whitespace();
        while let Some(w) = words.next() {
            match w {
                "infinite" => limits.infinite = true,
                "ponder" => pondering = true,
                "wtime" | "btime" | "winc" | "binc" | "movestogo" | "movetime" | "depth"
                | "nodes" | "perft" => {
                    let Some(n) = words.next().and_then(|v| v.parse::<i64>().ok()) else {
                        continue;
                    };
                    let u = n.max(0) as u64; // some GUIs send negative clocks
                    match w {
                        "wtime" if white => clock.time = Some(u),
                        "btime" if !white => clock.time = Some(u),
                        "winc" if white => clock.inc = u,
                        "binc" if !white => clock.inc = u,
                        "movestogo" => clock.moves_to_go = Some(u),
                        "movetime" => clock.movetime = Some(u),
                        "depth" => limits.depth = Some(n.clamp(1, 1_000) as i32),
                        "nodes" => limits.nodes = Some(u.max(1)),
                        "perft" => {
                            let total = perft(&self.board, u.min(12) as u32);
                            return say(&format!("Nodes searched: {total}"));
                        }
                        _ => {}
                    }
                }
                _ => {}
            }
        }
        self.first_clock = self.first_clock.max(clock.time.unwrap_or(0));
        clock.played = self.history.len() as u64 / 2;
        clock.pieces = u64::from(self.board.occupied().len());
        clock.at_start = clock.time.map(|_| self.first_clock);
        limits.budget = budget(clock, self.overhead, self.move_cap);
        // A bare `go` means think until told to stop.
        if limits.budget.is_none() && limits.depth.is_none() && limits.nodes.is_none() {
            limits.infinite = true;
        }
        // The book answers real games only, never analysis or pondering.
        if self.use_book
            && limits.budget.is_some()
            && !pondering
            && let Some(mv) = self.book_move()
        {
            let shown = display_uci_move(&self.board, mv).to_string();
            return say(&format!(
                "info depth 1 score cp 0 nodes 0 time 0 pv {shown}\nbestmove {shown}"
            ));
        }
        let signals = Arc::new(Signals::new(pondering));
        let shared = Arc::clone(&signals);
        let memory = Arc::clone(&self.memory);
        let (board, history) = (self.board.clone(), self.history.clone());
        let handle = std::thread::Builder::new()
            .stack_size(16 << 20)
            .spawn(move || {
                let mut guard = memory.lock().unwrap_or_else(PoisonError::into_inner);
                let m = &mut *guard;
                let r = go(
                    &board,
                    &history,
                    &mut m.workers,
                    &m.tt,
                    &shared,
                    limits,
                    true,
                );
                say(&best_move_text(&board, &r));
            })
            .expect("cannot start search thread");
        self.running = Some(Running {
            handle,
            signals,
            budget: limits.budget,
        });
    }

    /// Handles one line. Returns false when the engine should exit.
    pub fn handle(&mut self, line: &str) -> bool {
        let line = line.trim();
        let (command, args) = line.split_once(char::is_whitespace).unwrap_or((line, ""));
        match command {
            "uci" => {
                let tuning: String = params::ALL
                    .iter()
                    .map(|p| {
                        let (name, now) = (p.name, p.get());
                        format!(
                            "option name P {name} type spin default {now} min {} max {}\n",
                            p.min, p.max
                        )
                    })
                    .collect();
                say(&format!(
                    "id name {NAME}\nid author Mogasa Mokaka\n\
                 option name Hash type spin default 64 min 1 max 4096\n\
                 option name Threads type spin default 1 min 1 max 64\n\
                 option name Ponder type check default false\n\
                 option name Move Overhead type spin default 30 min 0 max 5000\n\
                 option name Max Move Time type spin default 0 min 0 max 600000\n\
                 option name QueenStyle type spin default 100 min 0 max 100\n\
                 option name OwnBook type check default true\n\
                 option name Own Book File type string default <empty>\n\
                 option name Network File type string default <empty>\n\
                 option name Second Network File type string default <empty>\n\
                 option name Endgame Network File type string default <empty>\n\
                 option name Endgame Pieces type spin default 0 min 0 max 32\n\
                 option name Syzygy Path type string default <empty>\n\
                 option name Book File type string default <empty>\n\
                 option name Book Scandinavian type spin default 0 min 0 max 2\n\
                 {}\n\
                 {tuning}uciok",
                    style_options()
                ));
            }
            "isready" => say("readyok"),
            "ucinewgame" => {
                self.dice = roll();
                self.first_clock = 0;
                self.with_memory(|m| {
                    m.tt.clear();
                    for w in &mut m.workers {
                        *w = Worker::new();
                    }
                });
            }
            "position" => {
                self.halt();
                match parse_position(args) {
                    Ok((b, h)) => {
                        self.board = b;
                        self.history = h;
                    }
                    Err(e) => say(&format!("info string {e}")),
                }
            }
            "go" => self.start(args),
            "ponderhit" => {
                if let Some(r) = &self.running {
                    r.signals.ponder_hit(r.budget);
                }
            }
            "stop" => self.halt(),
            "setoption" => self.set_option(args),
            "bench" => bench(args.trim().parse().unwrap_or(12)),
            // What the network alone says, for the side to move.
            "eval" => match nnue::current() {
                Some(net) => {
                    let score = nnue::Accumulator::new(net).score(net, &self.board, 0);
                    say(&format!("network {score}"));
                }
                None => say("no network"),
            },
            "d" => say(&format!("{}", self.board)),
            "quit" => {
                self.halt();
                return false;
            }
            _ => {} // UCI says to ignore what we do not know
        }
        true
    }
}

pub fn run() {
    let mut uci = Uci::new();
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        if !uci.handle(&line) {
            return;
        }
    }
    uci.halt();
}

const BENCH: [&str; 12] = [
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
    "rnbqkb1r/pp2pppp/3p1n2/2p5/3PP3/2N5/PPP2PPP/R1BQKBNR w KQkq - 0 4",
    "2rq1rk1/pb1n1ppp/1p2pn2/2pp4/2PP4/1PN1PN2/PB2BPPP/2RQ1RK1 b - - 3 11",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "8/5pk1/6p1/1p1R3p/1P2r2P/6P1/5PK1/8 b - - 4 40",
    "4rrk1/pp1n3p/3q2pQ/2p1pb2/2PP4/2P3N1/P2B2PP/4RRK1 b - - 7 19",
    "3r1k2/4npp1/1ppr3p/p6P/P2PPPP1/1NR5/5K2/2R5 w - - 0 1",
    "6k1/6p1/6Pp/ppp5/3pn2P/1P3K2/1PP2P2/3N4 b - - 0 1",
    "r1b1k2r/ppppqppp/2n2n2/8/1bB1P3/2N2N2/PP3PPP/R1BQ1RK1 b kq - 5 8",
];

/// Fixed-depth single-thread search: the node count is a fingerprint of the engine.
pub fn bench(depth: i32) {
    let tt = Tt::new(16);
    let mut total = 0;
    let started = Instant::now();
    for fen in BENCH {
        tt.clear();
        let board: Board = fen.parse().expect("bench position");
        let limits = Limits {
            depth: Some(depth),
            ..Limits::default()
        };
        let mut workers = [Worker::new()];
        let r = go(
            &board,
            &[],
            &mut workers,
            &tt,
            &Signals::new(false),
            limits,
            false,
        );
        total += r.nodes;
    }
    let ms = started.elapsed().as_millis().max(1) as u64;
    say(&format!("{total} nodes {} nps", total * 1000 / ms));
}

/// Simple blocking search used by tests and tools.
pub fn think(board: &Board, history: &[u64], limits: Limits) -> (Option<Move>, SearchResult) {
    let tt = Tt::new(16);
    let mut workers = [Worker::new()];
    let r = go(
        board,
        history,
        &mut workers,
        &tt,
        &Signals::new(false),
        limits,
        false,
    );
    (r.best, r)
}
