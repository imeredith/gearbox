"""Check downloaded replays offline with two Gearbox builds and the dedicated server."""

import argparse
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import time
from collections import deque
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from . import batch, benchmark, reference

UID = re.compile(r"[A-Za-z0-9_-]{1,64}")
FIELDS = ("mapUid", "declaredMs", "timeMs", "checkpoints", "respawns")
TOOLS = ("baseline", "candidate", "server")
SHA256 = re.compile(r"[0-9a-f]{64}")


def read_time(files, mid, rid, uid):
    seen = set()
    cursor = ""
    found = set()
    while True:
        suffix = f"&after={cursor}" if cursor else ""
        path = files / f"records-{mid}{suffix}.json"
        page = json.loads(path.read_bytes())
        rows = page["Results"]
        if type(page["More"]) is not bool or not isinstance(rows, list):
            raise ValueError("Invalid replay listing")
        for record in rows:
            if type(record["ReplayId"]) is not int or record["ReplayId"] != rid:
                continue
            ms = record["ReplayTime"]
            track = record.get("Map", {})
            if (
                record["HasFile"] is not True or type(ms) is not int or ms <= 0
                or track.get("MapId", mid) != mid or track.get("MapUid", uid) != uid
            ):
                raise ValueError("Invalid replay metadata")
            found.add(ms)
        if not page["More"]:
            break
        cursor = rows[-1]["ReplayId"] if rows else None
        if type(cursor) is not int or cursor <= 0 or cursor in seen:
            raise ValueError("Incomplete replay listing")
        seen.add(cursor)
    if len(found) != 1:
        raise ValueError("Missing or inconsistent replay time")
    return found.pop()


def sanitized(data, server):
    result = {key: data[key] for key in FIELDS}
    if not UID.fullmatch(result["mapUid"]) or result["declaredMs"] is None:
        raise ValueError("Malformed identity")
    for key in FIELDS[1:]:
        value = result[key]
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("Malformed number")
    if server:
        if data["status"] not in ("valid", "invalid", "dnf", "unknown"):
            raise ValueError("Malformed status")
        result["status"] = data["status"]
    else:
        for key in ("splits", "declaredSplits"):
            if key in data:
                if not isinstance(data[key], list) or any(type(i) is not int for i in data[key]):
                    raise ValueError("Malformed splits")
                result[key] = data[key]
    return result


def measure(name, exe, packs, replay, digest, adapter=None):
    server = name == "server"
    simulate = adapter.simulate if adapter else benchmark.simulate
    used = {"batchSha256": adapter.digest} if adapter else {}
    try:
        if server:
            data = benchmark.run_server(exe, replay)
            if "error" in data:
                raise RuntimeError(data["error"])
            if data["serverSha256"] != digest:
                raise RuntimeError("Changed server")
        else:
            data = simulate(exe, packs, replay)
        result = {**sanitized(data, server), **used}
        if server:
            result["serverSha256"] = digest
        return result
    except batch.Difference:
        raise
    except RuntimeError as exc:
        error = benchmark.error_kind(str(exc), server=server)
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        error = "transient"
    if adapter and error == "transient":
        adapter.stop()  # As with single files, the next replay gets a new process and packs.
    return {"error": error, **used}


def classify(row):
    server = row["server"]
    errors = {row[name].get("error") for name in TOOLS}
    for name in ("baseline", "candidate"):
        row[name + "Verdict"] = benchmark.verdict({**row, "gearbox": row[name]})
    before, after = row["baselineVerdict"], row["candidateVerdict"]
    if "unsupported_vehicle" in (before, after):
        row["retry"] = False
        return "unsupported_vehicle"
    if server.get("error") == "server_error":
        row["retry"] = False
        return "server_error"
    row["retry"] = "transient" in errors
    if row["retry"]:
        return "transient"
    if "replay_error" in errors:
        return "replay_error"
    if "identity" in errors or "identity" in (before, after):
        return "identity"
    if server["status"] == "dnf":
        return "dnf"
    if server["status"] == "invalid":
        return "rejected"
    if server["status"] != "valid" or any(server[k] is None for k in FIELDS[2:]):
        return "incomplete"
    if server["timeMs"] != row["declaredMs"]:
        return "server_time_mismatch"
    row["qualifies"] = before != "exact" and after == "exact"
    if "adapter_error" in errors:
        return "adapter_error"
    return "exact" if after == "exact" else "mismatch"


def seed_identity(row):
    return tuple(row.get(k) for k in (
        "replayId", "replaySha256", "mapId", "mapSha256", "mapUid", "declaredMs"
    ))


