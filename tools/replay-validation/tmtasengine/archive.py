"""Archive public TM2020 maps and up to five random downloadable replays per map."""

import argparse
import asyncio
import fcntl
import json
import math
import random
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager, closing, contextmanager
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError

from .exchange import Exchange


@contextmanager
def writer(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "archive.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"Archive already running in {root}") from exc
        yield


class ArchiveExchange(Exchange):
    def __init__(self, root, reserve_gib=120, *, rate_limit_dir=None):
        super().__init__(root / "files")
        self.reserve = reserve_gib * 2**30
        self.deadline = (rate_limit_dir or root) / "next-request"
        self.deadline.parent.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def _request_lock(self):
        # Lock a stable inode since the deadline itself is replaced atomically.
        with self.deadline.with_suffix(".lock").open("a") as lock:
            await asyncio.to_thread(fcntl.flock, lock, fcntl.LOCK_EX)
            if self.deadline.exists():
                until = float(self.deadline.read_text())
                if not math.isfinite(until):
                    raise ValueError(f"Invalid request deadline: {self.deadline}")
                self._deadline = max(self._deadline, time.monotonic() + until - time.time())
            yield

    @property
    def next_request(self):
        return self._deadline

    @next_request.setter
    def next_request(self, value):
        self._deadline = value
        if value:
            stage = self.deadline.with_suffix(".tmp")
            stage.write_text(str(time.time() + max(0, value - time.monotonic())))
            stage.replace(self.deadline)

    def check_space(self):
        if shutil.disk_usage(self.cache).free < self.reserve:
            raise RuntimeError(f"Free space below {self.reserve / 2**30:g} GiB reserve")

    async def _get(self, filename, endpoint):
        self.check_space()
        path = self.cache / filename
        if path.is_file() and not (self.refresh and filename.endswith(".json")):
            if filename.endswith(".Gbx"):
                with path.open("rb") as existing:
                    if existing.read(3) != b"GBX":
                        raise ValueError(f"Invalid cached GBX: {path}")
            return path
        path = await super()._get(filename, endpoint)
        self.check_space()
        return path


@contextmanager
def listing(path, key):
    try:
        page = json.loads(path.read_bytes())
        if (
            not isinstance(page, dict)
            or not isinstance(page.get("More"), bool)
            or not isinstance(page.get("Results"), list)
            or any(
                not isinstance(row, dict) or type(row.get(key)) is not int or row[key] <= 0
                for row in page["Results"]
            )
        ):
            raise ValueError(f"Invalid listing: {path}")
        yield page["Results"], page["More"]
    except ValueError:
        path.replace(path.with_suffix(".invalid"))
        raise


async def pages(client, name, endpoint, key, *, map_ids=None):
    seen = set()
    cursor = ""
    while True:
        suffix = f"&after={cursor}" if cursor else ""
        path = await client._get(f"{name}{suffix}.json", endpoint + suffix)
        with listing(path, key) as (rows, more):
            if more and (not rows or rows[-1][key] in seen):
                raise ValueError(f"Pagination stalled for {name}")
            if map_ids is not None and any(
                row[key] not in map_ids or "MapUid" not in row or "Type" not in row
                for row in rows
            ):
                raise ValueError(f"Unexpected map listing: {path}")
            if key == "ReplayId" and any(
                not isinstance(row.get("HasFile"), bool) for row in rows
            ):
                raise ValueError(f"Missing file availability: {path}")
        yield rows
        if not more:
            break
        cursor = rows[-1][key]
        seen.add(cursor)


async def fetch(download, identifier):
    try:
        return await download(identifier)
    except FileNotFoundError as exc:
        if isinstance(exc.__cause__, HTTPError) and exc.__cause__.code in (404, 410):
            return None
        raise


async def collect(client, seed, row, db):
    mid = row["MapId"]
    if not await fetch(client.map, mid):
        return None
    if row.get("ReplayCount") == 0:
        return [], []
    ids = set()
    async for page in pages(
        client, f"records-{mid}", f"api/replays?mapid={mid}&count=1000", "ReplayId"
    ):
        ids.update(r["ReplayId"] for r in page if r["HasFile"])
    draw = sorted(ids)
    random.Random(f"{seed}-{mid}").shuffle(draw)
    # Count already published files first so a retry after a substitution
    # cannot download a sixth replay if the original file has recovered.
    pending = {r[0] for r in db.execute(
        "SELECT replay_id FROM pending_replays WHERE map_id = ?", (mid,)
    )}
    draw.sort(key=lambda rid: rid not in pending)
    saved = []
    unavailable = []
    failed = None
    for i, rid in enumerate(draw):
        try:
            downloaded = await fetch(client.replay, rid)
        except HTTPError as exc:
            # Exchange has exhausted its retries. Allow one broken file,
            # never a rate limit, outage, or a reduced sample.
            if (exc.code != 500 or exc.headers.get("Retry-After") or failed is not None
                    or len(saved) + len(draw) - i - 1 < 5):
                raise
            failed = exc
            unavailable.append(rid)
            print(json.dumps({"map": mid, "replay": rid, "http": 500, "action": "try alternate"}),
                  flush=True)
            continue
        if downloaded:
            saved.append(rid)
            # All listings and this file are complete. Let offline checks
            # start even if a later download interrupts this map.
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO pending_replays VALUES (?, ?, ?)",
                    (mid, row["MapUid"], rid),
                )
            if len(saved) == 5:
                break
        else:
            unavailable.append(rid)
    if failed is not None and len(saved) < 5:
        raise failed
    return saved, unavailable


