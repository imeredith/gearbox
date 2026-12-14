"""Classify body-count gaps in one replay without changing the strict audit."""
import argparse
import json
from pathlib import Path
import tempfile

from tmtasengine.reference import sha256
from tools.body_audit import audit

SIZE, TICK = audit.SIZE, audit.TICK


def windows(root, end_ms):
    """Yield (tick, previous, current, next), each a (server, gearbox) pair of call lists."""
    streams = [audit.ticks(audit.frames(root / name, i), dict(prelude=0))
               for i, name in enumerate(("server.bin", "probe.bin"))]
    items = [next(s) for s in streams]
    previous, current = ([], []), None
    for key in range(2, end_ms // 10):
        pair = [], []
        for i, item in enumerate(items):
            if item and item[0] == key:
                pair[i].extend(item[1])
                items[i] = next(streams[i], None)
        if current:
            yield key - 1, previous, current, pair
            previous = current
        current = pair
    if current:
        yield end_ms // 10 - 1, previous, current, ([], [])


def paired(key, server, gearbox):
    """The call pairing used by compare_states."""
    a, b = [c[0] for c in server], [c[0] for c in gearbox]
    return bool(a) and (a == b or (a == [key * TICK] * 2 and b == [key * TICK]))


def mismatched(a, b, respawns):
    return len(a[1]) != len(b[1]) or not (
        respawns and b[2] == -1 or 0 <= b[2] < len(b[1]) // SIZE)


def strict(key, tick, count, slot):
    """Every paired call is bitwise equal with the car in the expected slot."""
    server, gearbox = tick
    return (paired(key, *tick) and all(len(a[1]) == count * SIZE for a in server)
            and all(a[1] == b[1] and b[2] == slot for a, b in zip(server, gearbox)))


def explain(key, previous, current, following):
    """Return failed checks. An empty list is one retained outgoing car for one tick."""
    server, gearbox = current
    count, slot = len(gearbox[0][1]) // SIZE, gearbox[0][2]
    # Both observed switches append the incoming car after the outgoing one.
    # Other layouts need their own evidence before they can be explained.
    if (count < 1 or slot != count - 1
            or any(len(b[1]) != count * SIZE or b[2] != slot for b in gearbox)
            or any(len(a[1]) != (count + 1) * SIZE for a in server)):
        return ["layout"]
    failed = []
    shared, old, new = slice(0, slot * SIZE), slice(slot * SIZE, count * SIZE), slice(-SIZE, None)
    if any(a[1][shared] != b[1][shared] for a, b in zip(server, gearbox)):
        failed.append("shared")
    if any(a[1][new] != b[1][old] for a, b in zip(server, gearbox)):
        failed.append("activeCar")
    if any(a[1][old] == a[1][new] for a in server):
        failed.append("ambiguousCar")
    if not strict(key - 1, previous, count, slot):
        failed.append("previousTick")
    elif any(a[1][old] != previous[0][-1][1][old] for a in server):
        failed.append("outgoingCar")
    if not strict(key + 1, following, count, slot):
        failed.append("nextTick")
    elif server[-1][1][new] != following[0][0][1][old]:
        failed.append("incomingCar")
    return failed


def classify(root, end_ms, respawns):
    """Return the untouched strict result beside an explanation of every layout gap."""
    result = audit.compare_states(root, end_ms, respawns)
    gaps = []
    for key, previous, current, following in windows(root, end_ms):
        if not paired(key, *current):
            continue
        calls = sum(mismatched(a, b, respawns) for a, b in zip(*current))
        if not calls:
            continue
        failed = explain(key, previous, current, following)
        gaps.append(dict(ms=key * TICK // 1_000_000, calls=calls,
                         extraServer=len(current[0]) - len(current[1]),
                         bodies=[len(side[0][1]) // SIZE for side in current],
                         slot=current[1][0][2], failed=failed,
                         kind="unexplained" if failed else "retainedOutgoingCar"))
    audit.require(sum(g["calls"] for g in gaps) == result["layout"], "gap accounting")
    return dict(strict=result, gaps=gaps,
                explainedCalls=sum(g["calls"] for g in gaps if not g["failed"]),
                unexplainedCalls=sum(g["calls"] for g in gaps if g["failed"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("replays", "server", "packs", "adapter", "reference", "candidate", "build"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--id", type=int, required=True)
    args = parser.parse_args()
    server, probe = args.server.resolve(), args.build.resolve() / "sim"
    audit.require(sha256(server) == audit.SERVER, "server hash")
    audit.require(sha256(probe) == (args.build / "probe.sha256").read_text().strip(), "probe hash")
    reference, candidate = ([json.loads(line) for line in path.read_text().splitlines()]
                            for path in (args.reference, args.candidate))
    runs = audit.eligible(reference, candidate, sha256(args.adapter))
    audit.require(args.id in runs, "ineligible ID")
    row = runs[args.id]
    replay = args.replays / f"{args.id}.Replay.Gbx"
    with tempfile.TemporaryDirectory(dir=args.build) as tmp:
        audit.capture(Path(tmp), replay, row, server, args.packs.resolve(), probe)
        run = row["candidate"]
        data = classify(Path(tmp), run["endMs"], run["respawns"])
    print(json.dumps(dict(id=args.id, map=row["map"], replaySha256=row["sha"],
                          commit=(args.build / "commit").read_text().strip(), **data), indent=2))


if __name__ == "__main__":
    main()
