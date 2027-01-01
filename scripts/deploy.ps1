# Builds the engine for this laptop's CPU, checks it, and puts it where the bot uses it.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
$env:RUSTFLAGS = '-C target-cpu=native'
$env:CARGO_TARGET_DIR = "$root\target-native"
$ErrorActionPreference = 'Continue'
cargo build --release --features pext
if ($LASTEXITCODE) { 'Build failed'; exit 1 }
$ErrorActionPreference = 'Stop'
$new = "$root\target-native\release\queen-engine.exe"
$live = Join-Path (Split-Path $root -Parent) 'queen-tools\live'
New-Item -ItemType Directory -Force $live | Out-Null
"native build: $(& $new bench)"
try { Copy-Item $new "$live\queen-engine.exe" -Force }
catch { 'The bot is using the engine. Run scripts\stop.ps1 first, then deploy again.'; exit 1 }
"Deployed to $live\queen-engine.exe"
