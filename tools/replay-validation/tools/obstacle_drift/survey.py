"""Find server-valid originals whose car moves differently in two Gearbox builds."""
import argparse
import collections
import fcntl
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import struct
import subprocess
import tempfile

from tmtasengine.benchmark import verdict
from tmtasengine.reference import sha256
from tools.body_audit.audit import SERVER, SIZE, frames, require, ticks

SIDES = ("before", "after")


def eligible(rows):
    """Keep recordings the pinned server accepted at their saved time on the listed map."""
    found = {}
    for row in rows:
        server = row["server"]
        if (server.get("status") == "valid" and server["serverSha256"] == SERVER
                and server["mapUid"] == row["mapUid"]
                and server["timeMs"] == server["declaredMs"] == row["declaredMs"]):
            require(row["replayId"] not in found, f"replay {row['replayId']} is repeated")
            found[row["replayId"]] = row
    return found


def run(probe, packs, replay, row, trace=None):
    """Return the probe's JSON, or an error. With a trace path it drives the recording."""
    env = {k: v for k, v in os.environ.items() if k != "BODIES"}
    if trace is None:
        env["BODIES"] = "1"
    with trace.open("w+b") if trace else tempfile.TemporaryFile() as stream:
        try:
            result = subprocess.run(["nice", probe, packs, replay], stdout=subprocess.PIPE,
                                    stderr=stream, env=env, timeout=300)
        except subprocess.TimeoutExpired:
            return dict(error="timed out")
        if result.returncode:
            # A failed drive leaves its message after the binary frames.
            stream.seek(max(0, stream.seek(0, 2) - 500))
            text = stream.read().rpartition(b"Error: ")[2].decode(errors="replace").strip()
            return dict(error=f"exit {result.returncode}: {text}")
    data = json.loads(result.stdout)
    if data["mapUid"] != row["mapUid"] or data["declaredMs"] != row["declaredMs"]:
        return dict(error="another map or saved time")
    return data


def changed_bodies(before, after):
    """List the slots whose initial model, state or motion differs, including added slots."""
    shared = min(len(before), len(after))
    return ([i for i in range(shared) if before[i] != after[i]]
            + list(range(shared, max(len(before), len(after)))))


