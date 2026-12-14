#!/bin/bash
set -euo pipefail
# Run in tools/replay-validation. Only the fresh archive is instrumented.
work=$(realpath "${1:?usage: build.sh WORK [GEARBOX]}")
src=$(realpath "${2:-../..}")
test "$(git -C "$src" rev-parse --show-toplevel)" = "$src"
status=$(git -C "$src" status --porcelain)
test -z "$status" || { echo "dirty Gearbox checkout" >&2; exit 1; }
case "$work/" in "$src/"*) echo "use a private work directory outside Gearbox" >&2; exit 1;; esac
commit=$(git -C "$src" rev-parse HEAD)
mkdir -p "$work"
exec 9>"$work/.build.lock"
flock -n 9
build=$(mktemp -d "$work/build.XXXXXXXX")
mkdir "$build/src" "$build/probe" "$build/probe/src"
git -C "$src" archive "$commit" | tar -x -C "$build/src"
python3 -B - "$build" <<'PY'
from pathlib import Path
import sys
from tmtasengine.qualify import adapter_source

build = Path(sys.argv[1])
manifest, source = adapter_source(build / "src")
if "replay.embedded_map()" not in source or "record.open_for_validation(" not in source:
    sys.exit("Gearbox validation playback required")
(build / "probe/Cargo.toml").write_text(manifest)
(build / "probe/src/main.rs").write_text(source)

path = build / "src/packages/engine/src/dyna/mod.rs"
code = path.read_text()
marker = "    }\n\n    pub fn update("
if code.count(marker) != 1:
    sys.exit("unexpected Dyna implementation")
path.write_text(code.replace(marker, Path("tools/body_audit/hook.rs").read_text()+marker))
PY
export CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 CARGO_TARGET_DIR="$work/target"
nice cargo +1.99 build --offline --release --manifest-path "$build/probe/Cargo.toml"
cp "$work/target/release/tmtas-sim" "$build/sim"
sha256sum < "$build/sim" | cut -d" " -f1 > "$build/probe.sha256"
echo "$commit" > "$build/commit"
echo "$build"
