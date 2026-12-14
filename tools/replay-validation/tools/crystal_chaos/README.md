# Crystal chaos trace

**See how the dedicated server displaces the vertices of a map's crystals.** A chaos layer moves each selected vertex by a seeded random distance. This prints the range, seed, number of draws and first three draws of every chaos layer the server applies while it loads a replay's map. It runs only the server, never Gearbox.

This is a diagnostic. It adds no qualifying fixes. Use `pr_summary` to count those.

## Run it

You need Linux x86-64, Bash, GNU coreutils, util-linux, Python 3.11+, a Python-enabled GDB with permission to debug a child, hardware breakpoints and unprivileged user namespaces. Start in `tools/replay-validation/` with the dedicated server, its own Packs directory and an untouched `ID.Replay.Gbx`. The map comes from the replay.

```bash
bash tools/crystal_chaos/run.sh /path/to/server/TrackmaniaServer /path/to/server/Packs \
  /path/to/114820.Replay.Gbx
python3 -B -m unittest tests.test_crystal_chaos      # no game files needed
```

- **Build pin:** the server must have SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The script checks its copy and stops on any other build. Don't override it.
- **Private and offline:** the server copy runs in a network namespace that has only an unused loopback interface.
- **Read only:** GDB sets two hardware breakpoints and reads registers. The server's code and data aren't changed. The replay is validated once without GDB and once with it, and the script fails if the two verdicts differ.

Results go to a new folder `.cache/crystal_chaos/ID/`. Move or delete it before tracing the same replay again. It holds `report.txt`, `layers.jsonl`, both verdicts, the logs and a 30 MB server copy in `server/`. The verdicts contain account IDs, so keep them out of Git.

## Read the result

Expected for the untouched recording 114820 on map 23289:

```
map oO5Ue7xmbb7BCSBhFoVbefvFjv1 valid Time 267110 NbCheckpoints 14 NbRespawns 2
from -0.0500000007 to 0.200000003 seed 3041934647 draws 731 0x3e3784a2 0x3e0f9a53 0x3cff4b96
1 chaos layers applied
```

- Draws are the float bits of the distances, after scaling to the range.
- Layers are listed in the order the server applies them. One stored layer can appear several times. With 0 draws it moved nothing.
- `0 chaos layers applied` means the map loaded and has none. An unreadable replay fails instead.
- `rejected` runs still give a usable trace, since the map loads before the drive.
- Items aren't named. Match a layer by its range and seed.

To check the resulting vertices, use the [crystal mesh comparison](../crystal_mesh/).

## What the server does

Offsets are hexadecimal, relative to the pinned executable. Calls, arguments and draws were observed. Names are inferred.

1. `16f2220` reads a version 1 layer as a float into `+4c`, the seed into `+50`, then a float into `+48`.
2. `16f6060` receives `+48` and `+4c` as its first two floats and passes them in that order to `1ab5850`.
3. `1ab5850` steps the generator and returns `from + r * (to - from)`.

So a map stores the upper distance, the seed and then the lower distance. The server doesn't sort them. Reading the two in the wrong order moves every displaced vertex to the opposite end of the range.