def compare(before, after, end_ms):
    """Compare two traces tick by tick, from 20 ms to the last tick before the finish.

    The first sample of a tick precedes its substeps. Those always pair, so a
    different substep count can't shift the comparison.
    """
    result = dict(ticks=0, carTicks=0, carDifferentTicks=0, otherDifferentTicks=0,
                  unpairedTicks=0, substepTicks=0, layoutTicks=0,
                  maxMeters=0.0, maxMetersPerSecond=0.0, first=None, last=None, spansMs=[])
    streams = [ticks(frames(path, True), dict(prelude=0)) for path in (before, after)]
    current = [next(s) for s in streams]
    for key in range(2, end_ms // 10):
        groups = []
        for i, item in enumerate(current):
            if item and item[0] == key:
                groups.append(item[1])
                current[i] = next(streams[i], None)
        if len(groups) != 2:
            result["unpairedTicks"] += 1
            continue
        result["ticks"] += 1
        calls = list(zip(*groups))
        if [c[0] for c in groups[0]] != [c[0] for c in groups[1]]:
            result["substepTicks"] += 1
            calls = calls[:1]
        for i, ((t, a, slot), (_, b, other)) in enumerate(calls):
            same_layout = len(a) == len(b) and slot == other
            if i == 0:
                result["layoutTicks"] += not same_layout
            if slot < 0 or other < 0:  # no car, or more than one
                if i == 0 and same_layout:
                    result["otherDifferentTicks"] += a != b
                continue
            p, q = slot * SIZE, other * SIZE
            x, y = a[p:p + SIZE], b[q:q + SIZE]
            if x != y and not result["first"]:
                word = next(w for w in range(0, SIZE, 4) if x[w:w+4] != y[w:w+4])
                result["first"] = dict(ms=t / 1e6, word=word // 4,
                                       before=x[word:word+4].hex(), after=y[word:word+4].hex())
            if i:
                continue
            result["carTicks"] += 1
            if same_layout:
                result["otherDifferentTicks"] += a[:p] + a[p + SIZE:] != b[:q] + b[q + SIZE:]
            if x == y:
                continue
            result["carDifferentTicks"] += 1
            u, v = struct.unpack("<22f", x), struct.unpack("<22f", y)
            meters, speed = math.dist(u[9:12], v[9:12]), math.dist(u[16:19], v[16:19])
            result["maxMeters"] = max(result["maxMeters"], meters)
            result["maxMetersPerSecond"] = max(result["maxMetersPerSecond"], speed)
            result["last"] = dict(ms=key * 10, meters=meters, metersPerSecond=speed)
            spans = result["spansMs"]
            if spans and spans[-1][1] == key * 10 - 10:
                spans[-1][1] = key * 10
            else:
                spans.append([key * 10, key * 10])
    return result


def survey(row, args, probes, hashes):
    rid = row["replayId"]
    replay = args.replays / f"{rid}.Replay.Gbx"
    require(sha256(replay) == row["replaySha256"], f"{rid} recording hash")
    out = dict(id=rid, map=row["mapId"], replaySha256=row["replaySha256"], probes=hashes)
    initial = [run(p, args.packs, replay, row) for p in probes]
    errors = {side: data["error"] for side, data in zip(SIDES, initial) if "error" in data}
    if errors:
        return out | dict(result="error", errors=errors)
    out.update(obstacles=collections.Counter(initial[0]["obstacles"]),
               bodies=[len(data["bodies"]) for data in initial],
               changedBodies=changed_bodies(*(data["bodies"] for data in initial)))
    if not (out["changedBodies"] or args.ids):
        return out | dict(result="same_bodies")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        traces = [Path(tmp) / side for side in SIDES]
        runs = [run(p, args.packs, replay, row, t) for p, t in zip(probes, traces)]
        errors = {side: data["error"] for side, data in zip(SIDES, runs) if "error" in data}
        if errors:
            return out | dict(result="error", errors=errors)
        digests = [sha256(t) for t in traces]
        out.update(server=row["server"], runs=dict(zip(SIDES, runs)),
                   verdicts={s: verdict(row | dict(gearbox=d)) for s, d in zip(SIDES, runs)},
                   traceSha256=dict(zip(SIDES, digests)))
        if digests[0] == digests[1]:
            return out | dict(result="same_motion")
        motion = compare(*traces, min(d["endMs"] for d in runs))
    return out | dict(result="car_differs" if motion["first"] else "other_differs", motion=motion)


def report(row):
    motion = row.get("motion")
    print(row["id"], row["map"], row["result"], *(row.get("verdicts") or {}).values(),
          *([motion["carDifferentTicks"], "of", motion["carTicks"], "car ticks, first",
             motion["first"]] if motion else []), *(row.get("errors") or {}).values(), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (*SIDES, "reference", "replays", "packs", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--ids", type=int, nargs="+",
                        help="survey only these, and trace them even if no body differs")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args(argv)
    args.output = args.output.resolve()
    probes = [(getattr(args, side) / "sim").resolve() for side in SIDES]
    hashes = {side: sha256(probe) for side, probe in zip(SIDES, probes)}
    for side in SIDES:
        require(hashes[side] == (getattr(args, side) / "probe.sha256").read_text().strip(),
                f"{side} probe hash")
    require(args.packs.is_dir(), "missing packs")
    require(args.output.suffix == ".jsonl" and args.output != args.reference.resolve(),
            "choose a separate .jsonl output")
    rows = eligible(map(json.loads, args.reference.read_text().splitlines()))
    ids = list(dict.fromkeys(args.ids or sorted(rows)))
    require(ids and rows.keys() >= set(ids), "empty selection or ineligible ID")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("a+") as log:
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        log.seek(0)
        done = {row["id"]: row for row in map(json.loads, log)}
        for rid, row in done.items():
            require(row["probes"] == hashes and rid in rows
                    and row["replaySha256"] == rows[rid]["replaySha256"]
                    and not (args.ids and rid in ids and row["result"] == "same_bodies"),
                    f"{rid} was saved by a different survey, choose a new output")
        with ThreadPoolExecutor(args.jobs) as pool:
            jobs = [pool.submit(survey, rows[rid], args, probes, hashes)
                    for rid in ids if rid not in done]
            try:
                for job in as_completed(jobs):
                    row = job.result()
                    print(json.dumps(row), file=log, flush=True)
                    done[row["id"]] = row
                    if row["result"] != "same_bodies":
                        report(row)
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise
    require(all(sha256(p) == hashes[s] for s, p in zip(SIDES, probes)), "probe changed")
    print(dict(collections.Counter(done[rid]["result"] for rid in ids)))


if __name__ == "__main__":
    main()
