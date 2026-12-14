"""Run a pinned adapter or local Gearbox checkout on a hashed replay corpus offline."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from . import benchmark, pr_summary
from .fixtures import verify_file
from .reference import sha256

SIM = benchmark.ROOT / "tools/sim"
FIELDS = {"id", "map", "data", "replaySha256", "simSha256"}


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


def read_seeds(paths, rows, digest):
    """Reusable data by replay ID and file hash. A log with any row in doubt is refused whole."""
    maps = {(row["replayId"], row["replaySha256"]): row["mapId"] for row in rows}
    seeds = {}
    for path in paths:
        with path.open() as stream:
            try:
                log = [json.loads(line) for line in stream]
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
            # An adapter_error may be a passing fault, such as a failed allocation.
            if key not in maps or data.get("error") in ("transient", "adapter_error"):
                continue
            if row["map"] != maps[key]:
                raise ValueError(f"{where} has a different map ID")
            if seeds.setdefault(key, data) != data:
                raise ValueError(f"{where} conflicts with another seed log")
    return seeds


def qualify(reference, replays, output, sim, packs, jobs=1, seed_from=(), recheck=False):
    """Run the reference. Seeded results are kept, or compared with a new run to `recheck` them."""
    if jobs < 1:
        raise ValueError("Use at least one replay worker")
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
    seeds = read_seeds(seed_from, rows, digest)
    if seed_from:
        action = "Rechecking" if recheck else "Reusing"
        print(f"{action} {len(seeds)} of {len(rows)} results", file=sys.stderr)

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
        return {
            "id": rid, "map": row["mapId"], "data": data,
            "replaySha256": row["replaySha256"], "simSha256": digest,
        }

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
