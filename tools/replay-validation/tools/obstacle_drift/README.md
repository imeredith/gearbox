# Moving obstacle survey

**Find the recordings whose car moves differently in two Gearbox builds, after a change to moving obstacles.** It screens a whole server reference, traces only the recordings the change can reach, and reports the first car difference. It runs Gearbox only and never starts the server.

This is a diagnostic. It adds no qualifying fixes. Use `pr_summary` to count those.

## Run it

You need Linux, Git, Python 3.11+, Rust 1.99 through rustup, cached Cargo dependencies, the game's Packs, a server reference JSONL and the untouched `ID.Replay.Gbx` files. Start in `tools/replay-validation/`.

```bash
bash tools/obstacle_drift/build.sh a00b0b5 a00b0b5+tools/turnstile/obstacles.patch
work=.cache/obstacle_drift
survey() {
  nice python3 -B -m tools.obstacle_drift.survey \
    --before $work/a00b0b5 --after $work/a00b0b5-obstacles \
    --reference /path/to/server.jsonl --replays /path/to/replays \
    --packs "$TM_PACKS" "$@"
}
survey --output $work/all.jsonl                       # screen everything, trace what changed
survey --output $work/one.jsonl --ids 216178 71192    # always trace these
python3 -B -m unittest tests.test_obstacle_drift      # no game files needed
```

`build.sh` takes a `REVISION` or `REVISION+FILE.patch`, like the [contact window trace](../contact_window/). Set `GEARBOX=/path/to/checkout` to take revisions from another clone. Uncommitted changes are never included. Each build gets its own checkout and Cargo target in `.cache/obstacle_drift/LABEL/`, about 280 MB. Only `sim`, `probe.sha256` and `commit` are needed afterwards, so delete `src`, `adapter` and `target`. An existing folder is never overwritten.

A repeated survey resumes from its output. It stops if a probe or recording differs from the saved rows. Use a new output after changing the Packs, which aren't checked. `--jobs N` runs several recordings at once. Traces are deleted after each recording. They take 77 MB per build for 216178.

## What is surveyed

Rows the pinned server accepted at the listed and saved time, with a matching map UID. Anything else is skipped, and asking for it with `--ids` fails. The adapter rejects a second ghost or input stream and unofficial cars, which appear as `error`. Hashes tie recordings to your reference but can't prove they are untouched TMX originals.

1. **Screen.** Both builds open the map and print every body's initial model, state and motion. If all are equal, the recording is `same_bodies` and isn't driven.
2. **Trace.** Both builds drive the recording with the [body audit](../body_audit/)'s sample hook, and the traces are compared bit for bit.

**The screen is only sound if the builds differ in how moving bodies are set up.** It can't see changes to the solver, collision shapes, static geometry or the car. For those, pass the IDs so that each one is traced.

## Read the result

| `result` | Meaning |
|---|---|
| `same_bodies` | Screened out, not driven |
| `same_motion` | The traces are byte for byte equal |
| `car_differs` | The car differs. See `motion` |
| `other_differs` | Something else differs. Check the tick counts in `motion` |
| `error` | A build couldn't open or drive it, so nothing was compared |

`changedBodies` lists body slots and `obstacles` counts the map's placed obstacles by name. `verdicts` compares each build's finish with the server. A changed trajectory can still finish exactly.

In `motion`, `first` is the earliest unequal car value with its race time, its word in the body audit's 22-word order and the raw f32 bits. Everything else uses the first sample of each 10 ms tick:

- `carDifferentTicks` of `carTicks`, the `spansMs` they cover, the largest gaps and the `last` difference.
- `otherDifferentTicks`: another body differs.
- `substepTicks`: the builds took different substeps, which a different speed can cause. Only the first sample is compared.
- `layoutTicks`: the builds have different bodies. The car is still compared, the rest isn't.
- `unpairedTicks`: a tick is missing from at least one trace.

Coverage runs from 20 ms to the last tick before the earlier end. Vehicle fields outside the body state aren't sampled.

## Which build is right?

The survey only says that the builds differ. To compare with the server, use the existing tools:

- **[Contact window](../contact_window/)** takes the same build names. Start a few substeps before `first.ms`. It isolates the server from the network itself.
- **[Body audit](../body_audit/)** accepts `.cache/obstacle_drift/LABEL` as `--build`. Run it under `unshare --user --map-root-user --net` to keep the server offline.

Don't start the server on recordings that crash it or that another investigation has excluded.

## Example: the obstacle correction

`obstacles.patch` keeps the original center of a turnstile whose skin overrides a material. Both a00b0b5 and 9a4f773 give these results with and without it:

| Recording | Map | Changed bodies | Result |
|---|---|---:|---|
| 216178 | 42549 | 85 | `car_differs` from 17514 ms, 801 of 2780 car ticks |
| 71192 | 42549 | 85 | `same_motion` |
| 199974 | 132121 | 2 | `same_motion` |
| 216288 | 31394 | 61 | `same_motion` |
| 230809 | 244341 | 7 | `same_motion` |
| 92446, 215393 | 22289, 36584 | 0 | `same_motion` |

All of them finish exactly in both builds, 216178 included, so the correction gains **no newly exact replay** here. An earlier survey of 1522 accepted originals found changed bodies in 179 and a changed trajectory only in 216178.
