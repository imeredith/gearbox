"""Drop replays whose server finish differs from the recording and redraw on the same maps.

Reads an existing sample and its results without changing them. Prints a new
manifest for tmtasengine.benchmark and logs a decision for every replay.
Gearbox results are never consulted.
"""

import argparse
import asyncio
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

from .benchmark import run_server
from .exchange import Exchange
from .fixtures import verify_file
from .reference import sha256
from .sample import draw_order


def outcome(server):
    """Describe the finish alone. The server's acceptance stays in its own status field."""
    if "error" in server:
        return "error"
    if server["timeMs"] is None:
        return "dnf"
    return "match" if server["timeMs"] == server["declaredMs"] else "time_differs"


def identified(server, uid, declared):
    """Whether the file holds the listed map and time."""
    return server.get("mapUid") == uid and server.get("declaredMs") == declared


def screen(item, results, source, cache, server_hash):
    """Copy originals the server did not contradict and describe every decision."""
    rows = []
    for replay in item["replays"]:
        rid, declared = replay["replayId"], replay["declaredMs"]
        result = results[rid]
        server = result["server"]
        found = outcome(server)
        if (
            found == "error"
            or server["serverSha256"] != server_hash
            or (result["mapId"], result["declaredMs"]) != (item["mapId"], declared)
        ):
            raise ValueError(f"Unusable original result for replay {rid}: {found}")
        name = f"{rid}.Replay.Gbx"
        verify_file(source / name, result["replaySha256"])
        keep = found != "time_differs"
        if keep:
            shutil.copyfile(source / name, cache / name)
            verify_file(cache / name, result["replaySha256"])
        rows.append(
            {
                "mapId": item["mapId"],
                **replay,
                "origin": "original",
                "action": "keep" if keep else "discard",
                "outcome": found,
                "identified": identified(server, item["mapUid"], declared),
                "replaySha256": result["replaySha256"],
                "server": server,
            }
        )
    return rows


async def refill(client, item, page, seed, slots, hashes, server):
    """Continue the original seeded draw and yield a decision for each candidate."""
    mid, uid = item["mapId"], item["mapUid"]
    files, ids = draw_order(page, seed, mid)
    used = [r["replayId"] for r in item["replays"]] + item["unavailable"]
    if set(ids[: len(used)]) != set(used):
        raise ValueError(f"Map {mid} does not continue the original draw")
    for rid in ids[len(used) :]:
        if not slots:
            return
        row = {"mapId": mid, "replayId": rid, "declaredMs": files[rid], "origin": "replacement"}
        try:
            path = await client.replay(rid)
        except (FileNotFoundError, ValueError):
            if client.offline:
                raise
            yield {**row, "action": "reject", "outcome": "unavailable"}
            continue
        digest = sha256(path)
        result = await asyncio.to_thread(run_server, server, path)
        found = "duplicate" if digest in hashes else outcome(result)
        hashes.add(digest)
        same = identified(result, uid, files[rid])
        accept = found == "match" and same and result["status"] == "valid"
        slots -= accept
        yield {
            **row,
            "action": "accept" if accept else "reject",
            "outcome": found,
            "identified": same,
            "replaySha256": digest,
            "server": result,
        }


async def run(source, client, server, seed, record):
    """Yield the new manifest, passing each decision to record."""
    items = [json.loads(line) for line in (source / "sample.jsonl").read_text().splitlines()]
    rows = [json.loads(line) for line in (source / "results.jsonl").read_text().splitlines()]
    results = {r["replayId"]: r for r in rows}
    drawn = [r["replayId"] for item in items for r in item["replays"]]
    if len(results) != len(rows) or len(set(drawn)) != len(drawn) or results.keys() != set(drawn):
        raise ValueError("Expected exactly one result for every sampled replay")
    server_hash = sha256(server)
    hashes = {r["replaySha256"] for r in rows}
    for item in items:
        screened = screen(item, results, source, client.cache, server_hash)
        slots = 0
        for row in screened:
            record(row)
            slots += row["action"] == "discard"
        unavailable = list(item["unavailable"])
        if slots:
            page = json.loads((source / f"records-{item['mapId']}.json").read_text())
            async for row in refill(client, item, page, seed, slots, hashes, server):
                record(row)
                screened.append(row)
                if row["outcome"] == "unavailable":
                    unavailable.append(row["replayId"])
        yield {
            **item,
            "unavailable": unavailable,
            "replays": [
                {k: r[k] for k in ("replayId", "declaredMs")}
                for r in screened
                if r["action"] in ("keep", "accept")
            ],
        }


async def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source", type=Path, default=Path(".cache/benchmark"))
    parser.add_argument("--cache", type=Path, default=Path(".cache/filtered"))
    parser.add_argument(
        "--server",
        type=Path,
        default=Path(os.getenv("TM_SERVER", ".cache/server/TrackmaniaServer")),
    )
    parser.add_argument("--seed", type=int, default=20261214)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--log", type=Path, help="decisions, default CACHE/decisions.jsonl")
    args = parser.parse_args()
    if not args.server.is_file():
        parser.error("Check --server")
    if args.cache.resolve().is_relative_to(args.source.resolve()):
        parser.error("--cache must be outside --source, which is left unchanged")
    log_path = args.log or args.cache / "decisions.jsonl"
    if log_path.resolve().is_relative_to(args.source.resolve()):
        parser.error("--log must be outside --source, which is left unchanged")
    client = Exchange(args.cache, offline=args.offline)
    counts = Counter()
    with log_path.open("w") as log:

        def record(row):
            print(json.dumps(row, separators=(",", ":")), file=log, flush=True)
            status = row.get("server", {}).get("status", "none")
            label = f"{row['origin']} {row['action']} {row['outcome']} server={status}"
            counts[label + ("" if row.get("identified", True) else " wrong-identity")] += 1

        async for item in run(args.source, client, args.server, args.seed, record):
            print(json.dumps(item, separators=(",", ":")), flush=True)
            counts["manifest maps"] += 1
            counts["manifest maps without replays"] += not item["replays"]
            counts["manifest replays"] += len(item["replays"])
    print(json.dumps(counts, indent=2, sort_keys=True), file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main())
