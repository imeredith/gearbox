# Contact window trace

**Find the first value that differs between Gearbox and the dedicated server in the vehicle contact solver.** With `--before-solver`, it compares the contacts that collision detection found instead. It works on any recording and any short span of race time. Run the [body audit](../body_audit/) first to get a time, then start the window a few substeps earlier. A wrong solve only shows up in the next body sample.

This is a diagnostic. It adds no qualifying fixes.

## Run it

You need Linux x86-64, Bash, GNU coreutils, util-linux, Git, Python 3.10+, a Python-enabled GDB with permission to debug a child, unprivileged user namespaces, Rust 1.99 through rustup and cached Cargo dependencies. Start in `tools/replay-validation/` with the dedicated server, its own Packs directory, the game's Packs directory and an untouched `ID.Replay.Gbx`.

```bash
bash tools/contact_window/run.sh /path/to/server/TrackmaniaServer /path/to/server/Packs \
  /path/to/game/Packs /path/to/216178.Replay.Gbx 17440 17530 \
  a00b0b5 a00b0b5+tools/turnstile/obstacles.patch
python3 -m unittest discover -s tests -p test_contact_window.py
```

The two numbers are the first and last race time in ms. List one or more builds after them.

| Build | What runs |
|---|---|
| `REVISION` | That commit of the enclosing Gearbox checkout |
| `REVISION+FILE.patch` | The commit with a patch applied, for a candidate that isn't in the checkout |
| `FILE.probe` | A probe saved by an earlier run of the same stage, with no build |

Set `GEARBOX=/path/to/checkout` to take revisions from another clone. Uncommitted changes are never included. Save them as a patch instead.

- **Build pin:** the offsets fit only the server with SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The script checks its copy and stops on any other build. Don't override it.
- **Private and offline:** the script starts its own copy of the server with `/validatepath=run/`, in a network namespace that has only an unused loopback interface. It can't attach to a running server. Cargo runs offline with one job.
- **Read only:** GDB sets execution breakpoints and reads registers and memory. With `--before-solver` the breakpoints are hardware ones and GDB is told to refuse any register or memory write. The Gearbox log is added to a disposable checkout, so your own checkout is untouched.
- **Revisions:** a revision needs `embedded_map` and `open_for_validation`. The script also stops if the solver source no longer matches the places where it adds the log. Update `instrument.py` in that case.

## Read the result

The output is in `.cache/contact_window/ID-LO-HI/`, with `-before-solver` added for that stage. The script never overwrites it, so move or delete it before repeating, including after a failed run. Keep it out of Git, since it holds copies of the server and replay.

| File | Contents |
|---|---|
| `server.jsonl`, `BUILD.jsonl` | The captures, with floats as raw f32 bits |
| `BUILD.txt` | The first difference at each stage and the obstacle behind it |
| `BUILD.json` | The complete Gearbox result |
| `BUILD.probe` | The instrumented adapter, reusable for another window |
| `builds.txt`, `SHA256SUMS` | Source trees and file hashes |

`target/` takes about 270 MB for two builds. Delete it and `sim/` when done.

Each solve logs the car, every contact with the other body's state and local center, the approach speeds, the solver rows, each pass and the final velocities. Compare saved captures again with the command below. It exits with 0 if all values are equal, 1 if any differ and 2 if a capture can't be read.

```bash
python3 -m tools.contact_window.compare .cache/contact_window/216178-17440-17530/{server,a00b0b5}.jsonl
```

If a probe fails, for example on a refused respawn, its result starts with `PROBE FAILED`. What it logged is still compared, but the capture may stop early. The remaining builds still run, and the script exits with a nonzero status at the end. A build that logged no contacts is compared as missing records.

Equal values cover this window only. Contacts that respond without calling the solver aren't logged, and the script stops if the server solved none. Use `--before-solver` for those. Field meanings are inferred from instructions and Gearbox.

## Before the solver

Some contacts only push the car out and never reach the impulse solver. To compare these, put `--before-solver` first and keep the other arguments the same.

```bash
bash tools/contact_window/run.sh --before-solver /path/to/server/TrackmaniaServer /path/to/server/Packs \
  /path/to/game/Packs /path/to/123038.Replay.Gbx 37474 37482 32662a8 201b942
```

Each vehicle collision substep logs its final contact list, after merging and sorting and before any response. A substep without contacts is logged too, so a contact that only one side finds is visible. It leaves out wheel rays and contacts dropped by the merge.

| Field | Meaning |
|---|---|
| `item` | Item number. Gearbox and the server can number items differently, so it is shown but not compared |
| `placement` | The touched shape's rotation and position |
| `point`, `other_point` | Contact points. `other_point` is null when the contact doesn't use it |
| `normal`, `penetration` | Contact direction and push-out vector |
| `material`, `car_material` | Surface material numbers of the other shape and the car |
| `flags` | 1 for a face contact, 2 if `other_point` is used |

`BUILD.txt` then also lists the first five substeps whose contacts differ, with the number that are fully equal, and names the touched item. The `mesh 112-220` is the vertex and triangle count in Gearbox, as in the file names of the [crystal mesh comparison](../crystal_mesh/). After the first difference the cars take different routes, so judge only the first unequal substep.

## Example: replay 216178

Untouched, on map 42549 (`mgvk72iaa9rDxqTm_fmmIbIHPU7`). The server and both builds finish in 28816 ms with 4 checkpoints and 1 respawn, so this is **not a newly exact replay**.

The body audit's first unequal sample is at 17,514 ms. The cause is the solve one substep earlier, at 17,512 ms. The car and all seven contact points and normals are equal there. Contacts 4–6 touch moving body 42, an `ObstacleTurnstile16mTriple` with skin `ItemObstacleLeftLevel2`. Its local center is the first unequal value.

| 17,512 ms, contact 4 | a00b0b5 | Server and patched build |
|---|---|---|
| Local center | (0, 0, 0) | (3.8035002, 2, 0.0023069382) |
| Approach speed | −136.26585 | −136.26598 |
| Row 4 bias | 0.000296246 | 0.00018552013 |
| Car X velocity after pass 1 | 0.11232543 | 0.11243528 |
| Car X velocity after pass 4 | 0.2886258 | 0.2887362 |

Gearbox cloned the body because its skin overrides a visual material, and the clone lost its center. That changes the lever arm in `v + ω × (point − center)`. `obstacles.patch` holds the changes from `111ba39`, which keep the original body for validation. In this window 252 values differ before the patch. All 65 records match after it.

## Example: replay 123038, before the solver

Untouched, on map 22004 (`DOOl5RFXGD_E2v739Iq9Vle9_Xg`). The server and all three builds finish in 44887 ms with 6 checkpoints, 1 respawn and the same splits, so this is **not a newly exact replay**. The solver stage stops here, as the server solves no contact in this window.

| Contacts with static item 7666 | Server | 32662a8 | 201b942 and b1eff77 |
|---|---|---|---|
| At 37,478 ms | 1 | 2, none equal | 1, equal |
| At 37,480 ms | 5 | 3, none equal | 5, all equal |
| First point X at 37,478 ms | 730.1658 | 730.1713 | 730.1658 |

`32662a8` reads the item's crystal chaos range in the wrong order, which moves the vertices of its collision mesh. `201b942` corrects the order. All 10 records match after it.

The log was also checked on other windows. On replay 106959, 12,000 to 16,000 ms, all 6,101 contacts are equal in `b1eff77`. On replay 216178, 17,440 to 17,530 ms, all 160 are equal, including those with the moving turnstile.
