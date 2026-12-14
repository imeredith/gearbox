# Offline TMX map coverage

Run from `tools/replay-validation` inside a Gearbox Git checkout. Install
Python 3.10+, jq, flock, Git and Rust stable via rustup. Cargo needs the
locked workspace dependencies cached locally for the offline build.
The script clones the committed Gearbox HEAD two directories above into
`tools/map_load/.cache/gearbox-<commit>` and builds the example there.
Local uncommitted engine edits are ignored. Leave this private clone
untouched. The example opens Packs once per process, parses each map,
prepares the world and opens a default session. It does not drive or
validate replays. Loader success alone never qualifies a replay fix.

## Watch new downloads

After building the map loader, run this from the same directory as the batch command.
Choose a future UTC deadline. Without a deadline the command checks the directory once.

```sh
python3 -m tools.map_load.follow --files /path/to/archive/files \
  --probe /path/to/target/release/examples/map_load --packs /path/to/Packs \
  --reference /path/to/server.jsonl --output live-maps.jsonl \
  --follow-until 2026-12-15T07:15:00Z
```

The watcher reads complete map files every 30 seconds between passes, independently
of replay availability. It rechecks load failures and prints their IDs. The JSONL
log separates failures, identifier conflicts and skipped files. Use the same log
to resume with the same loader, packs and exclusions. A changed file is checked
again. Use a fresh log for another build. If a separate batch is already checking
a frozen inventory, pass `--covered /path/to/batch/maps.jsonl` to skip just those
map IDs with matching file hashes. Keep that batch's results alongside this log.

## Incremental checks

Supply local directories for both inputs. For a smoke test, use a
directory containing only the selected map files.

```sh
export MAP_FILES=/path/to/maps
export PACKS=/path/to/Trackmania/Packs
bash tools/map_load/batch.sh --incremental
SERVER_REFERENCE=/path/to/server.jsonl bash tools/map_load/batch.sh --incremental /extra/replays
python3 -m unittest discover -s tests -p test_map_load.py
```

The bundled `tools/map_load/exclusions.jsonl` always applies. Optional
`SERVER_REFERENCE` adds JSON lines with integer `mapId`, string `mapUid`
and a `server` object. Rows containing a `server.error` key block both
the ID and UID. The script prints the batch directory containing
`maps.jsonl`, `report.jsonl`, `map-results.jsonl`, `map-failures.jsonl`,
`no-replays.jsonl`, `uid-mismatches.jsonl`, `replay-links.jsonl` and
`missing-items.jsonl`.

Each pass inventories top-level numeric `ID.Map.Gbx` files. The downloader
renames completed files into place, so a file arriving after enumeration
waits for the next pass. A nonblocking lock covers the shared build and
batch in this checkout. The script exits after one pass.

The incremental cache in `tools/map_load/.cache/checked.sqlite3` keys results by
SHA-256 of the map bytes and the compiled loader. Keep Packs fixed, or
start a fresh cache after changing them. Every pass writes a complete
snapshot with current IDs, paths, exclusions and replay links. Look for
`reused` and `loaderSha256` in the results and `duplicateOf` in the inventory.
`attempts` counts the original checks, including for reused results.

New maps run in groups of 64. The watcher and batch scanner keep complete
results if the loader crashes. They check unfinished maps individually
until one reproduces the same signal in a fresh process, record that map
with `stage=abort` and the signal name in `error`, then resume batching.
The watcher log and incremental cache reuse confirmed crashes on restart.

The incremental cache also keeps verified successes and reproducible map,
prepare and open failures. Pack startup failures, interruptions, read errors,
inconsistent retries and changed inputs invalidate the run. Rerun to retry
uncommitted work. Omit `--incremental` for an independent full check.

To initialize from a trusted, completed full batch, import its successes
once. Failures will be checked again.

```sh
bash tools/map_load/batch.sh --incremental --seed /path/to/batch/map-results.jsonl
```

For an older batch without `loaderSha256`, also supply
`--seed-loader-sha256 HASH` from `sha256sum` of the exact executable that
produced the batch. If its identity is uncertain, omit the seed. A missing
or different loader hash rejects the import.

## Find missing custom items