def seed_result(row, name):
    data = row.get(name)
    if not isinstance(data, dict):
        return None
    server = name == "server"
    used = {}
    if not server and "batchSha256" in data:
        used["batchSha256"] = data["batchSha256"]
        if not isinstance(used["batchSha256"], str) or not SHA256.fullmatch(used["batchSha256"]):
            return None
    if "error" in data:
        error = data["error"]
        if error == "adapter_error" and row.get("server", {}).get("error"):
            return None  # Recheck legacy unsupported cars, as on resume.
        allowed = ("identity", "replay_error")
        if not server:
            allowed += ("unsupported_vehicle", "adapter_error")
        return {"error": error, **used} if error in allowed else None
    try:
        result = sanitized(data, server)
    except (KeyError, TypeError, ValueError):
        return None
    if any(result[k] != row[k] for k in ("mapUid", "declaredMs")):
        return None
    if server:
        if data.get("serverSha256") != row["serverSha256"]:
            return None
        result["serverSha256"] = row["serverSha256"]
    return {**result, **used}


def read_seeds(paths, hashes):
    seeds, crashes = {}, set()
    for path in paths:
        with path.open("rb") as source:
            for line in source:
                if not line.endswith(b"\n"):
                    break  # A live writer may still be appending this row.
                row = json.loads(line)
                if not isinstance(row.get("replaySha256"), str):
                    continue
                # Crash avoidance depends only on the bytes passed to the server.
                if (
                    row.get("serverSha256") == hashes["serverSha256"]
                    and row.get("server") == {"error": "server_error"}
                ):
                    crashes.add(row["replaySha256"])
                if not all(isinstance(row.get(k), str) for k in ("mapUid", "mapSha256")):
                    continue
                if any(type(row.get(k)) is not int for k in ("mapId", "replayId", "declaredMs")):
                    continue
                for name in TOOLS:
                    key = name + "Sha256"
                    if row.get(key) == hashes[key] and (data := seed_result(row, name)):
                        seeds.setdefault(seed_identity(row), {})[name] = data
    return seeds, crashes


def check(args, hashes, mid, uid, rid, previous, seeds, crashes, adapters):
    files = args.data_dir / "files"
    replay = files / f"{rid}.Replay.Gbx"
    track = files / f"{mid}.Map.Gbx"
    row = {
        "mapId": mid, "replayId": rid, **hashes, "retry": True,
        "disposition": "metadata_error", "qualifies": False, "regression": False,
    }
    if not isinstance(uid, str) or not UID.fullmatch(uid):
        return row
    row["mapUid"] = uid
    try:
        row["replaySha256"] = reference.sha256(replay)
        row["mapSha256"] = reference.sha256(track)
        row["declaredMs"] = read_time(files, mid, rid, uid)
        with track.open("rb") as stream:
            match = re.search(rb'<ident\s+uid="([^"]+)"', stream.read(65536))
    except OSError:
        row["disposition"] = "transient"
        return row
    except (ValueError, TypeError, AttributeError, KeyError):
        return row
    if not match or match[1] != uid.encode("ascii"):
        row.update(disposition="identity", retry=False)
        return row
    seeded = seeds.get(seed_identity(row), {})
    for name in TOOLS:
        if name == "server" and row["replaySha256"] in crashes:
            row[name] = {"error": "server_error"}
            continue
        if name == "server" and all(
            row[k].get("error") == "unsupported_vehicle" for k in ("baseline", "candidate")
        ):
            row["server"] = {"status": "skipped"}
            continue
        cached = previous.get(name, {})
        # Old logs collapsed unsupported cars into adapter_error. Recheck those
        # adapters before retrying a server that may have crashed on the car.
        if cached.get("error") == "adapter_error" and previous.get("server", {}).get("error"):
            cached = {}
        if (
            previous.get("replaySha256") == row["replaySha256"]
            and cached and cached.get("error") != "transient"
        ):
            row[name] = cached
        elif name in seeded:
            row[name] = seeded[name]
        else:
            row[name] = measure(
                name, getattr(args, name), args.packs, replay, hashes[name + "Sha256"],
                adapters.get(name),
            )
    row["disposition"] = classify(row)
    if not row["retry"] and row["disposition"] != "server_error":
        row["regression"] = benchmark.regression(
            row["server"], row["baseline"], row["candidate"]
        )
    return row


def resume(log, hashes):
    done = {}
    while True:
        start = log.tell()
        line = log.readline()
        if not line:
            return done
        if not line.endswith(b"\n"):
            prefix = b'{"mapId":'
            if not (line.startswith(prefix) or prefix.startswith(line)):
                raise ValueError("Unrecognized results file")
            log.truncate(start)
            return done
        row = json.loads(line)
        if any(row.get(key) != value for key, value in hashes.items()):
            raise ValueError("Different validation executables require a new results file")
        done[row["replayId"]] = row


def completed(files, row):
    if row["retry"]:
        return False
    if row.get("disposition") not in ("server_error", "unsupported_vehicle"):
        return True
    # resume() already verified the server build. A replacement replay can succeed.
    try:
        return reference.sha256(files / f"{row['replayId']}.Replay.Gbx") == row["replaySha256"]
    except OSError:
        return False


