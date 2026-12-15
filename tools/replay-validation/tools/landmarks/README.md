# World landmarks and recorded starts

**List the world landmarks Gearbox builds for a map, in the order a recorded start index uses, and for a replay where the validation run spawns.** For each landmark it prints the index, flags (start, checkpoint, goal, or none for an inert slot such as a parked car), group, placed order, world position and the block or item it comes from. Then the default start, and for a replay with one driver the recorded start index and the landmark and pose the validation session spawns at. It needs the game Packs but no server, and drives nothing.

It complements the [waypoint spawn comparison](../waypoint_spawn/), which checks item-local spawn poses against the server. This tool covers what that one leaves out: world placement, landmark order and start selection, offline. It doesn't compare with the server; check its answers against a server trace or a known server start where it matters.

This is a diagnostic. It adds no qualifying fixes.

## Run it

Start in `tools/replay-validation/` with Rust through rustup and cached Cargo dependencies.

```bash
GEARBOX=/path/to/gearbox JOBS=2 bash tools/landmarks/run.sh 754f64a "$TM_PACKS" 336655.Map.Gbx 131231.Replay.Gbx
python3 -B -m unittest tests.test_landmarks      # no game files needed
```

| Build | What runs |
|---|---|
| `REVISION` | That commit of the Gearbox checkout (`GEARBOX`, default `../..`) |
| `REVISION+FILE.patch` | The commit with a patch applied |
| `FILE.probe` | A probe saved by an earlier run, with no build |

The probe is a `gearbox-run` example built offline, niced, in a disposable checkout with its own Cargo target. `JOBS=2` builds with two jobs instead of one. The checkout and target are deleted when the script ends, and uncommitted changes are never included. A build takes about half a minute with a warm dependency cache; a map then takes a few seconds. A revision needs recorded starts, so 56f8ba8 or later: the Gearbox code on the tools branch itself is older and doesn't build the probe.

The output goes to `.cache/landmarks/LABEL/`, or `OUT`. A folder is never reused.

| File | Contents |
|---|---|
| `landmarks.txt` | The report |
| `landmarks.jsonl`, `probe.log` | The probe's rows (with every pose as f32 bits) and its errors |
| `LABEL.probe` | The probe, reusable with other files |
| `builds.txt`, `inputs.sha256`, `SHA256SUMS` | Source tree and file hashes |

Report saved rows again with `python3 -m tools.landmarks.report .cache/landmarks/LABEL/landmarks.jsonl`.

| Exit | Meaning |
|:-:|---|
| 0 | Every file was read |
| 1 | A file has an `ERROR` line, or the probe failed |
| 2 | Nothing was reported: the rows are empty, cut off, malformed or inconsistent |

## Read the result

```
in/131231.Replay.Gbx  replay 4APnP3IBk_4bZ3TA3Etb2Iby6e8
  12 landmarks, default start 0
     #  flags             group  order  position                          source
     0  start                 -      1  848 34 624                        block PlatformTechStart (Spawn)
  ...
     8  start                 -      2  592 10 720                        block PlatformTechStart (Spawn)
  recorded start 8 -> landmark 2, validation spawn 656 18 720 (at the landmark's pose)
```

- **Order:** block landmarks first, in map order, then item landmarks, in map order. For a recorded index `i` below the block count `B`, Gearbox's `recorded_start` takes start block number `B − 1 − i`, counting from the last start block back from 0, so it can name another row than `i`. Above, `B = 12` and `i = 8` give the fourth start block from the end, row 2. An index of `B` or more names that row directly and must be a start.
- **Flags** `none` is a landmark slot that is no start, checkpoint or goal. Parked official cars are such slots from 754f64a (TMT-155).
- **Source:** item rows give the model and waypoint kind. Block rows give the block name and placed tag only when the map's placed block waypoints match the block landmark count, otherwise `?`. `own respawn pose` marks a checkpoint or goal whose respawn pose differs from its pose.
- **Recorded start** `none` means the ghost has no start index or a negative one (the parser doesn't keep which).
- **Validation spawn** is the body position after `Record::open_for_validation`, the session `tools/sim` drives. The probe checks that this session has the same landmarks as the table and spawns on a start landmark.

`ERROR` lines name the stage that failed, and the file's remaining rows are skipped:

| Stage | Meaning |
|---|---|
| `read`, `parse` | The file can't be read, or the replay's embedded map has another UID |
| `landmarks` | Gearbox can't build the map's landmarks |
| `open` | A map's world doesn't open (`Prepared::new` and `open`, as the [map loader](../map_load/) does), e.g. an unsupported item. Its landmarks are still listed |
| `driver` | The replay doesn't hold exactly one ghost with one input stream, the rule `tools/sim` uses. Use the [driver selection](../driver/) |
| `spawn` | Gearbox rejects the recorded start (`invalid start landmark N`), or the validation world disagrees with the table |

## Results, 2026-12-15

Gearbox 754f64a (TMT-155's parked-car fix on 0445da2) and upstream 56f8ba8, on untouched archive files and on three edits of 336655. Server positions come from earlier server runs, not new ones: TMT-155's probes for 336655 (the edits here, made with its `wrap.py` and `landmark.py` from replay 235244, are bit-identical to its `L-1`, `L0` and `L1`) and TMT-117's start diagnostics for 131231 and 40653.

| File | 754f64a | 56f8ba8 | Server |
|---|---|---|---|
| map 336655 | 21 landmarks: start gate 0, 14 `none` cars 1–14, finish 15, checkpoints 16–20; default 0 | 7 landmarks, finish 1; `ERROR open` (parked vehicle) | finish 15, first checkpoint 16 |
| 336655, recorded start −1 | none → 0, spawn 2887.6 258 1805 | `ERROR spawn` (parked vehicle) | 2887.6 258 1805 |
| 336655, recorded start 0 | 0 → 0, spawn 2887.6 258 1805 | `ERROR spawn` | 2887.6 258 1805 |
| 336655, recorded start 1 | `ERROR spawn: invalid start landmark 1` | `ERROR spawn` | starts on car 1, 1423 196 1775 (landmark 1) |
| 131231, 5 start blocks | 8 → 2, spawn 656 18 720 | same | 656 18 720 |
| 40653, 2 starts | 5 → 0, spawn 784 34 1136 | same | 784 34 1136 |
| 235244, 1 start | 1 → 0 (the default), spawn 1008 10 816 | same | |
| 102290, 1 start | 0 → 0 (the default), spawn 1520 241.1 768 | same | |
| 147261, 573 ghosts | `ERROR driver` | same | |

- Apart from 336655, both revisions give identical rows.
- In every successful case the validation body starts exactly on its landmark's pose.
- Recorded start 1 on 336655 names a parked car. The server starts there; Gearbox rejects it on purpose (TMT-155), so this is a known, explicit difference.
- No replay of 336655 exists. None of this is a qualifying result.
