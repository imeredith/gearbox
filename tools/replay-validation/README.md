# Gearbox replay validation

Use this folder from a checkout of [the tools branch](https://github.com/imeredith/gearbox/tree/tools/replay-validation/tools/replay-validation). Keep physics changes on separate branches. Pass local checkout paths to compare revisions. All commands below assume the current directory is `tools/replay-validation`.

## First run

Use Linux x86-64, Python 3.11 or newer and Rust 1.99 or newer with rustup. Provide the installed game's Packs for Gearbox. The Linux dedicated server needs its own adjacent Packs directory. The optional installer `python3 tools/install_server.py` downloads a pinned server archive and checks its digest before extraction. Use `--archive PATH` with a matching local ZIP if the distribution changes.

```bash
export TM_PACKS="/path/to/Trackmania/Packs"
export TM_SERVER="/path/to/server/TrackmaniaServer"
export CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0
python3 -m unittest discover
cargo +stable build --locked --release --manifest-path tools/sim/Cargo.toml
sim="$PWD/tools/sim/target/release/tmtas-sim"
"$sim" "$TM_PACKS" /path/to/211218.Replay.Gbx
```

The adapter requires one ghost and one input stream. It checks the embedded map UID, restores replay map parameters and opens dedicated validation playback. Its output includes simulated and recorded crossing times, finish, respawns and recording build. A null finish is a non-finish. This single command runs only Gearbox.

## Compare two revisions offline

Provide a trusted results JSONL from `tmtasengine.benchmark` or a complete server reference and the original `ID.Replay.Gbx` files. Each reference row needs `mapId`, `mapUid`, `replayId`, `declaredMs`, `replaySha256` and `server`. The server fields include the UID, declared time, validation status, finish time, checkpoint and respawn counts and executable SHA-256. Use matching pack installations for every run. Build dependencies must already be cached.

```bash
mkdir -p .cache
ref=/path/to/server.jsonl
files=/path/to/replays
before=/path/to/clean-baseline
after=/path/to/clean-candidate
python3 -m tmtasengine.qualify --reference "$ref" --replays "$files" \
  --gearbox "$before" --output .cache/before.jsonl
python3 -m tmtasengine.qualify --reference "$ref" --replays "$files" \
  --gearbox "$after" --output .cache/after.jsonl
python3 -m tmtasengine.pr_summary "$ref" .cache/before.jsonl .cache/after.jsonl \
  --base "$(git -C "$before" rev-parse HEAD)" --head "$(git -C "$after" rev-parse HEAD)" \
  > .cache/validation.md
```

The summary lists every replay ID. Exit 0 requires at least one qualifying gain and no regressions across the downloaded valid replays. Exit 1 means the comparison ran but missed the threshold or lost a previous result. Exit 2 signals an invalid comparison. Use `--minimum 0` to inspect partial evidence. Verify that the source recordings are untouched and that the base failure is reproducible. A gain needs an accepted server finish at the recorded time, matching map and driver, and exact finish milliseconds, checkpoint count and respawn count after the change. Shared non-finishes and edited probes never qualify. Inspect saved splits and the trajectory separately. A finish match can conceal a different route.

A listing conflict prevents a replay from qualifying as a gain. The regression check still compares it against the embedded map and time identified by the server. An unsupported vehicle diagnostic on a previously exact run also flags a regression. When the finish and counts still agree, the report calls out changes to saved split agreement for investigation.

### Load the packs once for a large comparison

`qualify` starts the adapter once per replay, and each start loads the packs and block catalog again. For the same comparison with one load, use `tmtasengine.batch` with the same inputs. It writes the same format for `pr_summary`.

```bash
python3 -m tmtasengine.batch --reference "$ref" --replays "$files" \
  --gearbox "$after" --output .cache/after.jsonl
```

`tools/batch/fork.rs` opens the packs, then forks for each replay. A replay changes only its own copy of memory, so map UIDs, ghost settings and earlier runs can't reach the next one. An abort, panic or stack overflow ends only that replay and is reported as `qualify` would. The per-replay code is generated from `tools/sim/src/main.rs`, and the build stops if that file no longer matches.

- `--verify` also runs the single-file adapter built from the same checkout on every replay. It stops if an exit code, output or error text differs. Use it on a small reference first when the checkout's pack loading or the adapter has changed. It is slower than `qualify`.
- `--batch PATH` uses a prebuilt `tmtas-batch`. Both adapters are kept in `.cache/batch/`, so the Cargo target can be deleted. Use a separate Cargo target for each checkout. The default creates one per path.
- It runs one replay at a time. In a 25-replay trial with a warm catalog cache, the batch adapter took about 17 seconds and peaked at 950 MiB. The single-file adapter took about 37 seconds and peaked at 830 MiB. `qualify --jobs N` can still finish sooner if several workers are allowed.
- `simSha256` names the batch executable, so it differs from a `qualify` log of the same checkout. Use either tool for either side of a comparison.

### Run only the replays added to a reference

When a reference grows, pass the earlier results of the same adapter with `--seed-from`. Both `qualify` and `batch` accept it, and it can be repeated. Only replays without a usable earlier result run. The output covers the whole new reference in its order, as a full run would.

```bash
python3 -m tmtasengine.batch --reference "$new_ref" --replays "$files" \
  --batch .cache/batch/KEY/tmtas-batch --seed-from .cache/after.jsonl --output .cache/after-new.jsonl
```

**Use seeds only from runs with the same packs.** The logs don't record packs, so this can't be checked. Run everything again after a game update.

- A result is reused when its replay ID, replay SHA-256 and adapter SHA-256 all match. Every replay file is still hashed against the reference, including the reused ones, and the complete output gets the usual checks.
- A replay whose bytes changed runs again. So does one that ended with a `transient` or `adapter_error`, as either can be a passing fault. Recorded `identity`, `replay_error` and `unsupported_vehicle` errors are reused.
- The command stops, without running anything or touching the output, if a seed log is incomplete, repeats an ID, lacks a hash, comes from another adapter or names a different map for the same file. Two logs that disagree about the same file also stop it.
- `qualify` and `batch` results can't seed each other, since their adapters have different hashes. Prefer `--batch` or `--sim` with the saved executable. A rebuild with `--gearbox` may change the hash.
- `batch --verify` still runs every replay in both adapters. It also compares each seeded result with the new run and stops at a difference, so it audits a seed log rather than saving time.

### Resume an interrupted batch

`--output` is only written once every replay has run. For a long run, add `--checkpoint` to `batch` so that finished results survive a killed worker. Run the same command again to continue.

```bash
python3 -m tmtasengine.batch --reference "$ref" --replays "$files" \
  --batch .cache/batch/KEY/tmtas-batch --checkpoint .cache/after.partial.jsonl --output .cache/after.jsonl
```

**Resume only with the same packs.** As with seeds, the checkpoint doesn't record packs, so this can't be checked. Start a new checkpoint after a game update.

- Each result is saved as its replay finishes. The output is still written once, at the end, and matches that of an uninterrupted run. Delete the checkpoint when you no longer need it. Until then, the same command reuses it.
- Every replay file and the adapter are hashed again on each start. A checkpoint belongs to one adapter build. Its rows must match the replay IDs, file hashes and map IDs in the reference, which may have gained rows. Prefer `--batch`, since a rebuild with `--gearbox` may change the hash.
- A last row cut short by the interruption is dropped and its replay runs again. Anything else in doubt stops the command before it runs a replay, with the checkpoint and output unchanged. That covers a malformed or repeated row, another adapter or file hash, and a result that conflicts with a seed log.
- `transient` and `adapter_error` results aren't saved, so those replays run again on resume.
- `--seed-from` can be combined with it. Seeded results aren't copied to the checkpoint, so keep the option when resuming. A checkpoint without a cut row can also seed another run, but one file can't be both.
- `--verify` still runs every replay in both adapters and compares each saved result with the new run, so resuming with it saves no time. After a difference, don't reuse the checkpoint.
- Give each shard its own checkpoint. A second run using the same file is refused while the first is active.
- It protects against killed processes. A crash of the whole machine can still lose the latest rows.

A replay over 120 seconds or a lost adapter process stops the command and leaves the previous output in place. With a checkpoint, the results before it are kept. The regular tests use a stand-in adapter. `TM_TEST_BUILD=1 python3 -m unittest tests.test_batch` also compiles the fork loop against stub packages. It needs cached Cargo dependencies but no game files.

## Collect or resume an archive

Only the acquisition commands contact TMX. The full archive includes all map types, also those with no recordings. The first launch shuffles an ID range ending at the newest ID it observes. Resume with the same directory and settings. Keep the SQLite database, files and request clock together. The worker chooses up to five available replay files per map, waits at least two seconds between requests including retries and stops below the free-space reserve. It can require substantial storage. Check status first to avoid starting a duplicate worker.

```bash
archive="$HOME/.cache/tmtasengine/tmx-2020"
python3 -m tmtasengine.archive status --data-dir "$archive"
# Start or resume only when no worker is running
python3 -m tmtasengine.archive run --data-dir "$archive" --reserve-gib 120
```

Use the same `--rate-limit-dir` on any separate archive workers sharing the TMX budget. For a smaller Race-only benchmark, run the following **instead of** the archive worker. The sampler and refill commands have their own clocks. Never run them alongside another downloader. Adjust `--upper` to change the snapshot boundary. Preserve the manifest and use a new results file when an engine or packs change.

```bash
mkdir -p .cache/benchmark
python3 -m tmtasengine.sample --count 500 --seed 20261214 > .cache/benchmark/sample.jsonl
python3 -m tmtasengine.benchmark < .cache/benchmark/sample.jsonl
```

If a replay download still returns HTTP 500 after three attempts, the archive tries the next randomly selected file only when it can still collect five. It logs the failed ID and records it in `unavailable_ids`. If a map still fails with HTTP 500, the archive saves its listing and completed files and retries at a batch boundary after at least 30 minutes. Status reports the number of deferred maps and stays incomplete until all have been processed. Two consecutive failing maps or an exhausted retry with a server backoff request pauses the run.

Use `python3 -m tmtasengine.refill --help` for same-map replacements when the server changes a saved time. Use `python3 -m tmtasengine.archive_check` for offline monitoring of new archive arrivals. With a UTC `--follow-until` deadline the checker starts from the newest files and checks for arrivals every 30 seconds between validations. New arrivals take priority over the initial backlog. The archive publishes completed replay files in `pending_replays` while the remaining files for that map download. Older archives expose only completed maps. Use the [map watcher](tools/map_load/README.md#watch-new-downloads) alongside it for maps without replays. Select a new results path when changing builds and supply `--seed-from` for trusted prior logs with the same packs. Tool and file hashes control reuse. A known server crash for identical server and replay bytes is excluded.

```bash
python3 -m tmtasengine.archive_check --data-dir "$archive" \
  --baseline /path/to/baseline-adapter --candidate "$sim" \
  --server "$TM_SERVER" --results .cache/archive-check.jsonl
```

Read completed findings from either or both logs while the workers run. Use the output path you gave the map watcher. Add `--new-only` to skip existing rows or omit both options for a single pass.

```sh
python3 -m tmtasengine.archive_alerts .cache/archive-check.jsonl .cache/live-maps.jsonl \
  --follow-until 2026-12-15T07:15:00Z
```

Each JSON line identifies the map, the replay if present, and the kind of finding. Check `regression` and `mismatch` first. A `server_time_mismatch` alert means the server accepted a different time from the recording and the candidate also missed the server result. Investigate it as a control and exclude it from qualifying gains. A `split_difference` compares against the recording and needs confirmation on the current server. Logs keep Gearbox's raw split times, where a checkpoint reached during the countdown is a wrapped u32 such as 4294965715. The comparison and the alert read it as −1581 ms. A `gain` still needs a full regression check. This is an event stream, so retries can produce more than one finding per file. Use the latest worker results for totals.

Each adapter normally loads the packs again for every replay. Add `--batch candidate` or `--batch baseline candidate` to keep one `tmtas-batch` process for each named tool instead. Replays still run one at a time, each in its own fork.

```bash
# Builds tmtas-sim, tmtas-batch and a record of both hashes in .cache/batch/KEY
python3 -c 'import sys, pathlib, tmtasengine.batch as b; print(b.build(pathlib.Path(sys.argv[1])))' "$after"
python3 -m tmtasengine.archive_check --data-dir "$archive" \
  --baseline /path/to/baseline-adapter --candidate .cache/batch/KEY/tmtas-sim \
  --server "$TM_SERVER" --results .cache/archive-check.jsonl --batch candidate
```

- Keep giving the single-file adapter to `--baseline` and `--candidate`. Its hash still names the build, so `--seed-from` and resuming work with or without `--batch`. A result from the batch adapter also has `batchSha256`.
- `tmtas-sim`, `tmtas-batch` and `tmtas-batch.sha256` must stay together. The check stops before writing anything if the hashes show that the two adapters weren't built together.
- The first 5 new replays of each tool also run in the single-file adapter. The check stops at a difference without logging that replay. Change the number with `--batch-checks N`.
- A timeout, lost process or other transient failure is logged as usual and affects that replay only. The next replay starts a new process.
- A process starts only when a replay needs it, then keeps its packs in memory until the check ends. Restart the check after a game update.

## Inventory originals and extend a reference

Find which replay files already have trusted server results and which still need one. This reads local files only. It hashes the server executable but never starts it, and leaves every input unchanged, so an archive worker can keep running.

```bash
python3 -m tmtasengine.inventory \
  --server "$TM_SERVER" --server-sha256 EXPECTED_SHA256 \
  --reference /path/to/server.jsonl --originals /path/to/reference-replays \
  --archive "$archive" \
  --sample .cache/benchmark/sample.jsonl .cache/benchmark \
  --results .cache/benchmark/results.jsonl --results .cache/archive-check.jsonl \
  --output .cache/inventory
```

Every input option except the server pair is repeatable. Use `--server-sha256` alone when the executable isn't available. `--originals` takes untouched `ID.Replay.Gbx` files or folders and matches them with TMX listings cached in the same folder or given by another input. Include the originals of every reference row. Supply only results made with the same packs, since the logs don't record them, and never a folder holding edited replays. Choose a new output folder for each run.

| Output | Contents |
| --- | --- |
| `reference.jsonl` | Pinned rows unchanged, then new rows with a result from this server. Ready for `qualify --reference`. |
| `unresolved.jsonl` | Files with a clean identity and no result, as a sample manifest for `benchmark`. |
| `inventory.jsonl` | One row per distinct file, with its disposition, issues, duplicate IDs and inputs. |
| `replays/` | Local links to the files in the first two lists, for `--replays` and `--cache`. |
| `summary.json` | Counts, missing files and digests of the JSONL inputs and outputs. |

Files are matched by SHA-256, and a duplicate upload appears once. An unpinned file with any of these issues is `excluded` from both lists.

| Issue | Meaning |
| --- | --- |
| `unlisted`, `conflicting_listing` | No TMX map and time, or more than one |
| `map_uid`, `saved_time` | The replay header disagrees with the listing |
| `server_identity` | The server read another map or time |
| `conflicting_files` | One replay ID has different bytes in two places |
| `conflicting_verdicts` | Logs disagree about the same bytes |
| `vehicle` | The header names a car outside Stadium, Snow, Rally and Desert |
| `server_error` | This server crashed on these bytes. Don't retry it |
| `replay_error` | This server can't read the replay. Don't retry it |
| `unattributed_server_error`, `unattributed_replay_error` | The same, but the log doesn't identify the build |

Pinned rows stay in the union even with an issue, which the inventory reports. The union also keeps non-finishes, rejections and changed times as regression controls, so it is not a list of qualifying runs. Pinned error text is copied as is, so check it before sharing the union. The header doesn't show extra ghosts, input streams or car switches. The adapter and `pr_summary` check those and the qualifying rules later.

To list what arrived after an earlier freeze, add `--known OLD.jsonl` for each of its manifests. Any JSONL with a `replaySha256` on every row works, including a pinned reference or an earlier `inventory.jsonl`. Files are compared by hash, so a known run uploaded again under another ID isn't new. This adds three outputs.

| Output | Contents |
| --- | --- |
| `new.jsonl` | Every file beyond the known manifests, with an `outcome`: `valid`, `changed_time`, `dnf`, `invalid`, `unknown`, `unresolved` or `excluded` |
| `new-valid.jsonl` | Those the server accepted at the listed and saved time, with a matching map UID |
| `new-unresolved.jsonl` | Those with a clean identity and no server result |

`changed_time` is a valid run whose server time differs from its recording. `excluded` rows name their mismatch in `issues`. New rows that are already pinned keep the `reference` disposition. To repeat a result while downloads continue, run on a copy of the archive and logs.

To check the unresolved files later, run the server through `benchmark` and pass its log back with `--results`.

```bash
python3 -m tmtasengine.benchmark --cache .cache/inventory/replays \
  --results .cache/new-results.jsonl < .cache/inventory/unresolved.jsonl
```

## Diagnose a difference

| Question | Tool |
| --- | --- |
| Does a map prepare and open, even without replays? | [Incremental map loader](tools/map_load/) |
| Does a map place custom items that it doesn't contain, even if it loads? | [Missing item scan](tools/map_load/#find-missing-custom-items) |
| Which moving item shapes are missing? | [Item collision diagnostics](tools/item_models/) |
| Which synthetic inputs bring the car near a moving body, on a map with no recording? Diagnostic only. | [Route probe](tools/route_probe/) |
| Does Gearbox read the same item spawn poses as the server, also after crystal layers such as 18? | [Waypoint spawn comparison](tools/waypoint_spawn/) |
| Which landmark does a recorded start index name, and where does the validation run spawn? | [World landmarks and recorded starts](tools/landmarks/) |
| Which collision modifiers reference unused groups? | [Crystal group scan](tools/crystal_groups/) |
| Do deformed crystal items have the server's collision meshes? | [Crystal mesh comparison](tools/crystal_mesh/) |
| Which random distances does the server give a crystal's vertices? | [Crystal chaos trace](tools/crystal_chaos/) |
| Which ghost and input stream does the server drive when a replay has several? | [Driver selection](tools/driver/) |
| Did the route or a split change? | [Trajectory comparison](tools/trajectory/) |
| Which recordings does a moving obstacle change reach? | [Moving obstacle survey](tools/obstacle_drift/) |
| Where did the moving bodies first diverge? | [Body-state audit](tools/body_audit/) |
| Which contact value first differs within a time window? | [Contact window trace](tools/contact_window/) |
| Which contacts does collision detection find, also those that never reach the solver? | [Contact window trace, `--before-solver`](tools/contact_window/#before-the-solver) |
| Which contact branch ran, and what did the solver return? | [Turnstile trace for 233624](tools/turnstile/) |
| Which respawn presses reached the counter? | [Respawn trace](tools/respawn/) |
| Which controls does the server play, and when does it release them? | [Input tail trace](tools/input_tail/) |
| Does a split differ from the server or only from the recording? | [Checkpoint comparison](tools/checkpoints/) |
| How did a checkpoint timestamp get rounded? | [Checkpoint trace for 60768](tools/cp3/) |

The GDB examples are specific to the documented Linux build and recording. Run them only on a private offline validation process. They observe selected calls and branches. Names inferred from the stripped executable may differ from the original source.

For a quick placement scan, use `cargo +stable run --locked --release --manifest-path tools/sim/Cargo.toml --example obstacles -- "$archive/files"`. This finds placed rotors and turnstiles. A placement alone gives no evidence that the car made contact.

The optional GBX.NET reader uses .NET 10. Run `dotnet build tools/gbx -c Release`, then `dotnet tools/gbx/bin/Release/net10.0/GbxExport.dll MAP.Map.Gbx RUN.Replay.Gbx` for decoded controls and saved samples. Keep diagnostics and modified ghosts separate from original runs.

Keep server and game assets, personal paths, binaries, traces and replay downloads outside Git. Use `.cache/` or an external directory for output. Clean disposable Cargo targets after preserving the binaries needed for active comparisons.
