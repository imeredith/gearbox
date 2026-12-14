#!/usr/bin/env bash
# Build one survey probe per Gearbox revision, each with its own checkout and Cargo target.
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }
(( $# )) || fail "Usage: bash tools/obstacle_drift/build.sh REVISION[+FILE.patch]..."
[[ tools/obstacle_drift/build.sh -ef $0 ]] || fail "Start in tools/replay-validation"
gearbox=$(git -C "${GEARBOX:-../..}" rev-parse --show-toplevel)
export CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
mkdir -p .cache/obstacle_drift
for build; do
    rev=${build%%+*} patch=""
    commit=$(git -C "$gearbox" rev-parse --verify --end-of-options "$rev^{commit}")
    label=${commit:0:7}
    if [[ $build == *+* ]]; then
        patch=$(realpath -e "${build#*+}")
        label+=-$(basename "$patch" .patch)
    fi
    out=$PWD/.cache/obstacle_drift/$label
    mkdir "$out"
    mkdir "$out/target"
    git init -q "$out/src"
    git -C "$out/src" fetch -q --depth 1 "$gearbox" "$commit"
    git -C "$out/src" reset -q --hard "$commit"
    [[ -z $patch ]] || git -C "$out/src" apply --index "$patch"
    # Uninstrumented sources. The body audit saves this line as the probe's commit.
    echo "$commit tree $(git -C "$out/src" write-tree)" >"$out/commit"
    python3 -m tools.obstacle_drift.instrument "$out/src" "$out/adapter"
    TMPDIR=$out/target nice cargo +1.99 build -q --offline --release \
        --target-dir "$out/target" --manifest-path "$out/adapter/Cargo.toml"
    cp "$out/target/release/tmtas-sim" "$out/sim"
    sha256sum <"$out/sim" | cut -d" " -f1 >"$out/probe.sha256"
    echo "$out"
done