A map can place a custom item that it doesn't contain. The dedicated server still
loads such a map and leaves the item out, and a Gearbox build may do the same. The
loader then reports `stage=ok` for an incomplete track. `missing_items.rs` reports
the omission in every case. It parses the file and looks up each placed item and
custom block in the embedded files and the packs. It never prepares the map.

`batch.sh` scans every map it gives to the loader and writes `missing-items.jsonl`.
It scans all of them on each pass, about 10 ms per file, including reused results.
To scan new downloads, pass the log of the watcher to the executable that the batch
built. Any list of maps and `.Replay.Gbx` files works. A replay is checked through
its embedded map.

```bash
(
  set -eo pipefail
  scan=tools/map_load/.cache/gearbox-COMMIT/target/release/examples/missing_items
  out=$(mktemp ./missing-items.XXXXXX)
  trap 'rm -f "$out"' EXIT
  jq -r 'select(.stage!="skipped")|.path' live-maps.jsonl | "$scan" "$PACKS" > "$out"
  mv "$out" missing-items.jsonl
  jq -c 'select(.result!="complete")' missing-items.jsonl
)
```

Each file gives one row. `result` is `missing` if any asset is missing, otherwise
`uninspectable` if anything is in doubt, otherwise `complete`. `error` explains a file
that could not be read or parsed. `assets` lists every reference without an asset,
with its `placements` and how many of them are `waypoints`, such as checkpoints.

| Asset `status` | Meaning |
| --- | --- |
| `unresolved` | The embedded list, the embedded files and the packs all lack the name |
| `listed_missing` | The embedded list has the name, but the file is absent |
| `uninspectable` | Neither can be shown. `reason` says why, such as two files with one name, an embedded file that isn't an item, or no packs for the item's environment |

- Exit 0 means that every file has a row. Check the result on each row for missing
  assets. The example preserves the previous output if the log or scan fails.
- Use the full game's Packs. The scan refuses a folder without Stadium items, since
  every official item would look missing.
- `complete` covers placed items and custom blocks only. Official blocks, textures and
  the contents of an embedded file aren't checked. The loader finds a damaged file.
- An item at the root with a namesake in a subfolder can be marked uninspectable.
- The author's own installation may have the missing items. The scan sees only the
  map and the packs.
- A missing item says nothing about a replay. Never add geometry for it, and never
  count the map as a fix.

The scan found missing items on three maps among 10,992 archived maps and replays.
150929 (1 placement), 209870 (70 placements, 10 of them checkpoints) and 276600
(5 placements). It reported 187733 as uninspectable, since Gearbox `de5e721`
can't parse it. The other 10,988 files were complete.

The scan has its own tests. Run them in the checkout that the batch made:

```sh
CARGO_BUILD_JOBS=1 cargo +stable test --offline --locked --release -p gearbox-packs \
  --example missing_items --manifest-path tools/map_load/.cache/gearbox-COMMIT/Cargo.toml
```

## Interpreting results

The inventory classifies only the starting model in the map XML header.
Default or missing models, CarSport, CarSnow, CarRally and CarDesert stay
in scope, including maps with vehicle switches. The output
`out-of-scope.json` counts and lists explicit unofficial models after
server exclusions and deduplication. A crash takes precedence, so each
map contributes to at most one exclusion category.

Keep the inventory to repeat a snapshot as the archive grows. It excludes
server errors by map ID or UID and loads identical bytes once. Distinct
revisions with a shared UID are separate inputs. Each failure is checked
again in a fresh process with the other failures. A changed hash, different
retry result or incomplete run invalidates the report. Check the command's
exit status before counting rows.

When the XML `mapUid` and loader `parsedUid` are both present and disagree,
the scan reports `stage=uid_mismatch` and retains the original `probeStage`
and `error`. These rows must repeat identically in a fresh process. They
appear in `uid-mismatches.jsonl` and the combined results, and are excluded
from loader failures, replay links and the no-replays list. Count only
`stage=ok` as successes. Disputes are never cached. A conflicting cache
entry is discarded and the map is checked again.

No replay match means no matching header in the supplied directories.
Pass extra replay directories as arguments to the batch script. The report links numeric
replay IDs by XML map UID after loading, so related files may come from
another revision or contain multiple drivers. Check original replays with
the qualification tools separately. Treat modes outside TM_Race separately
even when a session opens.
