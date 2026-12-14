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
`no-replays.jsonl`, `uid-mismatches.jsonl` and `replay-links.jsonl`.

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

New maps run in groups of 64. Verified successes commit before failure
retries. Only identical map, prepare or open failures reproduced in a
fresh process are cached. Read errors, inconsistent retries, changed
inputs and interrupted processes invalidate the run. Rerun to retry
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
