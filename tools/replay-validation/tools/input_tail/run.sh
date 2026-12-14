#!/usr/bin/env bash
set -euo pipefail
from=${4-0} to=${5-999999999}
if (( $# < 3 || $# > 5 )) || [[ $3 != *.Replay.Gbx ]] ||
    ! [[ $from =~ ^(0|[1-9][0-9]{0,8})$ && $to =~ ^(0|[1-9][0-9]{0,8})$ ]] || (( from > to )); then
    echo "Usage: bash tools/input_tail/run.sh SERVER SERVER_PACKS ID.Replay.Gbx [FROM_MS [TO_MS]]" >&2
    exit 2
fi
tool=$(dirname "$(realpath "$0")")
server=$(realpath -e "$1")
packs=$(realpath -e "$2")
input=$(realpath -e "$3")
[[ -f $server && -d $packs && -f $input ]]
name=$(basename "$3")
out=$PWD/.cache/input_tail/${name%.Replay.Gbx}
mkdir -p .cache/input_tail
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
(cd UserData/Replays/run && sha256sum -- "$name") | tee ../replay.sha256

# A fresh network namespace has only a loopback interface, which stays down.
private() {
    unshare --user --map-root-user --net bash -c '
        [[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] ||
            { echo "Network is not isolated" >&2; exit 1; }
        exec nice timeout 900 "$@"' private "$@"
}
(private ./TrackmaniaServer /validatepath=run/) >../plain.json 2>../plain.log
(private gdb -nx -batch -ex "python FROM, TO = $from, $to" -x "$tool/trace.gdb" ./TrackmaniaServer) >../gdb.log 2>&1
cd ..
python3 - <<'PY' | tee report.txt
import json, pathlib
plain, traced, trace = (json.loads(pathlib.Path(p).read_bytes())
                        for p in ("plain.json", "traced.json", "trace.json"))
if plain != traced:
    raise SystemExit("Tracing changed the server's verdict")
if len(plain) != 1 or not plain[0].get("MapUid"):
    raise SystemExit("The server gave no verdict for this replay")
if not trace["ticks"]:
    raise SystemExit("The server played no tick in this window")
[row] = plain
result = row["ValidatedResult"]
print("map", row["MapUid"], "valid" if row["IsValid"] else "rejected",
      *(f"{k} {result[k]}" for k in ("Time", "NbCheckpoints", "NbRespawns") if result))
for c in trace["changes"]:
    print("race {race} hasInput {has} mode {mode} bits {bits:#x} steer {steer:.6f} gas {gas:g} brake {brake:g}"
          .format(mode=c["bits"] & 15, **c))
print(trace["ticks"], "ticks from", trace["first"], "to", trace["last"])
end = trace["changes"][-1]
if not any(end[k] for k in ("bits", "steer", "gas", "brake")):
    print(f"all zero from {end['race']}" if len(trace["changes"]) > 1 else "all zero in the whole window")
PY
echo "Saved in $out"
