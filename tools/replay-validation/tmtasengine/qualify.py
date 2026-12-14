"""Run a pinned adapter or local Gearbox checkout on a hashed replay corpus offline."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from . import benchmark, pr_summary
from .fixtures import verify_file
from .reference import sha256

SIM = benchmark.ROOT / "tools/sim"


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


def qualify(reference, replays, output, sim, packs, jobs=1):
    if jobs < 1:
        raise ValueError("Use at least one replay worker")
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

    def one(row):
        rid = row["replayId"]
        try:
            data = benchmark.simulate(sim, packs, paths[rid])
        except RuntimeError as exc:
            if str(exc).startswith("Gearbox exit -"):
                raise
            data = {"error": benchmark.error_kind(str(exc))}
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True, help="server JSONL")
    parser.add_argument("--replays", type=Path, help="defaults to the reference directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--packs", type=Path, default=Path(os.getenv("TM_PACKS", benchmark.DEFAULT_PACKS)))
    parser.add_argument("--jobs", type=int, default=1)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--gearbox", type=Path, help="build against this local Gearbox checkout")
    source.add_argument("--sim", type=Path, default=benchmark.DEFAULT_SIM, help="prebuilt adapter")
    args = parser.parse_args()
    try:
        qualify(
            args.reference, args.replays or args.reference.parent, args.output,
            build(args.gearbox) if args.gearbox else args.sim, args.packs, args.jobs,
        )
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Qualification failed: {exc}\n")


if __name__ == "__main__":
    main()
