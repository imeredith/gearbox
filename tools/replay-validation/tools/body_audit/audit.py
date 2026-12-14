"""Offline, single-recording body audit for local Gearbox and a pinned Linux server."""
import argparse
import hashlib
import json
import os
import fcntl
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time

from tmtasengine.pr_summary import compare, COUNTS
from tmtasengine.reference import _parse, sha256

HERE = Path(__file__).resolve().parent
SERVER = "3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def eligible(reference, candidate, adapter_hash):
    # Reuse the strict log join. Both sides are the same run, so no fix
    # or regression can be inferred from this audit.
    rows = compare(reference, candidate, candidate)
    require(all(r.get("simSha256") == adapter_hash for r in candidate), "adapter hash")
    hashes = {r["replayId"]: r["replaySha256"] for r in reference}
    runs = {}
    for row in rows:
        server = row["server"]
        if "error" not in server:
            require(server["serverSha256"] == SERVER, "reference server hash")
        if row["candidateVerdict"] != "exact" or row["reason"] != "Already exact":
            continue
        end = row["candidate"].get("endMs")
        require(server["mapUid"] and server["timeMs"] > 0 and type(end) is int
                and end >= 30 and end % 10 == 0, "invalid map or finish window")
        runs[row["id"]] = dict(row, sha=hashes[row["id"]])
    return runs


def capture(root, replay, row, server, packs, probe):
    target = root / "UserData/Replays/run" / replay.name
    target.parent.mkdir(parents=True)
    shutil.copyfile(replay, target)
    require(sha256(target) == row["sha"], "recording hash")
    shutil.copy(server, root / "TrackmaniaServer")
    require(sha256(root / "TrackmaniaServer") == SERVER, "server hash")
    (root / "Packs").symlink_to(server.parent / "Packs")
    timeout = 120 + row["server"]["timeMs"] / 1000 * 3
    settings = dict(cwd=root, check=True, stdout=subprocess.PIPE, timeout=timeout,
                    env=dict(os.environ, DEBUGINFOD_URLS="", TMPDIR=str(root)))
    with (root / "probe.bin").open("wb") as stream:
        result = subprocess.run(["nice", probe, packs, target], stderr=stream, **settings)
    require(json.loads(result.stdout) == row["candidate"], "instrumented result differs")
    result = subprocess.run(["nice", "gdb", "-nx", "-batch", "-x", HERE / "server.gdb",
                             "--args", "./TrackmaniaServer", "/validatepath=run/"],
                            stderr=subprocess.STDOUT, **settings)
    blocks = re.findall(rb"^\[\r?\n.*?^\]\r?$", result.stdout, re.M | re.S)
    require(len(blocks) == 1, "missing or ambiguous server JSON")
    actual = _parse(blocks[0], target.name)
    ref = row["server"]
    require(actual["valid"] and actual["raw"]["MapUid"] == ref["mapUid"]
            and actual["raw"]["DeclaredResult"]["Time"] == ref["declaredMs"]
            and all(actual[k] == ref[k] for k in COUNTS), "server mismatch")
    require(sha256(target) == row["sha"], "recording changed")


TICK = 10_000_000
SIZE = 88


def frames(path, probe):
    with path.open("rb") as stream:
        while header := stream.read(12):
            t, n = struct.unpack("<qI", header)
            require(n <= 10000, "body count")
            data = stream.read(n * SIZE)
            require(len(data) == n * SIZE, "short frame")
            slot = struct.unpack("<i", stream.read(4))[0] if probe else None
            yield t, data, slot


def ticks(records, stats):
    # Prelude includes world setup then repeated clamped 10 ms countdown.
    # Substeps can revisit the same timestamp within a physics tick.
    group = []
    key = None
    for frame in records:
        t = frame[0]
        if key is None and t != 2 * TICK:
            stats["prelude"] += 1
            continue
        if group and t // TICK != key:
            yield key, group
            group = []
        key = t // TICK
        require(len(group) < 10000, "unbounded tick")
        group.append(frame)
    require(group, "no 20 ms anchor")
    yield key, group


def difference(t, index, left, right):
    offset = next(i for i, (a, b) in enumerate(zip(left, right)) if a != b)
    word = offset // 4 * 4
    return dict(ns=t, occurrence=index, body=offset // SIZE, word=word % SIZE // 4,
                server=left[word:word+4].hex(), gearbox=right[word:word+4].hex())


