# Waypoint spawn comparison

**Check whether Gearbox reads the same item-local spawn poses as the dedicated server, for maps whose start or checkpoints fail or look wrong.** The server is traced while it loads the map and looks up each item's spawn in its crystal layers. Gearbox reads the same embedded items. The two sets of 12-word poses (a 3×3 rotation, then a position, as f32 bits) are compared word for word. It loads the map only and never drives, so it needs no replay.

This is a diagnostic. It adds no qualifying fixes. Use `pr_summary` to count those.

## Run it

You need Linux x86-64, Bash, GNU coreutils and procps, util-linux, iproute2, Git, Python 3.11+, a Python-enabled GDB with four hardware breakpoints and permission to debug a child, unprivileged user namespaces, Rust through rustup and cached Cargo dependencies. Start in `tools/replay-validation/` with the dedicated server, its own Packs directory and an untouched `ID.Map.Gbx`. Game Packs aren't needed.

```bash
GEARBOX=/path/to/gearbox bash tools/waypoint_spawn/run.sh /path/to/server/TrackmaniaServer \
  /path/to/server/Packs /path/to/54158.Map.Gbx 56f8ba8 0445da2
python3 -B -m unittest tests.test_waypoint_spawn      # no game files needed
```

List one or more builds after the map.

| Build | What runs |
|---|---|
| `REVISION` | That commit of the Gearbox checkout |
| `REVISION+FILE.patch` | The commit with a patch applied |
| `FILE.probe` | A probe saved by an earlier run, with no build |

`GEARBOX` defaults to the enclosing checkout (`../..`). Uncommitted changes are never included. `JOBS=2` builds with two jobs instead of one. `SETTLE=N` waits N seconds after the console reports the load, 10 by default, before waiting for 3 quiet seconds. The lookups come after that console line, so don't lower it.

The first build takes a few minutes, and each further revision about half a minute with two jobs. With saved probes a map takes under a minute.

- **Build pin:** the server must have SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The script checks its copy and stops on any other build. The offsets fit only that build. Don't override it.
- **Private and offline:** the server copy runs in LAN mode in its own user, network and PID namespace, which has only a loopback interface. The probes run in a namespace like it. Cargo builds offline with its own target in the output folder, and the target, checkout and server copy are deleted when the script ends.
- **Read only:** GDB sets four hardware breakpoints and reads registers and memory. The server's code and data aren't changed and no memory is searched. The probe is a Cargo example copied into a disposable checkout, so your own checkout is untouched.
- **Revisions:** a revision needs `gearbox_packs::spawn::{item_landmark, item_waypoint_tag}`. Each build is made before the server starts, so one that doesn't build stops the run early.

## Read the result

The output is in `.cache/waypoint_spawn/ID/`. The script never overwrites it, so move or delete it before repeating, including after a failed run.

| File | Contents |
|---|---|
| `BUILD.txt` | The comparison |
| `BUILD.jsonl`, `BUILD.log` | The probe's rows and its errors |
| `BUILD.probe` | The probe, reusable for another map |
| `server.jsonl` | Each item spawn lookup: whether it found a spawn, the pose and the crystal's layer list. Then each custom block layer list and an `end` line |
| `console.txt`, `server.log`, `settle.txt` | The server's load lines, the GDB output and the wait used |
| `builds.txt`, `map.sha256`, `SHA256SUMS` | Source trees and file hashes |

Run the comparison again on saved files with the command below.

```bash
python3 -m tools.waypoint_spawn.compare .cache/waypoint_spawn/54158/{server,0445da2}.jsonl
```

| Exit | Meaning |
|:-:|---|
| 0 | Every distinct Gearbox waypoint pose was returned by a server lookup, and every pose a server lookup returned belongs to an embedded item that Gearbox reads |
| 1 | Something below is marked in capitals |
| 2 | Nothing was compared: an input is empty, cut off, malformed or inconsistent |

