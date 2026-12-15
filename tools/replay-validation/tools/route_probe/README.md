# Route probe for maps without recordings

**Diagnostic only.** `route_probe` searches synthetic inputs in Gearbox that
steer the car from a map's start towards a list of goals: stationary world
points, or points on moving bodies that follow the body. Use it on maps that
have no replay or author ghost, to find a route near a moving obstacle before
you check it on the dedicated server. Its output is a probe. It is never a
run, a time or evidence of contact, and it must not reach a qualification log.

It runs Gearbox only. It reads the packs and the map and writes one new file.
It doesn't contact a server or TMX.

## Build and run

The probe needs a Gearbox revision with dedicated server obstacle bodies
(`Prepared::new_for_target`, from `56f8ba8`). The packages on this tools
branch are older, so build it in a disposable copy of the Gearbox revision
you want to probe. Copy `tools/route_probe` and `tools/item_models/input.rs`
to the same paths in that copy, then run from its `tools/replay-validation`
with `TM_PACKS` set to the installed Packs directory. The lock file matches
`ff5b066`. If Cargo refuses it on another revision, drop `--locked` in the
copy. The build needs a populated Cargo cache. Use a separate Cargo target for
each revision.

```sh
export XDG_CACHE_HOME="$PWD/.cache/xdg" CARGO_TARGET_DIR="$PWD/.cache/route_probe-target"
cargo +stable build --locked --offline --release --manifest-path tools/route_probe/Cargo.toml
cargo +stable test --locked --offline --release --manifest-path tools/route_probe/Cargo.toml
probe="$CARGO_TARGET_DIR/release/route_probe"
"$probe" [--beam N] "$TM_PACKS" MAP_OR_REPLAY EDITS_OUT.json SECONDS GOAL... > report.json
```

| Argument | Meaning |
| --- | --- |
| `--beam N` | Candidates kept after each step, 1 to 1000. Default 80. |
| `MAP_OR_REPLAY` | A `.Map.Gbx`, or a `.Replay.Gbx` whose embedded map to use. The replay's ghost is not driven. |
| `EDITS_OUT.json` | A new `.json` path for the inputs. The tool refuses an existing file and never writes anything else. |
| `SECONDS` | Race time to search, a whole number from 1 to 120, rounded down to whole 300 ms steps. |
| `GOAL` | `X,Y,Z` in world metres, `mN:X,Y,Z` or `bN:X,Y,Z`. Goals are visited in order. |

Progress goes to stderr. The report goes to stdout, so redirect it to a file
of your choosing. On a bad argument, an unreadable file, a map that Gearbox
can't prepare or a goal that names no body, the tool exits with 2 before it
writes anything.

## Goals on moving bodies

A body goal is a point in the body's local frame. The tool resolves it when
the race starts, then follows that body each tick, so the goal moves with it.

| Form | Body |
| --- | --- |
| `mN:X,Y,Z` | Body `N` as `tools/item_models/moving_bodies` numbers it: kinematic constraint `N` of the map. |
| `bN:X,Y,Z` | Position `N` of Gearbox's body array at 0 ms. This is the slot order the [body audit](../body_audit/) compares with the server, and TMT-158's `route.rs` used. |

Prefer `mN`, so that you can read the body's shape and path from
`moving_bodies` first. The two agree on the maps checked so far, 150312 and
195010 on `ff5b066`, where the moving bodies come first in order and the car is
the last body. They can differ on a map with bodies that have no constraint.
The report gives both numbers for every goal (`movingBody`, `bodyArray`), so
check them before you compare with a body audit. A goal on the car itself, on
an index past the end or on a body that is not active is an error.

The body's origin is often far from its shape. Pick the local point from the
`size` box that `moving_bodies` prints, usually its centre. On 150312 the
second car of each `SnowCarTraffic_60kph_2` variant 5 placement (body 57) has
the box `[-22.23, 0.14, -1.64]` to `[-20.44, 1.79, 1.94]`, so aim at
`m57:-21.33,0.96,0.15`, not `m57:0,0,0`, which is 21 m away.

If a body leaves the world, its goal stops being measured. A body that a
Gearbox revision drops can't be a goal on that revision. An index then names
a different body or none, so compare `moving_bodies` on the same build.

## The search and its limits

