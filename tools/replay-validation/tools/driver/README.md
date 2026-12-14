# Driver selection

**Some replays hold several ghosts or input streams. This finds the one the dedicated server drives, and plays it in Gearbox when there is only one possibility.** The official adapter (`tools/sim`) still accepts only one ghost with one stream.

This is a diagnostic. A replay that plays here and not in `tools/sim` shows a limit of the adapter, not a Gearbox fix. Compare the base revision with this same adapter before crediting anything.

## Run it

Start in `tools/replay-validation/` with a local Gearbox checkout, the game Packs and cached Cargo dependencies.

```bash
python3 -m tools.driver.build /path/to/gearbox          # prints the folder with both adapters
.cache/driver/KEY/driver-sim "$TM_PACKS" /path/to/250651.Replay.Gbx > run.json
bash tools/driver/run.sh "$TM_SERVER" /path/to/server/Packs /path/to/250651.Replay.Gbx run.json
TM_TEST_GEARBOX=/path/to/gearbox python3 -m unittest tests.test_driver
```

- `driver-sim` gives the output of `tools/sim` plus `driver`: the ghost, the stream and every possible ghost. `driver-trajectory` does the same for [`tools/trajectory`](../trajectory/). It needs saved car positions, which 56821 doesn't have.
- `build.py` generates both from the official sources, so the playback is identical. It stops if those sources change.
- `run.sh` traces the server on a private, offline copy and fails if tracing changes the verdict. With `run.json` it also fails unless Gearbox played the same driver with the same finish, checkpoints and respawns. It needs the same tools as the [input tail trace](../input_tail/#run-it) and the same pinned server. Results go to `.cache/driver-trace/ID/`. The verdicts contain account IDs, so keep them out of Git.

Expected for the untouched recording 250651:

```
1 ghosts, possible drivers [0], selected 0
ghost 0: time 18710 score 4 respawns 0
stream 0: offset -1510 ticks 2035, simulated
stream 1: offset -1530 ticks 1882, not simulated
map U4t_V1PdcQdEtZHZ87wRFFvTrvk valid Time 18710 NbCheckpoints 15 NbRespawns 0
```

## What the server does

Offsets are hexadecimal, relative to the pinned executable. Names are inferred.

- **Ghost:** `e55130` returns the first ghost in file order whose first input stream has ticks and which has any result: a race time, a respawn count or a nonzero score. It never compares times. An unfinished ghost with a respawn count can win, and the server then reports `incomplete race`.
- **Stream:** `1183c1c` loads record 0 of that ghost's streams into the simulation. Other records are only printed in the verdict's `Inputs`.
- **Metadata:** chunk `0309202B` repeats the time, score and respawns. The server keeps those values over the older chunks. Gearbox skips this chunk, the score and each stream's start time. The start time doesn't matter here: the simulation never reads it.

Edited copies of 250651, 56821 and 155626 confirmed each point. Swapping the two streams makes 250651 invalid, while changing their start times has no effect. Giving the first ghost of 56821 a score or a respawn count in `0309202B` makes the server select it. Changing only the older chunks has no effect.

## When the adapter refuses

It stops with `ambiguous driver` when:

- no ghost or more than one ghost could drive
- the chosen ghost didn't finish or names another map
- a ghost lacks `0309202B` or repeats one of the result or input chunks
- the older chunks disagree with `0309202B`

The server's answer with several possible ghosts is predictable, but the one it takes is often not the listed run. To play such a replay as a control, trace it first and pass the traced index: `driver-sim PACKS REPLAY GHOST`. Any index the server wouldn't select is refused.

| Untouched recording | Map | Ghosts | Possible | Server selects | Listed | Adapter |
|---:|---:|---:|---|---|---:|---|
| 56821 | 38930 | 341 | 317 | 317, valid 12600 | 12600 | plays |
| 250651 | 161713 | 1, with 2 streams | 0 | 0, stream 0, valid 18710 | 18710 | plays |
| 158051 | 157003 | 20 | 7 8 12 13 17 18 | 7, valid 19157 | 16024 | refuses |
| 147261 | 25246 | 573 | 147 288 484 546 | 147, valid 27554 | 13103 | refuses |
| 180549 | 82323 | 10 | 7 8 9 | 7, valid 12934 | 11368 | refuses |
| 155626 | 140902 | 5 | 0 1 2 3 | 0, valid 18454 | 18171 | refuses |
| 224087 | 209530 | 12 | 1 2 3 5 6 7 9 10 11 | 1, incomplete race | 47734 | refuses |
