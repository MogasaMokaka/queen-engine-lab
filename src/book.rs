//! A small queen-first opening book. Plain moves are played at once; moves marked
//! `?` are only suggestions that the search has to approve.

use crate::draw::repetition_key;
use cozy_chess::util::parse_san_move;
use cozy_chess::{Board, Color, Move, Square};
use std::collections::HashMap;
use std::sync::{OnceLock, RwLock};

const TEXT: &str = include_str!("../data/book_checked.txt");

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct BookMove {
    pub mv: Move,
    pub suggestion: bool,
}

type Book = HashMap<u64, Vec<BookMove>>;

/// Builds the book, or says which move is illegal.
fn build(text: &str) -> Result<Book, String> {
    let mut book = Book::new();
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        let mut words = line.split_whitespace();
        let side = if words.next() == Some("white") {
            Color::White
        } else {
            Color::Black
        };
        let mut board = Board::default();
        for word in words {
            let san = word.trim_end_matches('?');
            let mv = parse_san_move(&board, san).map_err(|_| format!("{word} in {line}"))?;
            if board.side_to_move() == side {
                let entry = BookMove {
                    mv,
                    suggestion: word.ends_with('?'),
                };
                let moves = book.entry(repetition_key(&board)).or_default();
                if !moves.contains(&entry) {
                    moves.push(entry);
                }
            }
            board.play_unchecked(mv);
        }
    }
    Ok(book)
}

fn current() -> &'static RwLock<Book> {
    static BOOK: OnceLock<RwLock<Book>> = OnceLock::new();
    BOOK.get_or_init(|| RwLock::new(build(TEXT).expect("the built-in book is legal")))
}

/// Uses another book from a file, for comparing books.
pub fn load(path: &str) -> Result<(), String> {
    let text = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
    let book = build(&text)?;
    *current().write().unwrap() = book;
    Ok(())
}

/// Every book move for this position.
pub fn probe(board: &Board) -> Vec<BookMove> {
    let book = current().read().unwrap();
    book.get(&repetition_key(board))
        .cloned()
        .unwrap_or_default()
}

/// Picks one of the moves to play at once. `dice` is any number that varies between games.
/// `scandinavian` 1 or 2 settles the choice between Qa5 and Qd6 in that opening.
pub fn choose(board: &Board, dice: u64, scandinavian: i64) -> Option<Move> {
    let mut sure: Vec<Move> = probe(board)
        .iter()
        .filter(|m| !m.suggestion)
        .map(|m| m.mv)
        .collect();
    let has = |to| sure.iter().any(|m| m.from == Square::D5 && m.to == to);
    if has(Square::A5) && has(Square::D6) && scandinavian != 0 {
        let wanted = if scandinavian == 1 {
            Square::A5
        } else {
            Square::D6
        };
        sure.retain(|m| m.to == wanted);
    }
    (!sure.is_empty()).then(|| sure[(dice % sure.len() as u64) as usize])
}

#[cfg(test)]
mod tests {
    use super::*;

    fn after(moves: &str) -> Board {
        let mut b = Board::default();
        for m in moves.split_whitespace() {
            b.play(parse_san_move(&b, m).unwrap());
        }
        b
    }

    fn sans(b: &Board) -> Vec<String> {
        probe(b)
            .iter()
            .map(|m| cozy_chess::util::display_san_move(b, m.mv).to_string())
            .collect()
    }

    #[test]
    fn main_lines_are_there() {
        assert_eq!(sans(&after("")), ["e4"]);
        assert_eq!(sans(&after("e4 e5 d4 exd4")), ["Qxd4"]);
        assert_eq!(sans(&after("e4 e5 d4 exd4 Qxd4 Nc6")), ["Qe3"]);
        assert_eq!(sans(&after("e4 c5 Nf3 d6 d4 cxd4")), ["Qxd4"]);
        assert_eq!(sans(&after("e4 d5 exd5")), ["Qxd5"]);
    }

    #[test]
    fn suggestions_are_never_played_blindly() {
        let b = after("d4");
        assert!(probe(&b).iter().all(|m| m.suggestion));
        assert_eq!(choose(&b, 0, 0), None);
    }

    #[test]
    fn illegal_books_are_refused() {
        assert!(build("white e4 e5 Ke3").is_err());
        assert!(load("no such file").is_err());
    }

    #[test]
    fn scandinavian_choice() {
        let b = after("e4 d5 exd5 Qxd5 Nc3");
        assert_eq!(choose(&b, 0, 1).unwrap().to, Square::A5);
        assert_eq!(choose(&b, 0, 2).unwrap().to, Square::D6);
        let mixed: Vec<_> = (0..2).map(|d| choose(&b, d, 0).unwrap().to).collect();
        assert_ne!(mixed[0], mixed[1]);
    }

    #[test]
    fn unknown_positions_have_no_moves() {
        assert!(probe(&after("a4 a5 h4 h5")).is_empty());
    }
}