def compare_states(root, end_ms, respawns):
    stats = [dict(prelude=0, tail=0) for _ in range(2)]
    streams = [ticks(frames(root / name, i), stats[i])
               for i, name in enumerate(("server.bin", "probe.bin"))]
    current = [next(s) for s in streams]
    hashes = [hashlib.sha256(), hashlib.sha256()]
    car_hashes = [hashlib.sha256(), hashlib.sha256()]
    result = dict(server=stats[0], gearbox=stats[1], matched=0, carMatched=0, timing=0, extraServer=0,
                  layout=0, different=0, carDifferent=0, respawns=respawns, noCarNs=[])
    for key in range(2, end_ms // 10):
        groups = []
        for i, item in enumerate(current):
            group = []
            if item and item[0] == key:
                group = item[1]
                current[i] = next(streams[i], None)
            groups.append(group)
        times = [[t for t, _, _ in group] for group in groups]
        # tick.rs::dyna_step may reuse a vehicle sample at "now".
        # The server still calls the world update after that vehicle step.
        if times == [[key*TICK, key*TICK], [key*TICK]]:
            result["extraServer"] += 1
        elif not times[0] or times[0] != times[1]:
            result["timing"] += 1
            result.setdefault("firstTiming", dict(tick=key, times=times))
            continue
        for j, ((t, a, _), (_, b, slot)) in enumerate(zip(*groups)):
            absent = respawns and slot == -1
            if len(a) != len(b) or not (absent or 0 <= slot < len(b) // SIZE):
                result["layout"] += 1
                result.setdefault("firstLayout", [t, len(a)//SIZE, len(b)//SIZE, slot])
                continue
            result["matched"] += 1
            if absent:
                gaps = result["noCarNs"]
                if not gaps or t > gaps[-1][1] + TICK:
                    gaps.append([t, t])
                gaps[-1][1] = t
            else:
                result["carMatched"] += 1
            car = slice(slot * SIZE, (slot + 1) * SIZE)
            for i, data in enumerate((a, b)):
                hashes[i].update(struct.pack("<qI", t, len(data)//SIZE) + data)
                if not absent:
                    car_hashes[i].update(struct.pack("<qI", t, slot) + data[car])
            if a != b:
                result["different"] += 1
                if "first" not in result:
                    result["first"] = difference(t, j, a, b)
                if not absent and a[car] != b[car]:
                    result["carDifferent"] += 1
                    if "firstCar" not in result:
                        result["firstCar"] = difference(t, j, a[car], b[car]) | {"body": slot}
    for i, item in enumerate(current):
        while item:
            key, group = item
            if key < end_ms // 10:
                result["timing"] += 1
                result.setdefault("firstUnexpected", key)
            else:
                stats[i]["tail"] += len(group)
            item = next(streams[i], None)
        stats[i].update(bodySha256=hashes[i].hexdigest(), carSha256=car_hashes[i].hexdigest())
    result["coverage"] = ("unmatched" if result["timing"] or result["layout"]
                          or not result["carMatched"] else "matched")
    result["fullCoverage"] = (result["coverage"] == "matched" and
                              not result["extraServer"] and not result["noCarNs"])
    result["phase"] = "respawn" if respawns else "continuous"
    return result


def audit(row, args, output, provenance):
    rid = row["id"]
    replay = args.replays / f"{rid}.Replay.Gbx"
    require(sha256(replay) == row["sha"], f"{rid} recording hash")
    path = output / f"{rid}.json"
    identity = dict(id=rid, map=row["map"], replaySha256=row["sha"], **provenance)
    if path.exists():
        saved = json.loads(path.read_text())
        require(all(saved[k] == v for k, v in identity.items()), f"{rid} stale checkpoint")
        require(saved["complete"] is True, "incomplete checkpoint")
        report(saved, "resumed")
        return
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=args.build) as tmp:
        root = Path(tmp)
        capture(root, replay, row, args.server, args.packs, args.build / "sim")
        d = row["candidate"]
        states = compare_states(root, d["endMs"], d["respawns"])
        sizes = sum(f.stat().st_size for f in root.glob("*.bin"))
        data = dict(**identity, **states, complete=True, timeMs=d["timeMs"], endMs=d["endMs"],
                    checkpoints=d["checkpoints"], mapUid=d["mapUid"], traceBytes=sizes,
                    seconds=round(time.monotonic()-start, 3))
        checkpoint = root / "done.json"
        checkpoint.write_text(json.dumps(data, sort_keys=True) + "\n")
        checkpoint.replace(path)
        report(data, "captured")


def report(data, action):
    print(data["id"], action, data["phase"],
          "full" if data["fullCoverage"] else "incomplete",
          "aligned", data["matched"], "different", data["different"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("replays", "server", "packs", "adapter", "reference", "candidate", "build"):
        parser.add_argument("--" + name, type=Path, required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true")
    selection.add_argument("--ids", type=int, nargs="+")
    args = parser.parse_args()
    args.server = args.server.resolve()
    args.packs = args.packs.resolve()
    args.build = args.build.resolve()
    require(sha256(args.server) == SERVER, "server hash")
    probe_hash = sha256(args.build / "sim")
    require(probe_hash == (args.build / "probe.sha256").read_text().strip(), "probe hash")
    adapter_hash = sha256(args.adapter)
    reference = args.reference.read_bytes()
    candidate = args.candidate.read_bytes()
    runs = eligible(list(map(json.loads, reference.splitlines())),
                    list(map(json.loads, candidate.splitlines())), adapter_hash)
    ids = sorted(runs) if args.all else args.ids
    require(ids and set(ids) <= runs.keys(), "empty selection or ineligible ID")
    print(len(runs), "eligible,", len(ids), "selected")
    # Changing either pack installation invalidates the local checkpoint set.
    packs = [(str(p), p.stat().st_size, p.stat().st_mtime_ns)
             for folder in (args.packs, args.server.parent / "Packs")
             for p in sorted(folder.rglob("*")) if p.is_file()]
    provenance = dict(packMetadataSha256=hashlib.sha256(json.dumps(packs).encode()).hexdigest(),
                      serverSha256=SERVER, simSha256=adapter_hash,
                      referenceSha256=hashlib.sha256(reference).hexdigest(),
                      candidateSha256=hashlib.sha256(candidate).hexdigest(),
                      commit=(args.build / "commit").read_text().strip(),
                      probeSha256=probe_hash,
                      auditSha256=sha256(Path(__file__)), gdbSha256=sha256(HERE/"server.gdb"))
    output = args.build / "body-audit" / hashlib.sha256(json.dumps(provenance).encode()).hexdigest()[:16]
    output.mkdir(parents=True, exist_ok=True)
    print(output, flush=True)
    with (args.build / "body-audit/lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for rid in ids:
            audit(runs[rid], args, output, provenance)


if __name__ == "__main__":
    main()