| Line | Meaning | Passes |
|---|---|:-:|
| `covered` | A server lookup returned this waypoint item's pose. The count is of lookups, not placements | yes |
| `not compared … identity` | Gearbox gives the identity for an item without a spawn too, and a server lookup without a spawn has no pose to match | yes |
| `server pose of a non-waypoint item` | The server looked up a spawn on an item that isn't a waypoint, and Gearbox gives the same bits | yes |
| `shared` | Several Gearbox items have the same pose, so the lookups can't be assigned to any one of them | yes |
| `MISSING` | No server lookup returned this waypoint pose | no |
| `EXTRA` | A server lookup returned a pose that no embedded item has in Gearbox | no |
| `UNREADABLE`, `UNREADABLE TYPE` | Gearbox can't read a waypoint item's pose, or can't tell whether an item is a waypoint | no |
| `NOT COMPARED: … custom block` | The server looked up spawns on custom blocks. Those aren't compared | yes, but incomplete |

A probe that fails or prints no final line marks its build `PROBE FAILED` or cut off, and the script exits with 1 after the other builds.

The trace is written only when it is complete. The script stops before running a probe if the server stopped by itself, GDB stopped for anything but the SIGINT that `server.sh` sends after writing its marker (a SIGPIPE or SIGSEGV, say), a breakpoint failed, a lookup had no return or came from an unknown caller, or the console doesn't report `Load succeeds`. The comparison also refuses a lookup whose result disagrees with its layer list: a spawn must come from the first layer of kind 15 or 16, with that layer's position bits.

## What a match proves

**Matching is by content, not by item or placement.** Neither the lookup nor the pose names an item. `covered` means the server returned that pose during the load, not that it read it from that item or placed it there. Duplicates are reported rather than resolved.

- The poses are local to the item. World landmarks, placement, rotation snapping and the start selection aren't compared. Use the [map loader](../map_load/) to check that the map prepares and opens.
- Only items embedded in the map are read. A lookup on a pack item, if one has a spawn, shows as `EXTRA`.
- Custom block waypoints are only counted.
- The trace stops `SETTLE` seconds after the console reports the load, and at least 3 seconds after the last lookup. A lookup made later, such as in a running match, isn't seen. Both maps below gave the same trace with 10 and 30 seconds.
- A lookup is recorded only from its two known callers. Another caller stops the trace rather than being skipped.
- Nothing is driven, so a match says nothing about a replay's time, checkpoints or route.

## Results, 2026-12-15

Untouched archive maps, pinned server. Revisions from the private clone with 0445da2. `12f0c70-on-56f8ba8.patch` is the layer 18 reader of TMT-157 on upstream.

| Map | Server lookups (with a spawn, distinct) | 56f8ba8 | 56f8ba8 + layer 18 patch | c40189f | 0445da2 |
|---|---|---|---|---|---|
| 54158 | 31 (6, 6) | 1 unreadable spawn, 1 extra | 6 of 6 | 1 unreadable spawn, 1 extra | 6 of 6 |
| 27764 | 39 (37, 36) | 35 of 35 | | | 35 of 35 |

- On 54158 the start item `CH-StartT` has layers `[0,18,0,15,0]`. Without the patch Gearbox fails on it with `unsupported spawn crystal layer type 18`, and the server's start pose is reported as extra. Two decoration items fail in the same way but are never looked up as waypoints. `CH-CheckpointT` has its spawn before a layer 18 and matches on every build.
- On 27764, which has no layer 18, the one server pose outside the waypoints is that of `FakeStartFull`, a non-waypoint item for which Gearbox gives the same bits. Two checkpoints share one pose, so the 2 lookups for it can't be assigned.
- The 31 lookups traced on 54158 with hardware breakpoints equal those of TMT-157's earlier trace with software breakpoints.
- No replay drives 54158, so none of this is a qualifying result.

## Server rules

Read from the pinned server for TMT-157. Names are inferred from the stripped code.

- `18d9ca0(model, pose)` looks up an item's spawn. Its crystal is at `model+0x20`, and the crystal's layer list at `+0xf0` (pointer, count). It's called from `c0c01e` and `c0cad0`. The low bit of the result says whether a spawn was found, and the pose is written to the second argument.
- It takes the **first** layer of kind 15 (position and yaw, pitch and roll in degrees) or 16 (position only). The enabled flag at `+0x30` isn't checked.
- Layer kind 18 holds light model references (count at `+0x50`) and 52-byte records (count at `+0x60`).
- `c0bc00` is just before the custom block loop over a layer list (`rax`, `rcx`).
