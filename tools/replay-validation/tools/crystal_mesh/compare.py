"""Match Gearbox's crystal collision meshes with the server's, in vertex bits and triangle order."""
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path


def load(folder):
    """Read INDEX-VERTICES-TRIANGLES files: f32 positions, then u32 corners."""
    meshes = []
    for path in sorted(Path(folder).iterdir(), key=lambda p: int(p.name.split("-")[0])):
        _, vertices, triangles = map(int, path.name.split("-"))
        data = path.read_bytes()
        if len(data) != 12 * (vertices + triangles):
            raise ValueError(f"{path} is incomplete")
        points = [data[i:i + 12] for i in range(0, 12 * vertices, 12)]
        corners = struct.unpack(f"<{3 * triangles}I", data[12 * vertices:])
        if corners and max(corners) >= vertices:
            raise ValueError(f"{path} has a corner without a vertex")
        positions = [points[corner] for corner in corners]
        meshes.append(dict(name=path.name, vertices=vertices, data=data, corners=corners,
                           faces=tuple(zip(*[iter(positions)] * 3))))
    return meshes


def renumbered(a, b):
    """Equal triangles in order, with the same corners sharing a vertex."""
    pairs = len(set(zip(a["corners"], b["corners"])))
    return (a["faces"] == b["faces"] and a["vertices"] == b["vertices"]
            and pairs == len(set(a["corners"])) == len(set(b["corners"])))


def compare(server, gearbox):
    """Return (mesh, verdict, nearest server mesh, shared triangles) for each Gearbox mesh."""
    by_data = {mesh["data"]: mesh for mesh in reversed(server) if mesh["faces"]}
    by_faces, holders = defaultdict(list), defaultdict(dict)
    for i, mesh in enumerate(by_data.values()):
        by_faces[mesh["faces"]].append(mesh)
        for face, count in Counter(mesh["faces"]).items():
            holders[face][i] = count
    distinct = list(by_data.values())
    results = []
    for mesh in gearbox:
        faces = mesh["faces"]
        same = by_faces[faces] if faces else []
        if not faces:
            result = "empty", None, 0
        elif mesh["data"] in by_data:
            result = "exact", by_data[mesh["data"]], len(faces)
        elif other := next((other for other in same if renumbered(mesh, other)), None):
            result = "renumbered", other, len(faces)
        elif same:
            result = "vertex sharing differs", same[0], len(faces)
        else:
            shared = Counter()
            for face, count in Counter(faces).items():
                for i, other in holders[face].items():
                    shared[i] += min(count, other)
            i = max(range(len(distinct)), key=lambda i: (
                shared[i], -abs(len(distinct[i]["faces"]) - len(faces)),
                -abs(distinct[i]["vertices"] - mesh["vertices"])))
            reordered = shared[i] == len(faces) == len(distinct[i]["faces"])
            result = "order differs" if reordered else "differs", distinct[i], shared[i]
        results.append((mesh, *result))
    return results


def main(server_path, gearbox_path):
    server, gearbox = load(server_path), load(gearbox_path)
    if not any(mesh["faces"] for mesh in server):
        raise ValueError("no server mesh")
    if not any(mesh["faces"] for mesh in gearbox):
        raise ValueError("Gearbox built no crystal mesh")
    results = compare(server, gearbox)
    for mesh, verdict, other, shared in results:
        if verdict not in ("exact", "empty"):
            print(f"  {mesh['name']} {verdict}, server {other['name']} shares {shared} triangles")
    counts = Counter(verdict for _, verdict, _, _ in results)
    print(f"{len(gearbox)} Gearbox meshes: {', '.join(f'{n} {verdict}' for verdict, n in counts.items())}")
    matched = {other["data"] for _, verdict, other, _ in results if verdict in ("exact", "renumbered")}
    distinct = {mesh["data"] for mesh in server}
    print(f"{len(server)} server meshes: {len(distinct)} distinct, {len(matched)} of them matched")
    return int(bool(counts.keys() - {"exact", "renumbered", "empty"}))


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (OSError, TypeError, ValueError, struct.error) as error:
        print(f"cannot compare: {error}", file=sys.stderr)
        sys.exit(2)
