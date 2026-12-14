# Crystal mesh comparison

**Check whether Gearbox builds a map's deformed crystal items with the same collision meshes as the dedicated server.** Custom items with deformed crystals are rebuilt when the map loads. This saves the meshes from both programs and compares vertex bits and triangle order. It only loads the map and never drives.

This is a diagnostic. It adds no qualifying fixes. Use `pr_summary` to count those.

## Run it

You need Linux x86-64, Bash, GNU coreutils, util-linux, Git, Python 3.11+, a Python-enabled GDB with permission to debug a child, unprivileged user namespaces, Rust 1.99 through rustup and cached Cargo dependencies. Start in `tools/replay-validation/` with the dedicated server, its own Packs directory, the game's Packs directory and an untouched `ID.Replay.Gbx`. The map comes from the replay.

```bash
bash tools/crystal_mesh/run.sh /path/to/server/TrackmaniaServer /path/to/server/Packs \
  /path/to/game/Packs /path/to/33141.Replay.Gbx cfce74a f5a3572
python3 -B -m unittest tests.test_crystal_mesh      # no game files needed
```

List one or more builds after the replay.

| Build | What runs |
|---|---|
| `REVISION` | That commit of the enclosing Gearbox checkout |
| `REVISION+FILE.patch` | The commit with a patch applied |
| `FILE.probe` | A probe saved by an earlier run, with no build |

Set `GEARBOX=/path/to/checkout` to take revisions from another clone. Uncommitted changes are never included.

- **Build pin:** the server must have SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The script checks its copy and stops on any other build. Don't override it.
- **Private and offline:** the server copy and the probes run in a network namespace that has only an unused loopback interface. Cargo runs offline with one job.
- **Read only:** GDB sets one temporary breakpoint, reads memory and kills its own server process. The hook is added to a disposable checkout, so your own checkout is untouched.
- **Revisions:** a revision needs `embedded_map` and `open_for_validation`. The script also stops if `crystal.rs` no longer matches the place where it adds the hook. Update `instrument.py` in that case.

## Read the result

The output is in `.cache/crystal_mesh/ID/`. The script never overwrites it, so move or delete it before repeating, including after a failed run. Keep it out of Git, since it holds copies of the server and replay.

| File | Contents |
|---|---|
| `BUILD.txt` | The comparison |
| `BUILD.log` | The probe's result or load error |
| `BUILD.probe` | The instrumented adapter, reusable for another replay |
| `meshes/server/`, `meshes/BUILD/` | One file per mesh, named `INDEX-VERTICES-TRIANGLES`: f32 positions, then u32 corners |
| `server.log`, `builds.txt`, `replay.sha256`, `SHA256SUMS` | GDB output, source trees and file hashes |

Two builds take about 4 minutes on one core and 330 MB. Saved probes take under a minute. Delete `target/` and `sim/` when done. Block catalogs stay in `.cache/crystal_mesh/catalogs/`, 266 MB per build and at most four, so they don't push other builds out of Gearbox's own cache.

| Verdict | Meaning | Passes |
|---|---|:-:|
| `exact` | A server mesh has the same vertices and triangles, byte for byte | yes |
| `renumbered` | The same triangles in the same order, but the vertices are stored in another order | yes |
| `empty` | Gearbox built no triangles. Nothing was compared | yes |
| `vertex sharing differs` | The same triangles in order, but corners share vertices differently | no |
| `order differs` | The same triangles in another order | no |
| `differs` | Anything else | no |

Every mesh that isn't `exact` or `empty` is printed with the server mesh that shares the most triangles. That mesh is only the best guess. With 0 shared triangles it is just the one closest in size.

Compare saved meshes again with the command below. It exits with 0 if every mesh passes, 1 if any doesn't and 2 if there is nothing to compare or a file is damaged.

```bash
python3 -m tools.crystal_mesh.compare .cache/crystal_mesh/33141/meshes/{server,f5a3572}
```

If a probe fails, its result starts with `PROBE FAILED`. The meshes it built before the error are still compared, but the counts are incomplete and can look perfect. The remaining builds still run, and the script exits with a nonzero status at the end.

## What a match proves

**Matching is by content, not by item.** Neither side records item names. `exact` means the server had that mesh in memory, not that it belongs to the same item or is placed correctly.

- **False matches** are possible where meshes are tiny or repeated, such as two triangles or a plain box. Two Gearbox meshes can match the same server mesh. The last line counts distinct matched meshes, so compare it with the passes above. None of the 138 meshes in the example below matched the server's meshes for either of the other two maps.
- **Stray server meshes** are possible too. The server's meshes are found by the shape of their array headers in writable memory, so the folder can hold freed copies and unrelated data that looks like a mesh.
- **False differences** are possible if the server keeps a mesh with spare array capacity, in file-backed memory or behind an unread page. The scan skips those. `server meshes N unread pages N` reports unread pages, normally 1. Check the nearest mesh before blaming Gearbox.

The comparison runs from Gearbox to the server only.

- Unmatched server meshes are normal, since the server also holds blocks and compiled items. The count says nothing about a mesh that Gearbox failed to build. Use the [map loader](../map_load/) and [item diagnostics](../item_models/) for that.
- Only collision layers of crystals are saved. Trigger shapes, compiled items, materials, gameplay surfaces and placements aren't compared.
- A match can't explain a trajectory, and equal meshes don't make a replay exact.

## Example: three maps

Untouched originals. cfce74a lacks the edge insertion in f5a3572, which splits crystal edges where the server inserts a vertex.

| Recording | Map | Server meshes (distinct) | cfce74a | f5a3572 |
|---|---|---:|---|---|
| 33141 | 26583 | 303 (277) | 9 exact, 1 renumbered, 1 differs, 1 empty | 10 exact, 1 renumbered, 1 empty |
| 92758 | 23165 | 266 (249) | **load failed** after 23 exact, 1 empty | 24 exact, 1 empty |
| 54446 | 39110 | 343 (329) | 102 exact, 1 differs, 12 empty | 103 exact, 12 empty |

On 33141, cfce74a opens the map without an error but builds one mesh with 15341 vertices and 52240 triangles. The server has 15334 and 52212, and 52168 triangles are shared. A map that loads can still have the wrong collision.

On 54446, the 103 exact meshes are 102 distinct ones. The smallest have two triangles, so those four are weak evidence.

The server doesn't finish 33141 and 92758, so neither can be a qualifying fix.
