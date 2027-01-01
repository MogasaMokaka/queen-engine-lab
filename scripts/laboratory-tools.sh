#!/usr/bin/env bash
# Builds both engines of the laboratory in the same way, and fetches the match program: laboratory-tools.sh LIVE
# LIVE is a copy of the branch main: the engine that is live now. Here is the one with the new ideas.
set -euo pipefail
LIVE="$(cd "$1" && pwd)"; HERE="$PWD"; T="$HOME/laboratory-tools"
mkdir -p "$T/builds" "$T/fastchess/linux"
rustup toolchain install 1.101.0 --profile minimal --component llvm-tools >/dev/null
export RUSTUP_TOOLCHAIN=1.101.0
merge="$(find "$(rustc --print sysroot)" -name llvm-profdata | head -1)"
net="$(ls "$LIVE"/cloud/results/network/network-*.nn | sort -V | tail -1)"

engine() { # FOLDER NAME: the same two steps as scripts/cloud-tools.sh
  cd "$1"
  rm -rf target/counts
  RUSTFLAGS="-C target-cpu=x86-64-v3 -Cprofile-generate=$PWD/target/counts" CARGO_TARGET_DIR=target/count \
    cargo build --release --features pext -q --bin queen-engine
  target/count/release/queen-engine bench 14
  target/count/release/queen-engine bench 14 "$net"
  "$merge" merge -o target/merged.profdata target/counts
  RUSTFLAGS="-C target-cpu=x86-64-v3 -Cprofile-use=$PWD/target/merged.profdata" CARGO_TARGET_DIR=target/fast \
    cargo build --release --features pext -q --bin queen-engine
  cp target/fast/release/queen-engine "$T/builds/$2.exe"
}
engine "$LIVE" live & one=$!
engine "$HERE" laboratory & two=$!
wait $one; wait $two
# With everything switched off both must play the same moves, also with a network.
for with in "" "$net"; do
  a="$("$T/builds/live.exe" bench 12 $with | tail -1 | cut -d' ' -f1)"
  b="$("$T/builds/laboratory.exe" bench 12 $with | tail -1 | cut -d' ' -f1)"
  echo "bench $with: live $a, laboratory $b"
  [ "$a" = "$b" ] || { echo "switched off, the laboratory's engine plays other moves"; exit 1; }
done
for i in 1 2 3; do for e in live laboratory; do echo "$e $("$T/builds/$e.exe" bench 14 "$net" | tail -1)"; done; done

cd "$(mktemp -d)"
curl -sfL --retry 5 -o f.tar https://github.com/Disservin/fastchess/releases/download/v1.8.3-alpha/fastchess-linux-x86-64.tar
echo "7ab4879eda78de88f210d87c04c65f9ea274d20e18d4f1745c6a3ddd8ef35d7e  f.tar" | sha256sum -c
tar xf f.tar
cp "$(find . -name fastchess -type f | head -1)" "$T/fastchess/linux/fastchess.exe"
chmod +x "$T"/*/*.exe "$T"/*/*/*.exe
