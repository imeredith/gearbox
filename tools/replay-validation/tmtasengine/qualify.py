"""Run a pinned adapter or local Gearbox checkout on a hashed replay corpus offline."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from . import benchmark, pr_summary
from .fixtures import verify_file
from .reference import sha256

SIM = benchmark.ROOT / "tools/sim"
FIELDS = {"id", "map", "data", "replaySha256", "simSha256"}
# An adapter_error may be a passing fault, such as a failed allocation.
RERUN = ("transient", "adapter_error")


def adapter_source(checkout):
    source = (SIM / "src/main.rs").read_text()
    manifest = (SIM / "Cargo.toml").read_text()
    for package in ("gbx", "packs", "run"):
        path = checkout / "packages" / package
        if not (path / "Cargo.toml").is_file():
            raise ValueError(f"Missing Gearbox package: {path}")
        name = f"gearbox-{package}"
        dep = f"{name} = {{ path = {json.dumps(str(path), ensure_ascii=False)} }}"
        manifest, count = re.subn(rf"^{name} = .*", lambda _: dep, manifest, flags=re.M)
        if count != 1:
            raise ValueError(f"Expected one {name} adapter dependency")
    replay = (checkout / "packages/gbx/src/replay.rs").read_text()
    record = (checkout / "packages/run/src/record.rs").read_text()
    if "pub fn embedded_map(" not in replay:
        source = source.replace("use gearbox_gbx::Replay;", "use gearbox_gbx::{Map, Replay};")
        source = source.replace(
            "replay.embedded_map()",
            'Map::parse(replay.map_gbx.as_deref().context("missing embedded map")?)',
        )
    if "pub fn open_for_validation(" not in record:
        source = source.replace("record.open_for_validation(", "record.open(")
    return manifest, source


def build(checkout):
    checkout = checkout.resolve()
    manifest, source = adapter_source(checkout)
    key = hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    root = benchmark.ROOT / ".cache/qualify" / key
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(manifest)
    (root / "src/main.rs").write_text(source)
    subprocess.run(
        ["cargo", "+stable", "build", "--release", "--offline", "-j", os.getenv("CARGO_BUILD_JOBS", "1"),
         "--target-dir", "target"],
        cwd=root, check=True,
    )
    return root / "target/release/tmtas-sim"


def add_seeds(seeds, lines, path, rows, digest, own=False):
    """Add the reusable data of one log, by replay ID and file hash. Any row in doubt refuses it whole.

    A run's `own` checkpoint can only hold reusable results for its reference, so anything else does too.
    """
    maps = {(row["replayId"], row["replaySha256"]): row["mapId"] for row in rows}
    try:
        log = [json.loads(line) for line in lines]
    except ValueError as exc:
        raise ValueError(f"{path}: malformed or incomplete JSONL") from exc
    for rid, row in pr_summary._index(log, "id", str(path)).items():
        where, data = f"{path}: replay {rid}", row.get("data")
        if row.keys() != FIELDS or not re.fullmatch(r"[0-9a-f]{64}", str(row["replaySha256"])):
            raise ValueError(f"{where} is not a qualification result with both hashes")
        if row["simSha256"] != digest:
            raise ValueError(f"{where} used another adapter. Single-file and batch hashes differ")
        pr_summary._check_run(data, where)
        if "error" in data and data != {"error": benchmark.error_kind(data["error"])}:
            raise ValueError(f"{where} has an unknown error")
        key = rid, row["replaySha256"]
        if key not in maps or data.get("error") in RERUN:
            if own:
                raise ValueError(f"{where} doesn't belong in a checkpoint for this reference")
            continue
        if row["map"] != maps[key]:
            raise ValueError(f"{where} has a different map ID")
        if seeds.setdefault(key, data) != data:
            raise ValueError(f"{where} conflicts with another seed log")


@contextmanager
def open_checkpoint(path, seeds, rows, digest):
    """Add an interrupted run's results to `seeds`, then yield a function that saves one more."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unbuffered, so a finished row is in the file even if this process is killed.
    with path.open("a+b", buffering=0) as log:
        try:
            fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"{path}: another run is using this checkpoint") from exc
        log.seek(0)
        *lines, tail = log.read().split(b"\n")
        # A kill can only cut the last row short. Anything else isn't ours to repair.
        start = b'{"id":'
        if tail[:len(start)] != start[:len(tail)]:
            raise ValueError(f"{path}: malformed or incomplete JSONL")
        if lines:
            add_seeds(seeds, lines, path, rows, digest, own=True)
        if tail:
            print(f"{path}: dropped an incomplete last row", file=sys.stderr)
            log.truncate(sum(len(line) + 1 for line in lines))

        def save(row):
            pr_summary._check_run(row["data"], f"Replay {row['id']}")
            if row["data"].get("error") not in RERUN:
                line = json.dumps(row, separators=(",", ":")).encode() + b"\n"
                if log.write(line) != len(line):
                    raise OSError(f"{path}: could not save replay {row['id']}")

        yield save


