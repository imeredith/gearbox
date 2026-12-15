"""Match the item-local spawn poses the server looked up with Gearbox's, word for word.

Usage: python3 -m tools.waypoint_spawn.compare SERVER.jsonl GEARBOX.jsonl
Exit 0: every Gearbox waypoint pose was looked up by the server and every server spawn
pose belongs to some Gearbox item. 1: a pose is missing, extra or unreadable.
2: an input is empty, cut off, malformed or inconsistent, so nothing was compared.
"""
import json
import re
import sys
from collections import Counter, defaultdict

WORD = re.compile(r"[0-9a-f]{8}")
IDENTITY = ("3f800000", "00000000", "00000000", "00000000", "3f800000", "00000000",
            "00000000", "00000000", "3f800000", "00000000", "00000000", "00000000")
SPAWN_LAYERS = (15, 16)


class Invalid(ValueError):
    """The input can't be compared."""


def rows(path):
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line for line in f.read().splitlines() if line.strip()]
    except UnicodeDecodeError as error:
        raise Invalid(f"{path}: {error}") from None
    if not lines:
        raise Invalid(f"{path} is empty")
    out = []
    for number, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise Invalid(f"{path}:{number}: {error}") from None
        if not isinstance(row, dict):
            raise Invalid(f"{path}:{number}: not an object")
        out.append(row)
    return out


def pose(value, where):
    if not (isinstance(value, list) and len(value) == 12
            and all(isinstance(w, str) and WORD.fullmatch(w) for w in value)):
        raise Invalid(f"{where}: a pose is 12 lowercase hex words")
    return tuple(value)


def check_layers(layers, where):
    if layers is None:
        return None
    if not isinstance(layers, list):
        raise Invalid(f"{where}: layers must be a list or null")
    for layer in layers:
        if not (isinstance(layer, dict) and isinstance(layer.get("kind"), int)):
            raise Invalid(f"{where}: a layer needs an integer kind")
        if layer["kind"] in SPAWN_LAYERS:
            n = 6 if layer["kind"] == 15 else 3
            bits = layer.get("bits")
            if not (isinstance(bits, list) and len(bits) == n and all(isinstance(w, str) and WORD.fullmatch(w) for w in bits)):
                raise Invalid(f"{where}: layer {layer['kind']} needs {n} hex words")
        if layer["kind"] == 18 and not all(isinstance(layer.get(k), int) for k in ("refs", "records")):
            raise Invalid(f"{where}: layer 18 needs integer refs and records")
    return layers


def first_spawn_layer(layers):
    return next((layer for layer in layers if layer["kind"] in SPAWN_LAYERS), None)


def load_server(path):
    """Item spawn lookups and custom block layer lists from trace.gdb, checked for consistency."""
    data = rows(path)
    end = data[-1]
    if end.get("event") != "end":
        raise Invalid(f"{path} is cut off: no end line")
    lookups, blocks = [], []
    for number, row in enumerate(data[:-1], 1):
        where = f"{path}:{number}"
        event = row.get("event")
        if event == "item":
            if row.get("found") not in (0, 1):
                raise Invalid(f"{where}: found must be 0 or 1")
            lookup = dict(found=row["found"], pose=pose(row.get("pose"), where),
                          layers=check_layers(row.get("layers"), where))
            # The pose must come from the first spawn layer, as the server's search does.
            if lookup["layers"] is not None:
                spawn = first_spawn_layer(lookup["layers"])
                if bool(spawn) != bool(lookup["found"]):
                    raise Invalid(f"{where}: found {lookup['found']} disagrees with the layer list")
                if spawn and tuple(spawn["bits"][:3]) != lookup["pose"][9:]:
                    raise Invalid(f"{where}: the position isn't that of the first spawn layer")
            lookups.append(lookup)
        elif event == "block":
            blocks.append(check_layers(row.get("layers"), where) or [])
        else:
            raise Invalid(f"{where}: unknown event {event!r}")
    if (end.get("items"), end.get("blocks")) != (len(lookups), len(blocks)):
        raise Invalid(f"{path}: the end line counts {end.get('items')} items and {end.get('blocks')} blocks, "
                      f"the file has {len(lookups)} and {len(blocks)}")
    if not lookups:
        raise Invalid(f"{path}: the server looked up no item spawn")
    return lookups, blocks


def load_gearbox(path):
    """Gearbox's embedded items from probe.rs."""
    data = rows(path)
    head, end = data[0], data[-1]
    if "embeddedFiles" not in head:
        raise Invalid(f"{path}: no header line")
    if end.get("done") is not True:
        raise Invalid(f"{path} is cut off: no done line")
    items = []
    for number, row in enumerate(data[1:-1], 2):
        where = f"{path}:{number}"
        if not isinstance(row.get("path"), str):
            raise Invalid(f"{where}: an item needs a path")
        if ("tag" in row) == ("tagError" in row) or ("pose" in row) == ("error" in row):
            raise Invalid(f"{where}: an item needs a tag or tagError, and a pose or error")
        item = dict(path=row["path"], tag=row.get("tag"), tagError=row.get("tagError"),
                    error=row.get("error"), pose=None)
        if "pose" in row:
            item["pose"] = pose(row["pose"], where)
        items.append(item)
    if end.get("items") != len(items):
        raise Invalid(f"{path}: the done line counts {end.get('items')} items, the file has {len(items)}")
    return head, items


