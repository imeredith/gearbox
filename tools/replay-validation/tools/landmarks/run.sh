#!/usr/bin/env bash
set -euo pipefail
usage() {
    echo "Usage: bash tools/landmarks/run.sh BUILD PACKS FILE.Map.Gbx|FILE.Replay.Gbx..." >&2
    echo "BUILD is a Gearbox revision, REVISION+FILE.patch or a saved .probe file" >&2
    exit 2
}
fail() { echo "$*" >&2; exit 1; }
(( $# >= 3 )) || usage
[[ tools/landmarks/run.sh -ef $0 ]] || fail "Start in tools/replay-validation"
tool=$PWD/tools/landmarks
build=$1 packs=$(realpath -e "$2")
[[ -d $packs ]] || usage
shift 2
inputs=()
for file; do
    [[ $file == *.[Mm]ap.[Gg]bx || $file == *.[Rr]eplay.[Gg]bx ]] || fail "$file is neither a .Map.Gbx nor a .Replay.Gbx"
    inputs+=("$(realpath -e "$file")")
done
[[ ${JOBS:-1} =~ ^[12]$ ]] || fail "JOBS must be 1 or 2"

if [[ $build == *.probe ]]; then
    commit="" file=$(realpath -e "$build") label=$(basename "$build" .probe)
    grep -aqF "usage: landmarks PACKS" "$file" || fail "$build isn't a landmark probe"
else
    gearbox=$(git -C "${GEARBOX:-../..}" rev-parse --show-toplevel)
    rev=${build%%+*} file=""
    commit=$(git -C "$gearbox" rev-parse --verify --end-of-options "$rev^{commit}")
    label=${commit:0:7}
    if [[ $build == *+* ]]; then
        file=$(realpath -e "${build#*+}")
        label+=-$(basename "$file" .patch)
    fi
fi
out=${OUT:-$PWD/.cache/landmarks/$label}
mkdir -p "$(dirname "$out")"
mkdir "$out" # never reuse a folder
trap 'echo "Failed, see $out" >&2' ERR
# The checkout and Cargo target are disposable.
trap 'rm -rf "$out"/{sim,target,tmp}' EXIT
mkdir -p "$out/tmp"
export TMPDIR=$out/tmp PYTHONDONTWRITEBYTECODE=1
export CARGO_TARGET_DIR=$out/target CARGO_BUILD_JOBS=${JOBS:-1} CARGO_INCREMENTAL=0

probe=$out/$label.probe
if [[ -z $commit ]]; then
    cp "$file" "$probe"
else
    sim=$out/sim
    git init -q "$sim"
    git -C "$sim" fetch -q --depth 1 "$gearbox" "$commit"
    git -C "$sim" reset -q --hard "$commit"
    [[ -z $file ]] || git -C "$sim" apply --index "$file"
    echo "$label is tree $(git -C "$sim" write-tree)" | tee "$out/builds.txt"
    mkdir -p "$sim/packages/run/examples"
    cp "$tool/probe.rs" "$sim/packages/run/examples/landmarks.rs"
    # Build in the checkout, so that its rust-toolchain.toml applies.
    (cd "$sim" && nice cargo build -q --offline --locked --release -p gearbox-run --example landmarks </dev/null) ||
        fail "$label doesn't build the landmark probe. A revision needs recorded starts (56f8ba8 or later)"
    cp "$CARGO_TARGET_DIR/release/examples/landmarks" "$probe"
    rm -rf "$sim" "$CARGO_TARGET_DIR"
fi

(cd "$(dirname "${inputs[0]}")" && sha256sum -- "${inputs[@]}") >"$out/inputs.sha256"
status=0
nice "$probe" "$packs" "${inputs[@]}" >"$out/landmarks.jsonl" 2>"$out/probe.log" || status=$?
(cd "$out" && sha256sum -- "$label.probe" landmarks.jsonl >SHA256SUMS)
(( status == 0 )) || fail "The probe failed with exit status $status: $(tail -n 1 "$out/probe.log")"
reported=0
python3 -m tools.landmarks.report "$out/landmarks.jsonl" | tee "$out/landmarks.txt" || reported=$?
echo "Saved in $out"
exit "$reported"
