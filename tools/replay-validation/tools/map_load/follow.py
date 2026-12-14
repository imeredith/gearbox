"""Check newly published local map files without waiting for replay downloads."""

import argparse
import fcntl
import json
import os
import time
from pathlib import Path

from tmtasengine.archive_check import utc_timestamp
from tools.map_load import report, snapshot


def changed(files, seen):
    # The archive publishes complete files by rename. Only reread a file when
    # its metadata changes, but verify the bytes on every process restart.
    for path in files.glob("*.Map.Gbx"):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        stamp = stat.st_ino, stat.st_ctime_ns, stat.st_size
        if seen.get(path) != stamp:
            seen[path] = stamp
            yield path


def resume(log, loader):
    log.seek(0)
    done = {}
    while line := log.readline():
        if not line.endswith(b"\n"):
            if not done or not line.startswith(b'{"mapId":'):
                raise ValueError("Unrecognised or incomplete results file")
            log.truncate(log.tell() - len(line))
            break
        row = json.loads(line)
        if row["loaderSha256"] != loader:
            raise ValueError("Use a new log for a different map loader")
        done[row["mapId"]] = row["sha256"]
    return done


def follow(files, probe, packs, output, exclusions, until, covered=None):
    loader = report.digest(probe)
    seen = {}
    # An already running batch owns its frozen inputs. Never skip a
    # replacement with the same map ID but a different digest.
    prior = {}
    if covered:
        with covered.open() as source:
            prior = {r["mapId"]: r["sha256"] for r in map(json.loads, source)}
    with output.open("a+b") as log:
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prior.update(resume(log, loader))
        while until is None or time.time() < until:
            paths = list(changed(files, seen))
            rows = snapshot.inventory(files, exclusions, paths=paths)
            pending = [r for r in rows if prior.get(r["mapId"]) != r["sha256"]]
            pending.sort(key=lambda r: seen[Path(r["path"])][1], reverse=True)
            for i in range(0, len(pending), 64):
                if until is not None and time.time() >= until:
                    return
                chunk = pending[i:i + 64]
                batch = [r for r in chunk if not r["skip"]]
                loaded = report.load(batch, probe, packs) if batch else []
                report.verify_failures([r for r in loaded if r["stage"] != "ok"], probe, packs)
                report.verify_loader(probe, loader)
                results = iter(loaded)
                for item in chunk:
                    row = dict(item, stage="skipped") if item["skip"] else next(results)
                    report.verify_map(row)
                    row["attempts"] = 0 if row["skip"] else (1 if row["stage"] == "ok" else 2)
                    row["loaderSha256"] = loader
                    log.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
                    prior[row["mapId"]] = row["sha256"]
                    if row["stage"] not in ("ok", "skipped"):
                        print(row["mapId"], row["stage"], row["error"][:240], flush=True)
                log.flush()
                os.fsync(log.fileno())
            if until is None:
                return
            time.sleep(max(0, min(30, until - time.time())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("files", "probe", "packs", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--covered", type=Path, help="Frozen maps.jsonl assigned to a separate batch")
    parser.add_argument("--follow-until", type=utc_timestamp)
    args = parser.parse_args()
    if not args.files.is_dir() or not args.packs.is_dir():
        parser.error("Missing map or packs directory")
    if args.output.resolve().is_relative_to(args.files.resolve()) or (
        args.output.exists() and any(p and args.output.samefile(p)
                                     for p in (args.probe, args.covered, args.reference))
    ):
        parser.error("Keep the output separate from the inputs")
    exclusions = Path(__file__).with_name("exclusions.jsonl").read_text().splitlines()
    if args.reference:
        exclusions.extend(args.reference.read_text().splitlines())
    follow(args.files, args.probe, args.packs, args.output, exclusions, args.follow_until, args.covered)


if __name__ == "__main__":
    main()
