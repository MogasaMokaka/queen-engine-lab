#!/usr/bin/env bash
# Builds and fetches what the tests on GitHub need, into ~/queen-tools. Linux only.
# The programs keep their Windows names, so the test code is the same on both systems.
set -euo pipefail
T="$HOME/queen-tools"
mkdir -p "$T/builds" "$T/fastchess/linux" "$T/stockfish/linux"

rustup toolchain install 1.101.0 --profile minimal --component llvm-tools >/dev/null
export RUSTUP_TOOLCHAIN=1.101.0
# Every machine must run it, whatever its processor: not "native" as on the laptop.
FLAGS="-C target-cpu=x86-64-v3"
build() { RUSTFLAGS="$FLAGS $1" CARGO_TARGET_DIR="target/$2" cargo build --release --features pext -q "${@:3}"; }

# In two steps as lab/build.py does it: same moves, faster.
build "-Cprofile-generate=$PWD/target/counts" count --bin queen-engine
target/count/release/queen-engine bench 14
# The network's code counts too, or the build would only be fast without it.
net=$(ls cloud/results/network/network-*.nn 2>/dev/null | sort -V | tail -1 || true)
[ -z "$net" ] || target/count/release/queen-engine bench 14 "$net"
"$(find "$(rustc --print sysroot)" -name llvm-profdata | head -1)" merge -o target/merged.profdata target/counts
build "-Cprofile-use=$PWD/target/merged.profdata" fast --bin queen-engine
build "" tools --bins
nodes=$(target/fast/release/queen-engine bench 12 | tail -1 | cut -d' ' -f1)
echo "bench: $nodes"
# The number of positions in this fixed search: the engine must play as on the laptop.
[ "$nodes" = "860754" ] || { echo "this engine plays other moves than the laptop's"; exit 1; }
cp target/fast/release/queen-engine "$T/builds/base-5.exe"
for p in datagen trainer trainer_wide teacher tune; do cp "target/tools/release/$p" "$T/builds/$p.exe"; done

cd "$(mktemp -d)"
curl -sfL --retry 5 -o f.tar https://github.com/Disservin/fastchess/releases/download/v1.8.3-alpha/fastchess-linux-x86-64.tar
echo "7ab4879eda78de88f210d87c04c65f9ea274d20e18d4f1745c6a3ddd8ef35d7e  f.tar" | sha256sum -c
tar xf f.tar
cp "$(find . -name fastchess -type f | head -1)" "$T/fastchess/linux/fastchess.exe"
# Stockfish is a separate program: an opponent and a teacher. Nothing of it is in our engine.
curl -sfL --retry 5 -o s.tgz https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-linux-x86-64-universal.tar.gz
echo "9defc0d4e55d49c65a6d042f3e571a39fcea499ade6dbe741b53b8c65e03611f  s.tgz" | sha256sum -c
tar xf s.tgz
cp "$(find . -type f -name 'stockfish*' -perm -u+x -size +1M | head -1)" "$T/stockfish/linux/stockfish.exe"
chmod +x "$T"/*/*.exe "$T"/*/*/*.exe
echo -e "uci\nquit" | "$T/stockfish/linux/stockfish.exe" | head -2
"$T/fastchess/linux/fastchess.exe" --version
