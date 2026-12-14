# Crystal group scan

**Find custom items whose crystal modifiers refer to groups that aren't in use.** The dedicated server drops such a group when it merges a layer. A modifier that refers to it then takes every face merged so far. This reads embedded items only. It opens no packs and never drives or starts the server.

## Run it

You need a Gearbox checkout that contains combined commit `07bec33`, Rust 1.99 and cached Cargo dependencies.

```bash
find /path/to/files -name '*.Gbx' | bash tools/crystal_groups/run.sh /path/to/gearbox /path/to/new-folder
python3 -B -m unittest tests.test_crystal_groups   # no game files needed
```

The script clones the checkout, applies `record.patch` to the clone and builds there with its own target, which it deletes afterwards. The patch only records what the importer reads.

| Variable | Use |
|---|---|
| `JOBS` | Threads, 2 by default |
| `LAYERS_ONLY=1` | Skip building the crystals. Copies and surface hashes are missing |
| `REVISION`, `PATCH` | Override the pinned revision or the instrumentation patch. The included patch also works on b95a267. |

**Map 26430 takes about 4 minutes** (replays 36831, 45615 and 45872 too). Its StadiumHider item has no unused group. Leave them out or use `LAYERS_ONLY`.

## Read the result

`report.json` lists each crystal where the pre-fix loader and the reconstructed server rule select different faces. This is a prediction based on the group flags. Confirm the result against a server trace before drawing conclusions about individual collisions.

- `unusedRefs` counts the references to unused groups. An entry with 0 differs for another reason.
- `effect` is `repeats` if the same faces are only taken more often, else `other faces`.
- `copies` is the number of tiles of a deformation. Faces are per tile.
- `approximate` marks a state that depends on an earlier modifier the report can't follow exactly.

`scan.jsonl` has every recorded layer, and a hash of the built collision surface. Compare those hashes between two revisions to see which crystals a change affects.

## Results, 2026-12-15

The b95a267 scan covered 7,077 maps and 4,773 replays with 56,539 distinct embedded files. Map 187733 can't be read. 1,088 of the 14,321 crystals have an enabled modifier.

| | Crystals |
|---|---:|
| With unused groups | 61 |
| Of those, with any modifier | **1** |
| With faces in an unused group | 0 |
| With a used group below an unused parent | 0 |

The one crystal is `MainRoad5SBnkupCurf1` on map 37160, in the map and in replay 65491. `cases.jsonl` has replays with hashes to use as the target and as controls.

Two more crystals are reported with `unusedRefs` 0, `SpectatorPlace2` on map 38854 and `Harvester` on map 250992. Their mirror refers to a parent group. The server's selection includes child groups, but Gearbox mirrors only the faces directly in the parent. No server trace has confirmed this yet.

## Server rules

Read from the server with SHA-256 `3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779`. The trace on map 37160 confirmed the first two rules.

- The flag is used as stored. The server never works it out from the faces. (load `0x1864d7c`, merge `0x16e1d52`)
- An unused group gets index -1, and selecting -1 takes every face of the merged mesh, newest first. That includes other layers. (select `0x1882151`)
- A parent that is unused also becomes -1, so its children turn into roots. (`0x16e1e73`)
- A layer without faces, edges or vertices isn't merged, and references to it are skipped. (`0x16e191b`)
- Smooth, translate, rotate, scale, mirror, subdivide, chaos and deform all use this selection. (`0x16f34f0` and five direct calls)
- The number of copies is `lroundf(arc / width)` with no upper limit. (`0x16f0345`)

## Safe limits

Neither b95a267 nor 0d6dec6 limits the faces a deformation builds. The only size check, `copies <= u32::MAX / ids.len()`, counts distinct vertices, so repeated references don't count towards it. Both the references and the copies come from the file.

| | Faces built |
|---|---:|
| Median, 99th percentile and largest deformation in the archive | 928, 24,080, 42,924 |
| `MainRoad5SBnkupCurf1` with the server's rule | 31,488 |
| `DecoWallToRoadBumpX2`, per copy, if a deformation referred to all its groups | 210,455 or more |
| StadiumHider on 26430, from smooth subdivision only | 262,400 |

Cost on 0d6dec6, from a synthetic crystal and one run each:

| Faces built | Made of | Time | Peak memory |
|---:|---|---:|---:|
| 200,000 | 100 references, 1,000 separate faces, 2 copies | 0.2 s | 0.08 GB |
| 1,000,000 | 500 references, 1,000 separate faces, 2 copies | 1.8 s | 0.33 GB |
| 967,272 | 1 reference, 984 separate faces, 983 copies | 8.0 s | 1.6 GB |
| 200,000 | 100 references, 1,000 faces on the same 4 corners, 2 copies | 17 s | 0.07 GB |

A limit of 2^20 faces per deformation is 24 times the largest one in the archive. Check it with `checked_mul` twice and return an error if either count overflows. Check selected faces before filling `source_faces`, then faces times copies before building the repeated mesh.
