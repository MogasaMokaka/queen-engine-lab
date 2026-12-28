fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("bench") => {
            let depth = args.get(1).and_then(|d| d.parse().ok()).unwrap_or(12);
            queen_engine::uci::bench(depth);
        }
        _ => queen_engine::uci::run(),
    }
}
