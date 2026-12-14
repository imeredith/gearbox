"""Draw replay-bearing TMX Race maps without replacement, then up to five files per map."""

import argparse
import asyncio
import csv
import json
import random
from itertools import groupby
from pathlib import Path

from .exchange import Exchange
from .fixtures import verify_file


async def candidates(client, seed, upper):
    # Shuffle the whole ID range, since the API returns each batch in its own order.
    ids = list(range(1, upper + 1))
    random.Random(seed).shuffle(ids)
    seen = set()
    for start in range(0, upper, 100):
        batch = ids[start : start + 100]
        query = "api/maps?fields=MapId,MapUid,Type,ReplayCount&count=100&id="
        path = await client._get(
            f"maps-{seed}-{upper}-{start}.json", query + ",".join(map(str, batch))
        )
        listing = json.loads(path.read_text())
        if listing["More"]:
            raise ValueError("Incomplete batch of map IDs")
        rows = {m["MapId"]: m for m in listing["Results"]}
        for mid in batch:
            m = rows.get(mid)
            if m and m["Type"] == 0 and m["ReplayCount"] > 0 and m["MapUid"] not in seen:
                seen.add(m["MapUid"])
                yield m


def draw_order(page, seed, mid):
    """Declared times by replay ID, and the map's seeded order of downloadable IDs."""
    if page["More"]:
        raise ValueError(f"Map {mid} requires another page")
    files = {r["ReplayId"]: r["ReplayTime"] for r in page["Results"] if r.get("HasFile")}
    ids = sorted(files)
    random.Random(f"{seed}-{mid}").shuffle(ids)
    return files, ids


async def sample(client, seed, upper, count):
    done = 0
    async for m in candidates(client, seed, upper):
        mid = m["MapId"]
        listing = await client._get(f"records-{mid}.json", f"api/replays?mapid={mid}&count=1000")
        files, ids = draw_order(json.loads(listing.read_text()), seed, mid)
        saved = []
        unavailable = []
        for rid in ids:
            try:
                await client.replay(rid)
            except (FileNotFoundError, ValueError):
                if client.offline:
                    raise
                unavailable.append(rid)
                continue
            saved.append({"replayId": rid, "declaredMs": files[rid]})
            if len(saved) == 5:
                break
        yield {
            "mapId": mid,
            "mapUid": m["MapUid"],
            "available": len(files),
            "unavailable": unavailable,
            "replays": saved,
        }
        if saved:
            done += 1
            if done == count:
                return
    raise ValueError(f"Exhausted map sample at {done}/{count}")


async def pinned(client, manifest):
    """Re-fetch a saved selection without looking at the current leaderboard."""
    with manifest.open(newline="") as source:
        for (mid, uid), rows in groupby(
            csv.DictReader(source), key=lambda r: (int(r["map_id"]), r["listed_uid"])
        ):
            replays = []
            for row in rows:
                rid = int(row["replay_id"])
                verify_file(await client.replay(rid), row["replay_sha256"])
                replays.append({"replayId": rid, "declaredMs": int(row["tmx_ms"])})
            yield {"mapId": mid, "mapUid": uid, "replays": replays}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache/benchmark"))
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--seed", type=int, default=20261214)
    parser.add_argument("--upper", type=int, default=376054)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--manifest", type=Path, help="reuse a benchmark CSV instead of sampling")
    args = parser.parse_args()
    if not 1 <= args.count <= args.upper:
        parser.error("require 1 <= count <= upper")
    client = Exchange(args.cache, offline=args.offline)
    selection = (
        pinned(client, args.manifest)
        if args.manifest
        else sample(client, args.seed, args.upper, args.count)
    )
    async for row in selection:
        print(json.dumps(row, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
