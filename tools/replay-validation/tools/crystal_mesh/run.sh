#!/usr/bin/env bash
set -euo pipefail
usage() {
    echo "Usage: bash tools/crystal_mesh/run.sh SERVER SERVER_PACKS GAME_PACKS ID.Replay.Gbx BUILD..." >&2
    echo "BUILD is a Gearbox revision, REVISION+FILE.patch or a saved .probe file" >&2
    exit 2
}
fail() { echo "$*" >&2; exit 1; }
(( $# >= 5 )) && [[ $4 == *.Replay.Gbx ]] || usage
[[ tools/crystal_mesh/run.sh -ef $0 ]] || fail "Start in tools/replay-validation"
tool=$PWD/tools/crystal_mesh
server=$(realpath -e "$1") server_packs=$(realpath -e "$2") packs=$(realpath -e "$3") input=$(realpath -e "$4")
[[ -f $server && -d $server_packs && -d $packs && -f $input ]] || usage
name=$(basename "$4")
out=$PWD/.cache/crystal_mesh/${name%.Replay.Gbx}
gearbox=$(git -C "${GEARBOX:-../..}" rev-parse --show-toplevel)
shift 4

# Resolve every build before starting anything.
labels=() commits=() files=()
for build; do
    if [[ $build == *.probe ]]; then
        commit="" file=$(realpath -e "$build") label=$(basename "$build" .probe)
        # Another adapter would look like a map without crystals.
        grep -aqF CRYSTAL_MESH_DIR "$file" || fail "$build isn't a crystal mesh probe"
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

mkdir -p .cache/crystal_mesh
mkdir "$out"
trap 'echo "Failed, see the logs in $out" >&2' ERR
mkdir -p "$out"/{tmp,run/UserData/Replays/run,meshes/server}
export TMPDIR=$out/tmp DEBUGINFOD_URLS="" PYTHONDONTWRITEBYTECODE=1
export CARGO_TARGET_DIR=$out/target CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0
cp "$server" "$out/run/TrackmaniaServer"
echo "3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779  $out/run/TrackmaniaServer" |
    sha256sum -c --quiet
ln -s "$server_packs" "$out/run/Packs"
replay=$out/run/UserData/Replays/run/$name
cp "$input" "$replay"
(cd "$(dirname "$replay")" && sha256sum -- "$name") | tee "$out/replay.sha256"

# A fresh network namespace has only a loopback interface, which stays down.
private() {
    unshare --user --map-root-user --net bash -c '
        [[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] ||
            { echo "Network is not isolated" >&2; exit 1; }
        exec nice timeout 900 "$@"' private "$@"
}
(
    cd "$out/run"
    OUT=$out/meshes/server private \
        gdb -nx -batch -x "$tool/server.gdb" --args ./TrackmaniaServer /validatepath=run/
) >"$out/server.log" 2>&1
grep '^server meshes' "$out/server.log"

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
        python3 -m tools.crystal_mesh.instrument "$sim" "$out/adapter"
        nice cargo +1.99 build -q --offline --release --manifest-path "$out/adapter/Cargo.toml"
        cp "$CARGO_TARGET_DIR/release/tmtas-sim" "$probe"
    fi
    mkdir "$out/meshes/$label"
    status=0
    # Gearbox keeps only four block catalogs, so don't push out those of other builds.
    XDG_CACHE_HOME=$PWD/.cache/crystal_mesh/catalogs CRYSTAL_MESH_DIR=$out/meshes/$label \
        private "$probe" "$packs" "$replay" >"$out/$label.log" 2>&1 || status=$?
    echo "$label $(cat "$out/$label.log")"
    {
        if (( status )); then
            echo "PROBE FAILED with exit status $status. Later meshes are missing, so this isn't a complete comparison."
        fi
        compared=0
        python3 -m tools.crystal_mesh.compare "$out/meshes/server" "$out/meshes/$label" 2>&1 || compared=$?
        (( compared < 2 ))
    } | tee "$out/$label.txt" || status=1
    (( status == 0 )) || failed+=("$label")
done
(cd "$out" && sha256sum -- *.probe >SHA256SUMS)
echo "Saved in $out"
(( ${#failed[@]} == 0 )) || fail "Failed builds: ${failed[*]}"