def qualify(reference, replays, output, sim, packs, jobs=1, seed_from=(), recheck=False, checkpoint=None):
    """Run the reference. Seeded results are kept, or compared with a new run to `recheck` them.

    Each new result is also saved to the `checkpoint`, which seeds the next run of the same command.
    """
    if jobs < 1:
        raise ValueError("Use at least one replay worker")
    if checkpoint and jobs != 1:
        raise ValueError("Use one replay worker with a checkpoint")
    if checkpoint and (
        checkpoint.resolve() in (p.resolve() for p in (reference, output, sim, *seed_from))
        or checkpoint.name.lower().endswith(".gbx")
    ):
        raise ValueError("Choose a checkpoint separate from the reference, output, adapter, seeds and replays")
    if output.resolve() in (path.resolve() for path in seed_from):
        raise ValueError("Choose an output separate from the seed logs")
    if output.resolve() in (reference.resolve(), sim.resolve()) or output.name.lower().endswith(".gbx"):
        raise ValueError("Choose an output separate from the reference, adapter and replays")
    if not sim.is_file() or not os.access(sim, os.X_OK) or not packs.is_dir():
        raise ValueError("Check the simulator executable and game packs")
    with reference.open() as stream:
        rows = [json.loads(line) for line in stream]
    paths = {}
    for row in rows:
        rid = row["replayId"]
        if type(rid) is not int or rid <= 0 or rid in paths:
            raise ValueError("Expected distinct positive replay IDs")
        paths[rid] = verify_file(replays / f"{rid}.Replay.Gbx", row["replaySha256"])
    digest = sha256(sim)
    seeds = {}
    for path in seed_from:
        with path.open() as stream:
            add_seeds(seeds, stream, path, rows, digest)

    def one(row):
        rid = row["replayId"]
        seed = seeds.get((rid, row["replaySha256"]))
        if seed is not None and not recheck:
            data = seed
        else:
            try:
                data = benchmark.simulate(sim, packs, paths[rid])
            except RuntimeError as exc:
                if str(exc).startswith("Gearbox exit -"):
                    raise
                data = {"error": benchmark.error_kind(str(exc))}
            if seed is not None and data != seed:
                raise ValueError(f"Replay {rid} no longer gives its seeded result")
        result = {
            "id": rid, "map": row["mapId"], "data": data,
            "replaySha256": row["replaySha256"], "simSha256": digest,
        }
        if save and seed is None:
            save(result)
        return result

    with open_checkpoint(checkpoint, seeds, rows, digest) if checkpoint else nullcontext() as save:
        if seed_from or checkpoint:
            action = "Rechecking" if recheck else "Reusing"
            print(f"{action} {len(seeds)} of {len(rows)} results", file=sys.stderr)
        if jobs == 1:
            # Stops at the first failure. Going on after a timeout could save a late reply as the
            # next replay's result.
            results = list(map(one, rows))
        else:
            with ThreadPoolExecutor(max_workers=jobs) as pool:
                results = list(pool.map(one, rows))
    if sha256(sim) != digest:
        raise ValueError("Adapter changed during validation")
    pr_summary.compare(rows, results, results)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / "results.jsonl"
        with staged.open("w") as log:
            for result in results:
                print(json.dumps(result, separators=(",", ":")), file=log)
        staged.replace(output)


def add_seed_option(parser):
    parser.add_argument(
        "--seed-from", type=Path, action="append", default=[], metavar="JSONL",
        help="reuse results this exact adapter gave for the same files and packs (repeatable)",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True, help="server JSONL")
    parser.add_argument("--replays", type=Path, help="defaults to the reference directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--packs", type=Path, default=Path(os.getenv("TM_PACKS", benchmark.DEFAULT_PACKS)))
    parser.add_argument("--jobs", type=int, default=1)
    add_seed_option(parser)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--gearbox", type=Path, help="build against this local Gearbox checkout")
    source.add_argument("--sim", type=Path, default=benchmark.DEFAULT_SIM, help="prebuilt adapter")
    args = parser.parse_args()
    try:
        qualify(
            args.reference, args.replays or args.reference.parent, args.output,
            build(args.gearbox) if args.gearbox else args.sim, args.packs, args.jobs,
            args.seed_from,
        )
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Qualification failed: {exc}\n")


if __name__ == "__main__":
    main()
