# Item collision diagnostics

Three offline, read-only Gearbox diagnostics for maps whose items report
`item has no decoded collision parts`, or whose moving solids may be missing.

| Example | Crate | Shows |
| --- | --- | --- |
| `item_models PACKS MAP_OR_REPLAY [--match TEXT]` | gearbox-packs | Placements, decoded model tree and raw nodes of each item |
| `shared_shapes PACKS < FILES` | gearbox-packs | Collision shapes stored as a link to an earlier node, for a list of maps and replays |
| `shared_shapes PACKS --packs` | gearbox-packs | The same for the game packs |
| `moving_bodies PACKS MAP_OR_REPLAY` | gearbox-world | Each moving solid's shape, surface IDs, swept box and the grid blocks it crosses |

All three commands accept a standalone map or a file ending in `.Replay.Gbx`
(case insensitive). Use the replay to inspect the map and items stored in that
recording. Two files with the same map UID can contain different geometry.
The tools only inspect the map. They do not drive the ghost, and `moving_bodies`
uses the default world settings.
Its body numbers are the `mN` goals of the [route probe](../route_probe/),
which searches inputs that steer the car near a point on a body.

`shared_shapes` reads the raw archives, so it finds links a given Gearbox
revision drops without an error. `moving_bodies` ignores free-placed blocks, so
an empty block list doesn't mean a body is away from the road.

Run these commands from `tools/replay-validation` after setting `TM_PACKS` and
`MAP` to the installed Packs directory and a local Map.Gbx file. The first
build requires a populated Cargo cache for offline use.

```sh
export XDG_CACHE_HOME="$PWD/.cache/xdg"
cargo +stable build --locked --offline --release --manifest-path tools/item_models/Cargo.toml
bin=tools/item_models/target/release
"$bin/item_models" "$TM_PACKS" "$MAP" --match SnowCarTraffic
printf '%s\n' "$MAP" | "$bin/shared_shapes" "$TM_PACKS"
"$bin/moving_bodies" "$TM_PACKS" "$MAP"
```

`moving_bodies` requires a map that Gearbox can open. Use `shared_shapes` and
`item_models` first on maps that fail during preparation, including 150312 on
`a00b0b5`.

Use a separate Cargo target directory for each checkout to avoid reusing
compiled packages from a different revision.

## Map 150312

`SnowCar\SnowCarTraffic_60kph_2.Item.Gbx` is a moving gameplay solid. Its variants are prefabs of `DynaObject`s with a kinematic
constraint. The object's collision shape is a car-sized mesh (1.8 x 1.7 x 3.6 m)
with physical surface IDs. Later variants link back to the node of an earlier
variant's shape instead of repeating it. Gearbox `a00b0b5` followed such links
for static objects but dropped them for moving objects.

- Variants 2 and 4 (28 placements) lost their only shape, which is the reported error.
- Variant 5 (9 placements) kept one of its two cars and lost the other without an error.

An experimental change that follows the links loads 46 cars. Twelve drive 32 m in 1.92 s
(60 km/h) and 34 turn half circles. The map has no TMX replay or author ghost, so
this is map evidence only. No run confirms the contacts against the server.

## Comparing a replay and a standalone map

For example, the archived 195010 map and the map embedded in original replay
223744 have the same UID. Inspect the shapes from both files directly.

```sh
printf '%s\n' "$MAP" "$REPLAY" | "$bin/shared_shapes" "$TM_PACKS"
"$bin/item_models" "$TM_PACKS" "$REPLAY" --match Prometheus
"$bin/moving_bodies" "$TM_PACKS" "$REPLAY"
```

On the stock tools branch, both files give 15 moving bodies. The waterfall
and rain effects reuse earlier shape nodes. Following those links in a local
experiment on `424df55` produced 84 moving bodies plus the car, matching
the dedicated server on all 24,932 paired updates. Another 139 server calls
had no counterpart. Each effect's tiny mesh sits over 10 km from its local
origin. The car stayed within 1.62 km of those origins at every paired update.
This explains a body count discrepancy without demonstrating a missed hit.
Both builds finish in 52,128 ms with ten checkpoints and zero respawns.