def kinds(layers):
    return "none" if layers is None else "[" + ",".join(str(layer["kind"]) for layer in layers) + "]"


def name(item):
    return item["path"].replace("/", "\\").rsplit("\\", 1)[-1]


def compare(lookups, blocks, head, items):
    """Return (report lines, passed)."""
    out, problems = [], []
    found = [lookup for lookup in lookups if lookup["found"]]
    served = Counter(lookup["pose"] for lookup in found)
    layers_of = defaultdict(set)
    for lookup in found:
        layers_of[lookup["pose"]].add(kinds(lookup["layers"]))
    waypoints = [item for item in items if item["tag"]]
    readable = [item for item in items if item["pose"]]
    holders = defaultdict(list)
    for item in readable:
        holders[item["pose"]].append(item)

    out.append(f"server: {len(lookups)} item spawn lookups, {len(found)} with a spawn, "
               f"{len(served)} distinct poses, {len(blocks)} custom block layer lists")
    out.append(f"gearbox: {len(items)} embedded items, {len(waypoints)} waypoints, "
               f"{len(holders)} distinct item poses, {head.get('embeddedBlocks', 0)} embedded blocks")
    read18 = Counter((layer.get("refs"), layer.get("records")) for lookup in lookups
                     for layer in lookup["layers"] or () if layer["kind"] == 18)
    if read18:
        out.append("server layer 18 (references, records): " + ", ".join(
            f"{refs}/{records} x{n}" for (refs, records), n in sorted(read18.items(), key=str)))
    before = Counter()
    for lookup in found:
        for layer in lookup["layers"] or ():
            if layer["kind"] in SPAWN_LAYERS:
                break
            before[layer["kind"]] += 1
    if before:
        out.append("layer kinds before the spawn layer: " + ", ".join(f"{k} x{n}" for k, n in sorted(before.items())))

    for item in items:
        if item["tagError"]:
            problems.append(f"UNREADABLE TYPE {item['path']}: {item['tagError']}")
        elif item["error"] and item["tag"]:
            problems.append(f"UNREADABLE {item['tag']} {item['path']}: {item['error']}")
    unread = [item for item in items if item["error"] and not item["tag"] and not item["tagError"]]
    if unread:
        out.append(f"{len(unread)} non-waypoint items have no readable pose, so a server pose can't be "
                   f"matched with them: " + "; ".join(f"{name(i)}: {i['error']}" for i in unread[:5]))

    out.append("waypoint poses:")
    for item in waypoints:
        if not item["pose"]:
            continue
        p = item["pose"]
        if p in served:
            shared = f", shared with {len(holders[p]) - 1} other items" if len(holders[p]) > 1 else ""
            out.append(f"  covered {item['tag']} {name(item)}: pose returned by {served[p]} lookups{shared}, layers "
                       + " or ".join(sorted(layers_of[p])))
        elif p == IDENTITY:
            out.append(f"  not compared {item['tag']} {name(item)}: identity, which Gearbox also gives for an item "
                       "without a spawn. The server's lookups without a spawn give no pose to match")
        else:
            problems.append(f"MISSING {item['tag']} {item['path']}: the server returned no spawn " + " ".join(p))

    waypoint_poses = {item["pose"] for item in waypoints if item["pose"]}
    for p, n in served.items():
        if p in waypoint_poses:
            continue
        if p in holders:
            out.append(f"  server pose of a non-waypoint item: {', '.join(sorted(name(i) for i in holders[p]))} "
                       f"({n} lookups)")
        else:
            problems.append(f"EXTRA server spawn, {n} lookups, layers {' or '.join(sorted(layers_of[p]))}, "
                            "that no Gearbox item has: " + " ".join(p))
    for p, held in holders.items():
        if len(held) > 1 and p in served:
            out.append(f"  shared: {len(held)} Gearbox items have the pose matched by {served[p]} lookups, so "
                       "the lookups can't be told apart: " + ", ".join(sorted(name(i) for i in held)))

    if blocks:
        out.append(f"NOT COMPARED: {len(blocks)} custom block spawn layer lists. Gearbox's block spawns aren't read here")
    out.extend(problems)
    distinct = {item["pose"] for item in waypoints if item["pose"]}
    out.append(f"{len(distinct & served.keys())} of {len(distinct)} distinct Gearbox waypoint poses looked up "
               f"by the server, {len(problems)} problems")
    return out, not problems


def main(server_path, gearbox_path):
    lookups, blocks = load_server(server_path)
    head, items = load_gearbox(gearbox_path)
    lines, passed = compare(lookups, blocks, head, items)
    print("\n".join(lines))
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (OSError, TypeError, Invalid) as error:
        print(f"cannot compare: {error}", file=sys.stderr)
        sys.exit(2)
