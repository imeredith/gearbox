#!/usr/bin/env bash
set -euo pipefail
if (( $# != 3 )) || [[ $3 != *.Replay.Gbx ]]; then
    echo "Usage: bash tools/respawn/run.sh SERVER SERVER_PACKS ID.Replay.Gbx" >&2
    exit 2
fi
tool=$(dirname "$(realpath "$0")")
server=$(realpath -e "$1")
packs=$(realpath -e "$2")
input=$(realpath -e "$3")
[[ -f $server && -d $packs && -f $input ]]
name=$(basename "$3")
out=$PWD/.cache/respawn/${name%.Replay.Gbx}
mkdir -p .cache/respawn
mkdir "$out"
trap 'echo "Failed, see the logs in $out" >&2' ERR
mkdir -p "$out"/{server/UserData/Replays/run,tmp}
export TMPDIR=$out/tmp DEBUGINFOD_URLS=""
cp "$server" "$out/server/TrackmaniaServer"
ln -s "$packs" "$out/server/Packs"
cp "$input" "$out/server/UserData/Replays/run/$name"
cd "$out/server"
echo "3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779  TrackmaniaServer" |
    sha256sum -c
(cd UserData/Replays/run && sha256sum -- "$name") >../replay.sha256

# A fresh network namespace has only a loopback interface, which stays down.
private() {
    unshare --user --map-root-user --net bash -c '
        [[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] ||
            { echo "Network is not isolated" >&2; exit 1; }
        exec nice timeout 900 "$@"' private "$@"
}
private ./TrackmaniaServer /validatepath=run/ >../plain.json 2>../plain.log
private gdb -nx -batch -x "$tool/trace.gdb" ./TrackmaniaServer >../gdb.log 2>&1
python3 "$tool/check.py" "$out" | tee "$out/report.txt"