async def initialize(db, client, seed, upper):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS progress (
            seed INTEGER, upper_id INTEGER, processed INTEGER
        );
        CREATE TABLE IF NOT EXISTS maps (
            map_id INTEGER PRIMARY KEY, uid TEXT, type INTEGER,
            downloaded INTEGER, replay_count INTEGER,
            replay_ids TEXT, unavailable_ids TEXT
        );
        CREATE TABLE IF NOT EXISTS pending_replays (
            map_id INTEGER, uid TEXT, replay_id INTEGER, PRIMARY KEY (map_id, replay_id)
        );
        CREATE TABLE IF NOT EXISTS deferred_maps (
            map_id INTEGER PRIMARY KEY, listing TEXT, retry_at REAL
        );
    """)
    current = db.execute("SELECT * FROM progress").fetchone()
    if current:
        if seed not in (None, current[0]) or upper not in (None, current[1]):
            raise ValueError("Resume with the original seed and upper ID or a new data directory")
        return current
    if upper is None:
        path = await client._get("newest.json", "api/maps?fields=MapId&count=100&order1=0")
        with listing(path, "MapId") as (rows, _):
            if not rows:
                raise ValueError("TMX returned no maps")
            upper = max(r["MapId"] for r in rows)
    seed = 20261214 if seed is None else seed
    if upper < 1:
        raise ValueError("Upper ID must be positive")
    with db:
        db.execute("INSERT INTO progress VALUES (?, ?, 0)", (seed, upper))
    return seed, upper, 0


def finish_map(db, row, result):
    saved, missing = result or ([], [])
    mid = row["MapId"]
    db.execute(
        "INSERT INTO maps VALUES (?, ?, ?, ?, ?, ?, ?)",
        (mid, row["MapUid"], row["Type"], int(result is not None),
         len(saved), json.dumps(saved), json.dumps(missing)),
    )
    db.execute("DELETE FROM pending_replays WHERE map_id = ?", (mid,))
    db.execute("DELETE FROM deferred_maps WHERE map_id = ?", (mid,))


async def retry_deferred(db, client, seed):
    for mid, listing_json in db.execute(
        "SELECT map_id, listing FROM deferred_maps WHERE retry_at <= ? ORDER BY retry_at",
        (time.time(),),
    ).fetchall():
        row = json.loads(listing_json)
        try:
            result = await collect(client, seed, row, db)
        except HTTPError as exc:
            if exc.code != 500 or exc.headers.get("Retry-After"):
                raise
            with db:
                db.execute("UPDATE deferred_maps SET retry_at = ? WHERE map_id = ?",
                           (time.time() + 1800, mid))
            return
        with db:
            finish_map(db, row, result)


async def archive(root, *, seed=None, upper=None, reserve_gib=120, rate_limit_dir=None):
    if reserve_gib < 0:
        raise ValueError("Reserve must be nonnegative")
    with writer(root), closing(sqlite3.connect(root / "archive.sqlite3")) as db:
        client = ArchiveExchange(root, reserve_gib, rate_limit_dir=rate_limit_dir)
        seed, upper, done = await initialize(db, client, seed, upper)
        consecutive_failure = False
        ids = list(range(1, upper + 1))
        random.Random(seed).shuffle(ids)
        for start in range(done // 100 * 100 if done < upper else upper, upper, 100):
            await retry_deferred(db, client, seed)
            batch = ids[start : start + 100]
            endpoint = "api/maps?fields=MapId,MapUid,Type,ReplayCount&count=100&id="
            rows = {}
            async for page in pages(
                client, f"maps-{start}", endpoint + ",".join(map(str, batch)), "MapId",
                map_ids=batch,
            ):
                rows.update((row["MapId"], row) for row in page)
            for index, mid in enumerate(batch, start + 1):
                if index <= done:
                    continue
                row = rows.get(mid)
                if row:
                    try:
                        result = await collect(client, seed, row, db)
                    except HTTPError as exc:
                        if (exc.code != 500 or exc.headers.get("Retry-After")
                                or consecutive_failure or index == upper):
                            raise
                        # Keep the listing and cursor together, including across restarts.
                        with db:
                            db.execute("INSERT INTO deferred_maps VALUES (?, ?, ?)",
                                       (mid, json.dumps(row), time.time() + 1800))
                            db.execute("UPDATE progress SET processed = ?", (index,))
                        print(json.dumps({"map": mid, "http": 500, "action": "deferred"}), flush=True)
                        consecutive_failure = True
                        continue
                    consecutive_failure = False
                with db:
                    if row:
                        finish_map(db, row, result)
                    db.execute("UPDATE progress SET processed = ?", (index,))
            print(json.dumps({"processed": start + len(batch), "upper": upper}), flush=True)
        await retry_deferred(db, client, seed)
        if db.execute("SELECT 1 FROM deferred_maps LIMIT 1").fetchone():
            raise RuntimeError("Deferred maps still pending. Resume after the retry delay.")


def status(root):
    path = root / "archive.sqlite3"
    if not path.is_file():
        return {"state": "not-started"}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='progress'").fetchone():
            return {"state": "initializing"}
        deferred = 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='deferred_maps'").fetchone():
            deferred = db.execute("SELECT COUNT(*) FROM deferred_maps").fetchone()[0]
        row = db.execute("""
            SELECT seed, upper_id, processed,
                   (SELECT COUNT(*) FROM maps),
                   (SELECT COALESCE(SUM(downloaded), 0) FROM maps),
                   (SELECT COALESCE(SUM(replay_count), 0) FROM maps)
            FROM progress
        """).fetchone()
    if not row:
        return {"state": "initializing"}
    seed, upper, processed, listed, maps, replays = row
    return {
        "state": "complete" if processed == upper and not deferred else "incomplete",
        "deferred": deferred,
        "seed": seed, "upper": upper, "processed": processed,
        "listed": listed, "maps": maps, "unavailable": listed - maps,
        "replays": replays, "freeGiB": round(shutil.disk_usage(root).free / 2**30, 2),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run")
    run.add_argument("--seed", type=int)
    run.add_argument("--upper", type=int)
    run.add_argument("--reserve-gib", type=int, default=120)
    run.add_argument("--rate-limit-dir", type=Path, help="shared TMX clock (default: data directory)")
    for cmd in (run, commands.add_parser("status")):
        cmd.add_argument("--data-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.action == "run":
            asyncio.run(
                archive(
                    args.data_dir, seed=args.seed, upper=args.upper, reserve_gib=args.reserve_gib,
                    rate_limit_dir=args.rate_limit_dir,
                )
            )
        print(json.dumps(status(args.data_dir)), flush=True)
    except (OSError, IncompleteRead, ValueError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"Archive stopped: {exc}\n")


if __name__ == "__main__":
    main()
