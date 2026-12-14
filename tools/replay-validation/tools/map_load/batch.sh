#!/usr/bin/env bash
set -euo pipefail
cache=tools/map_load/.cache
mkdir -p "$cache"
exec 9>"$cache/map-load.lock"
flock -n 9 || { echo "Map batch already running" >&2; exit 1; }
files=${MAP_FILES:?Set MAP_FILES to the local map directory}
packs=${PACKS:?Set PACKS to the local Packs directory}
for dir in "$files" "$packs"; do
  [[ -d $dir ]] || { echo "Missing directory: $dir" >&2; exit 1; }
done
options=()
if [[ ${1:-} == --incremental ]]; then
  shift
  options=(--cache "$cache/checked.sqlite3")
fi
work=$(mktemp -d "$cache/batch.XXXXXXXX")
cp tools/map_load/exclusions.jsonl "$work/server.jsonl"
if [[ -n ${SERVER_REFERENCE:-} ]]; then
  cat "$SERVER_REFERENCE" >> "$work/server.jsonl"
fi
nice python3 tools/map_load/snapshot.py "$files" "$work/server.jsonl" > "$work/maps.jsonl"

revision=$(git -C ../.. rev-parse HEAD)
gb=$cache/gearbox-$revision
if [[ ! -d $gb ]]; then
  nice git clone --quiet --no-hardlinks --no-checkout ../.. "$work/clone"
  git -C "$work/clone" checkout --quiet --detach "$revision"
  mv "$work/clone" "$gb"
fi
[[ $(git -C "$gb" rev-parse HEAD) == "$revision" ]]
mkdir -p "$gb/packages/world/examples"
cmp -s tools/map_load/map_load.rs "$gb/packages/world/examples/map_load.rs" ||
  cp tools/map_load/map_load.rs "$gb/packages/world/examples/"
CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 nice cargo +stable build --offline --locked --release \
  --target-dir "$gb/target" --manifest-path "$gb/Cargo.toml" -p gearbox-world --example map_load
jq -s '[.[]|select(.skip=="unofficial_car")|{mapId,playerModel}] |
  {count:length, maps:.}' "$work/maps.jsonl" | tee "$work/out-of-scope.json"
nice python3 tools/map_load/report.py "${options[@]}" "$work/maps.jsonl" \
  "$gb/target/release/examples/map_load" "$packs" "$files" "$@" > "$work/report.partial"
mv "$work/report.partial" "$work/report.jsonl"
jq -c 'del(.relatedReplayIds)' "$work/report.jsonl" > "$work/map-results.jsonl"
jq -c 'select(.stage=="uid_mismatch")' "$work/map-results.jsonl" > "$work/uid-mismatches.jsonl"
jq -c 'select(.stage!="ok" and .stage!="uid_mismatch")' "$work/map-results.jsonl" > "$work/map-failures.jsonl"
jq -c 'select(.stage!="uid_mismatch" and .relatedReplayIds==[])|del(.relatedReplayIds)' "$work/report.jsonl" > "$work/no-replays.jsonl"
jq -c 'select(.relatedReplayIds|length>0)|{mapId,mapUid,relatedReplayIds}' "$work/report.jsonl" > "$work/replay-links.jsonl"
jq -s '{checked:length, reused:map(select(.reused))|length}' "$work/report.jsonl"
echo "$work"
jq -r '[.mode,.stage,.error] | @tsv' "$work/report.jsonl" | sort | uniq -c | sort -nr

# Scan the maps independently of the loader, which may accept a map with missing items.
mkdir -p "$gb/packages/packs/examples"
cmp -s tools/map_load/missing_items.rs "$gb/packages/packs/examples/missing_items.rs" ||
  cp tools/map_load/missing_items.rs "$gb/packages/packs/examples/"
CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 nice cargo +stable build --offline --locked --release \
  --target-dir "$gb/target" --manifest-path "$gb/Cargo.toml" -p gearbox-packs --example missing_items
jq -r 'select(.skip==null)|.path' "$work/maps.jsonl" |
  nice "$gb/target/release/examples/missing_items" "$packs" > "$work/missing-items.partial"
mv "$work/missing-items.partial" "$work/missing-items.jsonl"
jq -s '{missingItems: (map(.result)|group_by(.)|map({(.[0]): length})|add)}' "$work/missing-items.jsonl"
