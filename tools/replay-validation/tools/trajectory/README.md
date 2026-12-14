# Saved positions and checkpoint splits

Run from `tools/replay-validation` on GNU/Linux with the checkout's Rust
toolchain, Python 3.10+ and local game Packs. The standalone crate uses the
checkout two directories above this working directory. It requires the
modern Gearbox `embedded_map` and `open_for_validation` APIs. No server,
replay download or simulator source generation is involved.

Set `PACKS` to the Packs directory and `REPLAY` to an original local Replay.Gbx.
Use a fresh private directory for output. With Cargo dependencies cached, run

```sh
export CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0
out=$(mktemp -d)
nice cargo run --offline --release --manifest-path tools/trajectory/Cargo.toml \
  -- "$PACKS" "$REPLAY" > "$out/run.json" &&
python3 tools/trajectory/compare.py --offset-ms 0 "$out/run.json"
python3 tools/trajectory/compare.py --offset-ms 10 "$out/run.json"
python3 -m unittest discover -s tests -p test_trajectory.py
```

Use the known sampling convention or inspect both results and disclose the
offset. The comparator never fits an offset. A successful exit means there
was at least one pair to inspect, even if positions differ or the car did
not finish. Exit 1 means zero comparable samples and 2 means invalid input
or arguments.

## Reading the comparison

* The extractor requires a matching embedded UID, one ghost with one input
  stream, positive saved finish, an official player model (CarSport,
  CarSnow, CarRally or CarDesert) and one unambiguous saved vehicle series.
  Gearbox handles in-race switches and respawns. Multiple vehicle series
  are rejected to avoid comparing the wrong car.
* The JSON contains `saved` and `trace` arrays of strictly increasing
  `[timeMs, [x, y, z]]` rows in metres. Saved positions come from the
  ghost. Trace positions use Gearbox's 0.001 m quantization after each step.
  Keep both arrays and the run metadata together.
* `respawnMs` contains the pre-step race times of applied respawn inputs,
  in strictly increasing, nonnegative 10 ms ticks before `endMs`.
  Repeated inputs during a 1000 ms freeze share its original release and
  count as one Gearbox respawn, but each can restart the ghost animation.
  `immediateRespawnMs` lists the subset with no delay (defaults to empty).
  Older traces without `respawnMs` are usable only when `respawns` is zero.
* During a delayed respawn the ghost animates the approach while Gearbox
  holds the car at the respawn pose. For each such time `r`, coverage lists
  `[r, r + 1010]` in `respawnWindowsMs`. The exclusion uses shifted trace time
  `r < traceMs <= r + 1010` to include the first tick after the 1000 ms freeze.
  `excludedRespawnSamples` counts paired samples in these windows once.
  They contribute to neither position statistics nor compared-sample
  coverage, so gaps can span a respawn. Missing ticks remain visible and
  splits are compared independently. Drift inside a window is unassessed.
* Look up exactly `traceMs = savedMs + offsetMs` in the inclusive interval
  from zero through `declaredMs`, the saved finish. Countdown and later
  samples are counted separately. No interpolation or extrapolation is used.
  Check `missingTraceMs`, the first and last paired ticks, and `finishGapMs`.
  `largestGapMs` includes both boundaries. Compare gaps to the recording's
  cadence. `traceReachedSavedFinish` measures clock coverage only. A null
  `timeMs` means Gearbox did not finish.
* `firstDivergence` uses per-axis integer millimetres (round each coordinate
  to nearest, ties to even). `deltaMm` is Gearbox minus saved, in XYZ order.
  `maxError` is the earliest largest Euclidean distance in mm before integer
  rounding. Float representation can leave a small distance even for equal
  millimetres. Both fields are null without any pairs.
* Split differences compare the saved ghost's `declaredSplits` with Gearbox
  `splits` by one-based index, including finish when present. Positive
  deltas mean Gearbox was later. Missing values have null deltas.
  Gearbox wraps a checkpoint reached during the countdown to u32. The report
  shows it as a negative time. Check both counts. Empty split lists provide no evidence of agreement.

These diagnostics cannot qualify a fix. They do not verify provenance,
server validity or baseline failure. Independently require an untouched
original TMX run, matching replay hash and map UID, official cars, one
ghost and input stream, server acceptance at the saved time, a failing
baseline and candidate agreement with server time, checkpoint count and
respawn count. Shared non-finishes, edited inputs and changed times do
not qualify. Sparse recorded samples cannot establish agreement between ticks.
