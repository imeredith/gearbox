#!/usr/bin/env bash
set -euo pipefail
usage() {
    echo "Usage: bash tools/waypoint_spawn/run.sh SERVER SERVER_PACKS ID.Map.Gbx BUILD..." >&2
    echo "BUILD is a Gearbox revision, REVISION+FILE.patch or a saved .probe file" >&2
    exit 2
}
fail() { echo "$*" >&2; exit 1; }
(( $# >= 4 )) && [[ $3 == *.Map.Gbx ]] || usage
[[ tools/waypoint_spawn/run.sh -ef $0 ]] || fail "Start in tools/replay-validation"
tool=$PWD/tools/waypoint_spawn
server=$(realpath -e "$1") server_packs=$(realpath -e "$2") input=$(realpath -e "$3")
[[ -f $server && -d $server_packs && -f $input ]] || usage
[[ ${JOBS:-1} =~ ^[12]$ ]] || fail "JOBS must be 1 or 2"
[[ ${SETTLE:-10} =~ ^[0-9]{1,3}$ ]] || fail "SETTLE must be a number of seconds"
name=$(basename "$3")
out=$PWD/.cache/waypoint_spawn/${name%.Map.Gbx}
gearbox=$(git -C "${GEARBOX:-../..}" rev-parse --show-toplevel)
shift 3

# Resolve every build before starting anything.
labels=() commits=() files=()
for build; do
    if [[ $build == *.probe ]]; then
        commit="" file=$(realpath -e "$build") label=$(basename "$build" .probe)
        grep -aqF "usage: waypoint_spawn MAP.Map.Gbx" "$file" || fail "$build isn't a waypoint spawn probe"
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

mkdir -p .cache/waypoint_spawn
mkdir "$out" # never reuse a folder
trap 'echo "Failed, see the logs in $out" >&2' ERR
# The server copy, checkout and Cargo target are disposable.
trap 'rm -rf "$out"/{run,sim,target,tmp}' EXIT
mkdir -p "$out"/{tmp/xdg,run/UserData/{Config,Maps/MatchSettings}}
export TMPDIR=$out/tmp XDG_CACHE_HOME=$out/tmp/xdg DEBUGINFOD_URLS="" PYTHONDONTWRITEBYTECODE=1
export CARGO_TARGET_DIR=$out/target CARGO_BUILD_JOBS=${JOBS:-1} CARGO_INCREMENTAL=0

# A fresh network namespace has only a loopback interface. Cargo builds outside it, offline.
private() {
    unshare --user --map-root-user --net --pid --fork --mount-proc --kill-child bash -c '
        [[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] ||
            { echo "Network is not isolated" >&2; exit 1; }
        exec nice timeout 900 "$@"' private "$@"
}

# Build every probe first, so a revision that doesn't build fails before the server runs.
sim=$out/sim
for i in "${!labels[@]}"; do
    label=${labels[i]} commit=${commits[i]} file=${files[i]}
    probe=$out/$label.probe
    if [[ -z $commit ]]; then
        cp "$file" "$probe"
        continue
    fi
    [[ -d $sim ]] || git init -q "$sim"
    git -C "$sim" fetch -q --depth 1 "$gearbox" "$commit"
    git -C "$sim" reset -q --hard "$commit"
    git -C "$sim" clean -qfdx
    [[ -z $file ]] || git -C "$sim" apply --index "$file"
    echo "$label is tree $(git -C "$sim" write-tree)" | tee -a "$out/builds.txt"
    mkdir -p "$sim/packages/packs/examples"
    cp "$tool/probe.rs" "$sim/packages/packs/examples/waypoint_spawn.rs"
    # Build in the checkout, so that its rust-toolchain.toml applies.
    (cd "$sim" && nice cargo build -q --offline --locked --release -p gearbox-packs --example waypoint_spawn </dev/null) ||
        fail "$label doesn't build. A revision needs gearbox_packs::spawn::{item_landmark, item_waypoint_tag}"
    cp "$CARGO_TARGET_DIR/release/examples/waypoint_spawn" "$probe"
done
rm -rf "$sim" "$CARGO_TARGET_DIR"

run=$out/run
cp "$server" "$run/TrackmaniaServer"
echo "3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779  $run/TrackmaniaServer" | sha256sum -c --quiet
ln -s "$server_packs" "$run/Packs"
map=$run/UserData/Maps/$name
cp "$input" "$map"
(cd "$(dirname "$map")" && sha256sum -- "$name") | tee "$out/map.sha256"
cat >"$run/UserData/Config/dedicated_cfg.txt" <<'X'
<?xml version="1.0" encoding="utf-8" ?>
<dedicated>
 <authorization_levels><level><name>SuperAdmin</name><password>local</password></level></authorization_levels>
 <masterserver_account><login></login><password></password></masterserver_account>
 <server_options><name>offline</name><max_players>1</max_players></server_options>
 <system_config><title>Trackmania</title><server_port>2350</server_port><xmlrpc_port>5000</xmlrpc_port></system_config>
</dedicated>
X
cat >"$run/UserData/Maps/MatchSettings/waypoint_spawn.txt" <<X
<?xml version="1.0" encoding="utf-8" ?>
<playlist>
 <gameinfos><game_mode>0</game_mode><script_name>Trackmania/TM_TimeAttack_Online.Script.txt</script_name></gameinfos>
 <startindex>0</startindex>
 <map><file>$name</file></map>
</playlist>
X

echo "settle ${SETTLE:-10} s" >"$out/settle.txt"
(cd "$run" && OUT=$out/server.jsonl LIVE=$out/tmp/live.jsonl STOP=$out/tmp/stop private bash "$tool/server.sh" "$tool/trace.gdb") \
    >"$out/server.log" 2>&1 || true
grep -hE "Loading map|Load succeeds|ailed" "$run"/Logs/Console*.txt >"$out/console.txt" || true
cat "$out/console.txt"
grep -q "Load succeeds" "$out/console.txt" && ! grep -q "ailed" "$out/console.txt" ||
    fail "The server didn't load the map, see $out/console.txt and server.log"
[[ -s $out/server.jsonl ]] || fail "Incomplete server trace, see $out/server.log"
(cd "$out" && sha256sum -- server.jsonl >>SHA256SUMS)

failed=()
for label in "${labels[@]}"; do
    status=0
    private "$out/$label.probe" "$map" >"$out/$label.jsonl" 2>"$out/$label.log" || status=$?
    {
        (( status == 0 )) || echo "PROBE FAILED with exit status $status: $(tail -n 1 "$out/$label.log")"
        compared=0
        python3 -m tools.waypoint_spawn.compare "$out/server.jsonl" "$out/$label.jsonl" 2>&1 || compared=$?
        (( status == 0 && compared == 0 ))
    } | tee "$out/$label.txt" || failed+=("$label")
done
(cd "$out" && sha256sum -- *.probe >>SHA256SUMS)
echo "Saved in $out"
(( ${#failed[@]} == 0 )) || fail "Builds that don't match: ${failed[*]}"