def run(args):
    hashes = {name + "Sha256": reference.sha256(getattr(args, name)) for name in TOOLS}
    adapters = {
        name: batch.Reusable(
            getattr(args, name), hashes[name + "Sha256"], args.packs, args.batch_checks
        )
        for name in getattr(args, "batch", ())
    }
    try:
        return follow(args, hashes, adapters)
    finally:
        for adapter in adapters.values():
            adapter.stop()


def arrival_time(files, entry):
    try:
        return (files / f"{entry[2]}.Replay.Gbx").stat().st_mtime_ns
    except OSError:
        return 0  # check() records the missing input for retry.


def downloads(db):
    # Older archives only publish a map when the last replay is saved.
    # One query takes a consistent snapshot as pending rows become final.
    query = """
        SELECT map_id, uid, replay_ids FROM maps
        WHERE downloaded = 1 AND replay_count > 0
    """
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_replays'").fetchone():
        query += " UNION ALL SELECT map_id, uid, '[' || replay_id || ']' FROM pending_replays"
    return db.execute(query).fetchall()


def follow(args, hashes, adapters):
    db_path = (args.data_dir / "archive.sqlite3").resolve()
    target = args.results.resolve()
    if target.is_relative_to(db_path.parent / "files") or (
        target.parent == db_path.parent and target.name.startswith(("archive.", "next-request"))
    ):
        raise ValueError("Choose a results file separate from the archive data")
    args.results.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with (
        closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db,
        args.results.open("a+b") as log,
    ):
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sources = getattr(args, "seed_from", ())
        if any(path.samefile(args.results) for path in sources):
            raise ValueError("Seed logs must be separate from results")
        log.seek(0)
        previous = resume(log, hashes)
        seeds, crashes = read_seeds(sources, hashes)
        seen = {
            rid for rid, row in previous.items() if completed(args.data_dir / "files", row)
        }
        # Keep new arrivals ahead of the initial backlog without holding
        # a database cursor during simulation. Each ID enters one queue once.
        version = None
        backlog, arrivals = deque(), deque()
        next_scan = 0
        while args.follow_until is None or time.time() < args.follow_until:
            if version is None or (args.follow_until is not None and time.time() >= next_scan):
                current = db.execute("PRAGMA data_version").fetchone()[0]
                if version != current:
                    queue = backlog if version is None else arrivals
                    version = current
                    for mid, uid, ids in downloads(db):
                        for rid in json.loads(ids):
                            if type(rid) is not int or rid <= 0:
                                raise ValueError("Invalid archive replay ID")
                            if rid not in seen:
                                queue.append((mid, uid, rid))
                                seen.add(rid)
                    if queue is backlog and args.follow_until is not None:
                        files = args.data_dir / "files"
                        backlog = deque(sorted(backlog, key=lambda r: -arrival_time(files, r)))
                next_scan = time.time() + 30
            if arrivals or backlog:
                if args.follow_until is not None and time.time() >= args.follow_until:
                    break
                mid, uid, rid = (arrivals or backlog).popleft()
                row = check(
                    args, hashes, mid, uid, rid, previous.get(rid, {}), seeds, crashes, adapters,
                )
                log.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
                log.flush()
                os.fsync(log.fileno())
                count += 1
                if count == args.limit:
                    return count
                continue
            if args.follow_until is None:
                break
            time.sleep(max(0, min(next_scan, args.follow_until) - time.time()))
    return count


def utc_timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0):
        raise argparse.ArgumentTypeError("Use a UTC timestamp ending in Z or +00:00")
    return parsed.timestamp()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data-dir", "results", *TOOLS):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--packs", type=Path, default=Path(os.getenv("TM_PACKS", benchmark.DEFAULT_PACKS)))
    parser.add_argument("--seed-from", type=Path, action="append", default=[], metavar="JSONL",
                        help="Reuse matching measurements from a prior archive check (repeatable)")
    parser.add_argument("--batch", nargs="+", choices=TOOLS[:2], default=[], metavar="TOOL",
                        help="Keep one process for the baseline, candidate or both, using the "
                        "tmtas-batch that tmtasengine.batch built beside the given adapter")
    parser.add_argument("--batch-checks", type=int, default=5, metavar="N",
                        help="Compare the first N new runs of each batch adapter with the "
                        "single-file adapter (default: %(default)s)")
    parser.add_argument("--follow-until", type=utc_timestamp, metavar="UTC")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.batch_checks < 1:
        parser.error("--batch-checks must be positive")
    if not args.packs.is_dir() or not (args.server.resolve().parent / "Packs").is_dir():
        parser.error("Missing Gearbox or dedicated server packs")
    executables = [getattr(args, name) for name in TOOLS]
    if any(not exe.is_file() or not os.access(exe, os.X_OK) for exe in executables):
        parser.error("Check executable permissions for both adapters and the server")
    try:
        os.nice(5)
        run(args)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Archive check stopped: {exc}\n")


if __name__ == "__main__":
    main()
