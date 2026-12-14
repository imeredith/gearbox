#!/usr/bin/env bash
# Scan maps and replays for crystal modifiers that refer to unused groups.
# Usage: run.sh ENGINE_CHECKOUT OUTPUT_FOLDER < LIST_OF_FILES
set -euo pipefail
(( $# == 2 )) || { sed -n '2,3p' "$0" >&2; exit 2; }
tool=$(dirname "$(realpath "$0")")
engine=$(realpath -e "$1")
[[ ${JOBS:-2} =~ ^[1-9][0-9]*$ ]] || { echo "JOBS must be a positive integer" >&2; exit 2; }
mkdir -- "$2" # never reuse a folder
out=$(realpath "$2")
base=07bec330eedb6e79763d546a78d951d10c5207fa
git clone -q --no-hardlinks --no-checkout "$engine" "$out/engine"
git -C "$out/engine" checkout -q "${REVISION:-$base}"
git -C "$out/engine" apply --index "${PATCH:-$tool/record.patch}"
mkdir -p "$out/engine/packages/packs/examples"
cp "$tool/crystal_groups.rs" "$out/engine/packages/packs/examples/"
# Run in the checkout, so that its rust-toolchain.toml applies.
(cd "$out/engine" && CARGO_TARGET_DIR=$out/target CARGO_INCREMENTAL=0 nice -n 19 cargo build -q -j "${JOBS:-2}" \
    --offline --locked --release -p gearbox-packs --example crystal_groups </dev/null)
mv "$out/target/release/examples/crystal_groups" "$out/scan"
(cd "$out/engine" && cargo clean --target-dir "$out/target")
ionice -c3 nice -n 19 "$out/scan" "${JOBS:-2}" ${LAYERS_ONLY:+--layers-only} >"$out/scan.jsonl"
python3 -I "$tool/report.py" "$out/scan.jsonl" >"$out/report.json"
echo "Saved $out/report.json"
