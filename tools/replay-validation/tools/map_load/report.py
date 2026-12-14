"""Join a frozen inventory to loader output, then find candidate replays offline."""

import argparse
import hashlib
import json
import re
import signal
import sqlite3
import subprocess
from collections import defaultdict
from contextlib import closing
from pathlib import Path


# Interrupts and resource kills must not become cached map failures.
CRASH_SIGNALS = {signal.SIGABRT, signal.SIGBUS, signal.SIGFPE, signal.SIGILL, signal.SIGSEGV}


def replay_index(directories):
    index = defaultdict(set)
    for directory in directories:
        for path in directory.glob("*.Replay.Gbx"):
            rid = path.name.removesuffix(".Replay.Gbx")
            if not rid.isdecimal():
                continue
            with path.open("rb") as stream:
                match = re.search(rb'<map\s+uid="([^"]+)"', stream.read(65536))
            if match:
                index[match[1].decode()].add(int(rid))
    return index


def uid_conflict(row, uid):
    return bool(uid and row["mapUid"] and uid != row["mapUid"])


def results(rows, lines):
    for row, line in zip(rows, lines, strict=True):
        uid, stage, error = line.rstrip("\n").split("\t")
        if stage not in {"ok", "map", "prepare", "open", "read", "abort"} or (stage == "ok") == bool(error):
            raise ValueError(f"Invalid result for {row['path']}: {line}")
        result = dict(row, stage=stage, error=error, parsedUid=uid or None)
        if stage != "read" and uid_conflict(row, uid):
            result.update(stage="uid_mismatch", probeStage=stage)
        yield result


def run_probe(rows, probe, packs):
    paths = "".join(row["path"] + "\n" for row in rows)
    proc = subprocess.run([probe, packs], input=paths.encode(), stdout=subprocess.PIPE)
    if -proc.returncode not in CRASH_SIGNALS:
        proc.check_returncode()
        return list(results(rows, proc.stdout.decode().splitlines())), None

    # Only newline-terminated records survived. Even a UTF-8 character can be cut short.
    lines = proc.stdout.split(b"\n")[:-1]
    if len(lines) >= len(rows):
        proc.check_returncode()  # No input left to blame, e.g. an abort at shutdown.
    complete = list(results(rows[:len(lines)], (line.decode() for line in lines)))
    return complete, signal.Signals(-proc.returncode).name


def load(rows, probe, packs):
    loaded = []
    while True:
        complete, crash = run_probe(rows, probe, packs)
        loaded.extend(complete)
        if crash is None:
            return loaded
        if not complete:
            # PackSet::open runs even without input. A startup crash is fatal.
            run_probe([], probe, packs)
        # A buffered probe may have lost earlier verdicts. Confirm the crash
        # on one map in a fresh process before resuming the rest of the batch.
        for i in range(len(complete), len(rows)):
            row = rows[i]
            single, failure = run_probe([row], probe, packs)
            if failure is None:
                loaded.extend(single)
                continue
            if failure != crash:
                raise RuntimeError(f"Inconsistent load for {row['path']}: {crash} then {failure}")
            loaded.extend(results([row], [f"\tabort\t{crash}"]))
            rows = rows[i + 1:]
            break
        else:
            path = rows[len(complete)]["path"]
            raise RuntimeError(f"Inconsistent load: could not reproduce {crash} from {path}")
        if not rows:
            return loaded


def verify_failures(failed, probe, packs):
    # load already reproduced process crashes in isolation.
    failed = [row for row in failed if row["stage"] != "abort"]
    if failed:
        for original, retry in zip(failed, load(failed, probe, packs), strict=True):
            if original != retry:
                raise RuntimeError(f"Inconsistent load for {original['path']}: {retry}")


def digest(path):
    sha = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            sha.update(block)
    return sha.hexdigest()


def verify_loader(probe, loader):
    if digest(probe) != loader:
        raise RuntimeError("Changed loader")


def verify_map(row):
    if digest(row["path"]) != row["sha256"]:
        raise RuntimeError(f"Changed map {row['path']}")


