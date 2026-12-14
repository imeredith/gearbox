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

Use `python3 -m tmtasengine.refill --help` for same-map replacements when the server changes a saved time. Use `python3 -m tmtasengine.archive_check` for offline monitoring of new archive arrivals. Set an optional UTC `--follow-until` deadline to keep checking. Select a new results path when changing builds and supply `--seed-from` for trusted prior logs with the same packs. Tool and file hashes control reuse. A known server crash for identical server and replay bytes is excluded.

```bash
python3 -m tmtasengine.archive_check --data-dir "$archive" \
  --baseline /path/to/baseline-adapter --candidate "$sim" \
  --server "$TM_SERVER" --results .cache/archive-check.jsonl
```

## Diagnose a difference

| Question | Tool |
| --- | --- |
| Does a map prepare and open, even without replays? | [Incremental map loader](tools/map_load/) |
| Did the route or a split change? | [Trajectory comparison](tools/trajectory/) |
| Where did the moving bodies first diverge? | [Body-state audit](tools/body_audit/) |
| Which contact branch ran, and what did the solver return? | [Turnstile trace for 233624](tools/turnstile/) |
| How did a checkpoint timestamp get rounded? | [Checkpoint trace for 60768](tools/cp3/) |

The GDB examples are specific to the documented Linux build and recording. Run them only on a private offline validation process. They observe selected calls and branches. Names inferred from the stripped executable may differ from the original source.

For a quick placement scan, use `cargo +stable run --locked --release --manifest-path tools/sim/Cargo.toml --example obstacles -- "$archive/files"`. This finds placed rotors and turnstiles. A placement alone gives no evidence that the car made contact.

The optional GBX.NET reader uses .NET 10. Run `dotnet build tools/gbx -c Release`, then `dotnet tools/gbx/bin/Release/net10.0/GbxExport.dll MAP.Map.Gbx RUN.Replay.Gbx` for decoded controls and saved samples. Keep diagnostics and modified ghosts separate from original runs.

Keep server and game assets, personal paths, binaries, traces and replay downloads outside Git. Use `.cache/` or an external directory for output. Clean disposable Cargo targets after preserving the binaries needed for active comparisons.
