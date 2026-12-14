#!/usr/bin/env bash
set -euo pipefail
if (( $# != 4 )); then
    echo "Usage: bash tools/turnstile/run.sh SERVER SERVER_PACKS GAME_PACKS REPLAY" >&2
    exit 2
fi
root=$(realpath ../..)
tool=$PWD/tools/turnstile
server=$(realpath -e "$1")
packs=$(realpath -e "$2")
game=$(realpath -e "$3")
input=$(realpath -e "$4")
[[ -f $server && -d $packs && -d $game && -f $input ]]
cache=$PWD/.cache/turnstile
mkdir -p .cache
mkdir "$cache"
mkdir -p "$cache"/{probe/src,server/UserData/Replays/run,tmp}
export TMPDIR=$cache/tmp DEBUGINFOD_URLS=""
export CARGO_TARGET_DIR=$cache/target CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0
cp "$server" "$cache/server/TrackmaniaServer"
ln -s "$packs" "$cache/server/Packs"
replay=$cache/server/UserData/Replays/run/233624.Replay.Gbx
cp "$input" "$replay"
(
    cd "$cache/server"
    sha256sum -c <<'HASH'
3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779  TrackmaniaServer
a4b31ec97fdff8c774c5b0d6b23e760ac5000906da9ed2ff216b726f19994897  UserData/Replays/run/233624.Replay.Gbx
HASH
    time nice gdb -nx -batch -x "$tool/window.gdb" \
        --args ./TrackmaniaServer /validatepath=run/ |
        grep -E '^(929|contact |input |point |slot |other |next |weight |solve |row |vx |pass |exit |  "Desc")' >../server.log
)
base=a00b0b52d2f1d6790a483b2841b6ebf37091cd14
candidate_tree=f89c78e4f8df23b87f7a3b444bbe8dbe564e8281
git clone -q --no-hardlinks --no-checkout "$root" "$cache/sim"
git -C "$cache/sim" checkout -q --detach "$base"
test "$(git -C "$cache/sim" rev-parse HEAD)" = "$base"
git -C "$cache/sim" apply "$PWD/tools/turnstile/probe.patch"
sed -E 's@gearbox-([a-z]+) = .*@gearbox-\1 = { path = "../sim/packages/\1" }@' \
    tools/sim/Cargo.toml >"$cache/probe/Cargo.toml"
sed 's/{Map, Replay}/Replay/;s/Map::parse(.*$/replay.embedded_map()/;s/record.open(/record.open_for_validation(/' \
    tools/sim/src/main.rs >"$cache/probe/src/main.rs"
grep -Fq 'record.open_for_validation(' "$cache/probe/src/main.rs"
grep -Fq 'replay.embedded_map()' "$cache/probe/src/main.rs"
for rev in before after; do
    if [[ $rev == after ]]; then
        git -C "$cache/sim" apply --index "$tool/obstacles.patch"
        test "$(git -C "$cache/sim" write-tree)" = "$candidate_tree"
    fi
    time nice cargo +1.99 build --offline --release --manifest-path "$cache/probe/Cargo.toml"
    cp "$CARGO_TARGET_DIR/release/tmtas-sim" "$cache/$rev-sim"
    time nice "$cache/$rev-sim" "$game" \
        "$replay" >"$cache/$rev.json" 2>"$cache/$rev.trace"
done
python3 tools/turnstile/compare.py "$cache" | tee "$cache/comparison.txt"
du -sh "$cache"