- The car starts from the map's default start with the default car, in
  dedicated server mode for obstacle bodies, as there is no recording to take a
  start, seed or car from. No input is held through the countdown.
- Every 300 ms each candidate tries 11 fixed control sets: steer 0, ±50 or
  ±127, with and without gas and brake. There are no respawns and no finer
  steering. A route that needs other inputs won't be found.
- Candidates are ranked by goals reached, then by straight-line distance to
  the current goal. Only one candidate is kept per goal, 4 m cell and 6 m/s
  speed band. The search is greedy. Walls, gaps and long detours can keep it
  in a dead end, and a short horizon can stop it before a body comes round.
  TMT-158 got no closer than 16 m to a variant 4 car on 150312 in 12 s.
- The next goal starts once the car's origin comes within 6 m of the current
  one. Measurement for the next goal begins on the following 10 ms tick.
  Passing a later goal early gives no credit toward that goal.
- The returned route is the candidate with the most goals reached, then the
  smallest closest approach to its current goal, over all steps.
- Measurement stops when the car leaves the world and Gearbox frees its body.
  Its last position would otherwise stay behind while bodies sweep through it.
  `carLeftAtRaceMs` gives the time.
- It is deterministic: the same build, packs, map and arguments give the same
  output.
- Run time grows with `SECONDS` and `--beam`. On one core, 8 s with beam 80 on
  150312 (70 moving bodies) took about 10 s. 12 s on 211235 took 5 s.

## Output

`EDITS_OUT.json` is an array of input editor edits, three for each 300 ms step
from 0 ms:

```json
[{"action":"steer","fromMs":0,"toMs":300,"value":-127},{"action":"accelerate","fromMs":0,"toMs":300,"value":1},…]
```

`GbxExport MAP DONOR.Replay.Gbx --ghost-out PROBE.Ghost.Gbx --edits EDITS_OUT.json`
(see `tools/gbx`) writes them over a donor recording's inputs as a new ghost,
for a server or trace probe. The donor's inputs must cover the edited window.
The result is an edited probe of another recording. Keep it, the edits and the
report apart from original recordings, the archive and reference logs.

The report on stdout always has `"diagnosticOnly": true`:

| Field | Meaning |
| --- | --- |
| `currentGoal` | Index of the goal the route ended on. Every earlier goal came within 6 m. |
| `goals[].closestM` | Smallest distance between the car's origin and the goal point from that goal’s activation through the end of the route. `null` if never measured. |
| `goals[].atRaceMs`, `carOrigin`, `goalWorld` | When that was, and both points in world coordinates. |
| `goals[].movingBody`, `bodyArray`, `worldAtStart` | The resolved body in both numberings, and the goal's position at 0 ms. |
| `end` | Race time, car position, checkpoints, `finish` and `carLeftAtRaceMs` at the end of the returned route. |

## Reading the closest approach

`closestM` measures the distance between two points. It doesn't test
collision and doesn't show contact. The car's origin is not its hull, the
goal is one point of a shape, and both move between the 10 ms samples.

- A few metres from a car-sized body's centre is close enough to be worth a
  server check. It is not a hit.
- Under a metre between two car-sized bodies' centres suggests their shapes
  touch or overlap in Gearbox. On 150312 the route at body 57 came to 0.71 m
  at 7,000 ms, with the car carried along beside and above the traffic car's
  centre at 5 to 9 m/s. Treat that as a reason to trace the run on the
  server, not as a contact.
- A large value says only that this search didn't get closer. Another start,
  a wider beam, a longer horizon or an intermediate world goal may.
- A `finish` or checkpoint count comes from synthetic inputs. It is no time
  and never a qualifying result.

To confirm a contact, turn the edits into a probe ghost and run it on the
pinned dedicated server with the [body audit](../body_audit/) or the
[contact window trace](../contact_window/), as TMT-158 did. Only the server's
car leaving the no-contact path next to that body shows a hit.

## Smoke checks

On `ff5b066` (offline, private copies of the maps):

| Map | Goals | Result |
| --- | --- | --- |
| 150312, no recording | `m57:-21.33,0.96,0.15`, 8 s | 0.71 m at 7,000 ms. `b57` gives byte-identical edits. |
| 211235 | `848,98,848` then `848,90,1072`, 12 s | 3.2 m at 6,950 ms, then 4.0 m at 11,950 ms |
