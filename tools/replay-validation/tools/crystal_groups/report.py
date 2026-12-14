#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare how Gearbox and the server resolve modifier references to crystal groups.

Usage: report.py scan.jsonl > report.json

The server gives a group without its "in use" flag the index -1 when it merges a
layer, and a modifier that selects -1 takes every face merged so far.
"""
import json
import sys
from collections import Counter
from pathlib import Path

NONE = 0xFFFFFFFF
KINDS = {1: "smooth", 2: "translate", 3: "rotate", 4: "scale", 5: "mirror", 8: "subdivide", 9: "chaos", 12: "deform"}
NESTED = {2, 3, 4, 12}  # Gearbox also takes the faces of child groups for these


def ancestors(groups, group, server):
    """The group and its parents. The server cuts the chain at an unused parent."""
    for _ in range(len(groups) + 1):
        if server and not groups[group][1]:
            return  # its faces have no group, so no group selects them
        yield group
        group = groups[group][2]
        if group == NONE or group >= len(groups):
            return


def select(layers, refs, server, nested=True):
    """Faces taken by every reference, as a count per (layer, group), and the references to unused groups."""
    taken, unused = Counter(), 0
    for group_id, layer_id in refs:
        found = next(((i, layer["groupIds"].index(group_id)) for i, layer in enumerate(layers)
                      if layer["id"] == layer_id and group_id in layer["groupIds"]), None)
        if found is None:
            continue
        index, group = found
        if group >= len(layers[index]["groups"]):
            continue
        every = not layers[index]["groups"][group][1]
        unused += every
        for i, layer in enumerate(layers):
            if i != index and not (server and every):
                continue
            for g, faces in enumerate(layer["now"]):
                if not faces:
                    continue
                chain = ancestors(layer["groups"], g, server) if nested or server else [g]
                if (server and every) or (i == index and group in chain):
                    taken[i, g] += faces
    return taken, unused


def changes(crystal):
    """Both selections for every enabled modifier. `approximate` marks states this can't follow exactly."""
    built = [e for e in crystal.get("build", []) if e["event"] != "deform"]
    tiles, position = {}, -1
    for e in crystal.get("build", []):
        if e["event"] == "deform":
            tiles.setdefault(position, []).append(e)
        else:
            position += 1
    meshes = {"collision": [], "trigger": []}
    approximate = False
    for i, e in enumerate(crystal.get("layers", [])):
        if e["event"] == "voxels":
            approximate = True
        elif e["event"] == "geometry" and e["enabled"]:
            mesh = "trigger" if e["kind"] == 14 else "collision" if e["collidable"] else None
            if mesh:
                meshes[mesh].append({"id": e["id"], "groupIds": e["groupIds"], "groups": e["groups"], "now": e["faces"]})
        elif e["event"] == "modifier" and e["enabled"]:
            for mesh, layers in meshes.items():
                state = built[i][mesh] if i < len(built) else None
                for layer, now in zip(layers, state or []):
                    layer["now"] = now
                refs = [tuple(r) for r in e["refs"]]
                ours, _ = select(layers, refs, False, e["kind"] in NESTED)
                theirs, unused = select(layers, refs, True)
                deform = next((d for d in tiles.get(i, []) if d["faces"] == sum(ours.values())), None)
                copies = max(1, deform["repeats"]) if deform else None
                yield {
                    "layer": i, "kind": KINDS[e["kind"]], "mesh": mesh, "refs": len(refs), "unusedRefs": unused,
                    "oursFaces": sum(ours.values()), "serverFaces": sum(theirs.values()),
                    "effect": ("same" if ours == theirs else "repeats" if set(ours) == set(theirs) else "other faces"),
                    "copies": copies, "approximate": approximate or state is None,
                    "mergedFaces": sum(sum(layer["now"]) for layer in layers),
                }
            # Gearbox's later states lack the server's extra faces.
            approximate |= e["kind"] in (1, 5, 8)


def main():
    items, files, errors = {}, [], Counter()
    total = Counter()
    for line in open(sys.argv[1]):
        row = json.loads(line)
        if "item" in row:
            items[row["item"]] = row
        elif "error" in row:
            errors[row["error"][:90]] += 1
        else:
            files.append(row)
    affected, rows, largest = {}, [], []
    for key, item in items.items():
        for crystal in item["crystals"]:
            total["crystals"] += 1
            for name in ("readError", "parseError", "buildError"):
                if name in crystal:
                    total[name] += 1
            total["modified"] += crystal.get("modified", False)
            total["with unused groups"] += crystal.get("unused", False)
            geometry = [e for e in crystal.get("layers", []) if e["event"] == "geometry"]
            orphans = sum(f for e in geometry for g, f in zip(e["groups"], e["faces"]) if not g[1])
            severed = any(g[1] and g[2] < len(e["groups"]) and not e["groups"][g[2]][1] for e in geometry for g in e["groups"])
            total["with faces in unused groups"] += orphans > 0
            total["with a used child of an unused parent"] += severed
            found = []
            for change in changes(crystal):
                if change["kind"] == "deform" and change["copies"]:
                    largest.append((change["oursFaces"] * change["copies"], change["serverFaces"] * change["copies"],
                                    change["copies"], item["path"], key, change["mesh"]))
                if change["effect"] != "same":
                    found.append(change)
            if found:
                affected[key] = True
                rows.append({"item": key, "path": item["path"], "start": crystal["start"], "orphanFaces": orphans,
                             "severedParent": severed, "buildError": crystal.get("buildError"), "changes": found})
    uses = {key: [] for key in affected}
    for f in files:
        for key, _, placed in f["items"]:
            if key in uses:
                uses[key].append([Path(f["file"]).name, f["uid"], placed])
    for row in rows:
        row["uses"] = uses[row["item"]]
    largest.sort(reverse=True)
    json.dump({"files": len(files), "unreadable": errors, "items": len(items), "totals": total,
               "affected": rows, "largestDeformations": largest[:40],
               "largestOnServer": sorted(largest, key=lambda r: -r[1])[:40]}, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
