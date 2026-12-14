#!/usr/bin/env bash
set -euo pipefail
usage() {
    echo "Usage: bash tools/contact_window/run.sh [--before-solver] SERVER SERVER_PACKS GAME_PACKS ID.Replay.Gbx LO_MS HI_MS BUILD..." >&2
    echo "BUILD is a Gearbox revision, REVISION+FILE.patch or a saved .probe file" >&2
    exit 2
}
fail() { echo "$*" >&2; exit 1; }
export STAGE=solver
[[ ${1-} != --before-solver ]] || { STAGE=before-solver; shift; }
(( $# >= 7 )) && [[ $4 == *.Replay.Gbx && $5 =~ ^[0-9]+$ && $6 =~ ^[0-9]+$ ]] && (( 10#$5 <= 10#$6 )) || usage
[[ tools/contact_window/run.sh -ef $0 ]] || fail "Start in tools/replay-validation"
tool=$PWD/tools/contact_window
server=$(realpath -e "$1") server_packs=$(realpath -e "$2") packs=$(realpath -e "$3") input=$(realpath -e "$4")
[[ -f $server && -d $server_packs && -d $packs && -f $input ]] || usage
name=$(basename "$4")
export WINDOW="$((10#$5)) $((10#$6))"
out=$PWD/.cache/contact_window/${name%.Replay.Gbx}-${WINDOW/ /-}
[[ $STAGE == solver ]] || out+=-$STAGE
gearbox=$(git -C "${GEARBOX:-../..}" rev-parse --show-toplevel)
shift 6

# Resolve every build before starting anything.
labels=() commits=() files=()
for build; do
    if [[ $build == *.probe ]]; then
        commit="" file=$(realpath -e "$build") label=$(basename "$build" .probe)
        # An adapter without the log would look like a run without contacts.
        grep -aqF '{"k":"' "$file" || fail "$build isn't a contact window probe"
        saved=solver
        ! grep -aqF '"penetration":' "$file" || saved=before-solver
        [[ $saved == "$STAGE" ]] || fail "$build logs the $saved stage"
    else
        rev=${build%%+*} file=""
        commit=$(git -C "$gearbox" rev-parse --verify --end-of-options "$rev^{commit}")
        label=${commit:0:7}
        if [[ $build == *+* ]]; then
            file=$(realpath -e "${build#*+}")
            label+=-$(basename "$file" .patch)
        fi
    fi
    [[ $label != server && " ${labels[*]-} " != *" $label "* ]] || fail "Two captures would be named $label"
    labels+=("$label") commits+=("$commit") files+=("$file")
done

mkdir -p .cache/contact_window
mkdir "$out"
trap 'echo "Failed, see the logs in $out" >&2' ERR
mkdir -p "$out"/{tmp,server/UserData/Replays/run}
export TMPDIR=$out/tmp DEBUGINFOD_URLS="" PYTHONDONTWRITEBYTECODE=1
export CARGO_TARGET_DIR=$out/target CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0
cp "$server" "$out/server/TrackmaniaServer"
echo "3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779  $out/server/TrackmaniaServer" |
    sha256sum -c --quiet
ln -s "$server_packs" "$out/server/Packs"
replay=$out/server/UserData/Replays/run/$name
cp "$input" "$replay"
(cd "$(dirname "$replay")" && sha256sum -- "$name") | tee "$out/replay.sha256"

# A fresh network namespace has only a loopback interface, which stays down.
(
    cd "$out/server"
    OUT=$out/server.jsonl unshare --user --map-root-user --net bash -c '
        [[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] ||
            { echo "Network is not isolated" >&2; exit 1; }
        exec nice timeout 900 "$@"' private \
        gdb -nx -batch -x "$tool/server.gdb" --args ./TrackmaniaServer /validatepath=run/
) >"$out/server.log" 2>&1
grep -E '"(IsValid|Desc)"' "$out/server.log"
if [[ ! -s $out/server.jsonl ]]; then
    [[ $STAGE == solver ]] || fail "The server ran no vehicle collision step in this window"
    fail "The server solved no vehicle contact in this window. Run it again with --before-solver"
fi

sim=$out/sim
git init -q "$sim"
failed=()
for i in "${!labels[@]}"; do
    label=${labels[i]} commit=${commits[i]} file=${files[i]}
    probe=$out/$label.probe
    if [[ -z $commit ]]; then
        cp "$file" "$probe"
    else
        git -C "$sim" fetch -q --depth 1 "$gearbox" "$commit"
        git -C "$sim" reset -q --hard "$commit"
        git -C "$sim" clean -qfdx
        [[ -z $file ]] || git -C "$sim" apply --index "$file"
        echo "$label is tree $(git -C "$sim" write-tree)" | tee -a "$out/builds.txt"
        python3 -m tools.contact_window.instrument "$sim" "$out/adapter"
        nice cargo +1.99 build -q --offline --release --manifest-path "$out/adapter/Cargo.toml"
        cp "$CARGO_TARGET_DIR/release/tmtas-sim" "$probe"
    fi
    # The probe creates its log at the first record, so start with an empty one.
    : >"$out/$label.jsonl"
    status=0
    OUT=$out/$label.jsonl nice "$probe" "$packs" "$replay" >"$out/$label.json" || status=$?
    echo "$label $(cat "$out/$label.json")"
    {
        if (( status )); then
            echo "PROBE FAILED with exit status $status. The capture may stop early, so missing records prove nothing."
        fi
        compared=0
        python3 -m tools.contact_window.compare "$out/server.jsonl" "$out/$label.jsonl" 2>&1 || compared=$?
        (( compared < 2 ))
    } | tee "$out/$label.txt" || status=1
    (( status == 0 )) || failed+=("$label")
done
(cd "$out" && sha256sum -- *.probe *.jsonl >SHA256SUMS)
echo "Saved in $out"
(( ${#failed[@]} == 0 )) || fail "Failed builds: ${failed[*]}"