def linked(rows, directories):
    index = replay_index(directories)
    for row in rows:
        verify_map(row)
        uid = row["mapUid"] or row["parsedUid"]
        if row["stage"] == "uid_mismatch":
            uid = None
        yield dict(row, attempts=2 if row["stage"] != "ok" else 1,
                   relatedReplayIds=sorted(index.get(uid, ())))


def report(rows, probe, packs, directories):
    verify_failures([r for r in rows if r["stage"] != "ok"], probe, packs)
    yield from linked(rows, directories)


def save(db, loader, rows):
    with db:
        db.executemany("INSERT OR IGNORE INTO checked VALUES (?, ?, ?, ?, ?)", (
            (loader, r["sha256"], r["parsedUid"], r["stage"], r["error"]) for r in rows
            if r["stage"] != "uid_mismatch" and not uid_conflict(r, r["parsedUid"])
        ))


def seed_successes(db, loader, source, original_hash):
    # Legacy reports lack a binary fingerprint. Require explicit provenance.
    with source.open() as stream:
        rows = []
        for row in map(json.loads, stream):
            if row.get("loaderSha256", original_hash) != loader:
                raise ValueError("Seed loader hash missing or different")
            if (row["skip"] is None and row["stage"] == "ok" and row["error"] == ""
                    and row["attempts"] == 1):
                rows.append(row)
        save(db, loader, rows)


def incremental(maps, probe, packs, db, loader, chunk_size=64):
    # Only the probe's verdict belongs to the content. IDs, exclusions and
    # candidate replays must always come from this run's snapshot.
    pending = []
    for row in maps:
        hit = db.execute(
            "SELECT uid, stage, error FROM checked WHERE loader=? AND sha256=?",
            (loader, row["sha256"]),
        ).fetchone()
        if hit and uid_conflict(row, hit[0]):
            # Recheck disputed legacy entries against the current inventory.
            with db:
                db.execute("DELETE FROM checked WHERE loader=? AND sha256=?",
                           (loader, row["sha256"]))
            hit = None
        row["reused"] = hit is not None
        if hit is None:
            pending.append(row)
        else:
            uid, stage, error = hit
            row.update(parsedUid=uid, stage=stage, error=error)

    for start in range(0, len(pending), chunk_size):
        chunk = pending[start:start + chunk_size]
        loaded = load(chunk, probe, packs)
        verify_loader(probe, loader)
        for row in loaded:
            verify_map(row)
        save(db, loader, [r for r in loaded if r["stage"] == "ok"])
        failed = [r for r in loaded if r["stage"] != "ok"]
        if failed:
            verify_failures(failed, probe, packs)
            verify_loader(probe, loader)
            for row in failed:
                verify_map(row)
                if row["stage"] == "read":
                    raise RuntimeError(f"Cannot read {row['path']}")
            save(db, loader, failed)
        for row, result in zip(chunk, loaded, strict=True):
            row.update(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--seed-loader-sha256")
    parser.add_argument("inventory", type=Path)
    parser.add_argument("probe", type=Path)
    parser.add_argument("packs", type=Path)
    parser.add_argument("directories", nargs="*", type=Path)
    args = parser.parse_intermixed_args()
    if (args.seed and not args.cache) or (args.seed_loader_sha256 and not args.seed):
        parser.error("--seed requires --cache and --seed-loader-sha256 requires --seed")
    with args.inventory.open() as source:
        maps = [r for r in map(json.loads, source) if not r["skip"]]
    loader = digest(args.probe)
    if args.cache:
        with closing(sqlite3.connect(args.cache)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS checked (
                loader TEXT, sha256 TEXT, uid TEXT, stage TEXT, error TEXT,
                PRIMARY KEY (loader, sha256))""")
            if args.seed:
                seed_successes(db, loader, args.seed, args.seed_loader_sha256)
            incremental(maps, args.probe, args.packs, db, loader)
        output = linked(maps, args.directories)
    else:
        output = report(load(maps, args.probe, args.packs), args.probe, args.packs, args.directories)
    for result in output:
        print(json.dumps(dict(result, loaderSha256=loader)))
    verify_loader(args.probe, loader)


if __name__ == "__main__":
    main()
