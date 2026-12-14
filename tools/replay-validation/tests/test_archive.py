import asyncio
import io
import json
import random
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from tmtasengine import archive, exchange


def listing(*rows, more=False):
    return json.dumps({"Results": rows, "More": more}).encode()


def item(mid):
    return {"MapId": mid, "MapUid": "map", "Type": 3}


def replay(rid):
    return {"ReplayId": rid, "HasFile": True}


def error(endpoint, code, headers=None):
    exc = HTTPError(endpoint, code, "error", headers or {}, io.BytesIO())
    exc.close()
    return exc


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.download = self.enterContext(patch.object(exchange, "_download"))
        self.now = 100
        clock = self.enterContext(patch.object(exchange, "time"))
        self.enterContext(patch.object(archive, "time", clock))
        clock.monotonic.side_effect = clock.time.side_effect = lambda: self.now
        loop = self.enterContext(patch.object(exchange, "asyncio"))
        loop.Lock = asyncio.Lock
        loop.to_thread = asyncio.to_thread

        async def sleep(seconds):
            self.now += seconds

        loop.sleep = sleep

    async def run_archive(self, **kwargs):
        with patch("builtins.print"):
            await archive.archive(self.root, reserve_gib=0, **kwargs)

    async def test_random_all_types_pages_missing_files_and_global_delay(self):
        starts = []
        maps = []
        attempts = []

        def download(endpoint):
            starts.append(self.now)
            if len(starts) == 1:
                raise error(endpoint, 429, {"Retry-After": "9"})
            query = parse_qs(urlsplit(endpoint).query)
            if endpoint.startswith("api/maps"):
                if "id" not in query:
                    return listing({"MapId": 2}, {"MapId": 4})
                if "after" in query:
                    self.assertEqual(query["after"], ["2"])
                    return listing(dict(item(3), ReplayCount=0))
                return listing(item(1), item(2), more=True)
            if endpoint.startswith("mapgbx/"):
                maps.append(int(endpoint.split("/")[1]))
                if endpoint == "mapgbx/2":
                    raise error(endpoint, 404)
                return b"GBXmap"
            if endpoint.startswith("api/replays"):
                self.assertEqual(query["mapid"], ["1"])
                if "after" in query:
                    self.assertEqual(query["after"], ["4"])
                    return listing(*(replay(i) for i in range(4, 10)))
                return listing({"ReplayId": 19, "HasFile": False},
                               *(replay(i) for i in range(1, 5)), more=True)
            attempts.append(int(endpoint.split("/")[1]))
            if len(attempts) == 1:
                raise error(endpoint, 410)
            if len(attempts) == 2:
                raise error(endpoint, 404)
            return b"GBXreplay"

        self.download.side_effect = download
        await self.run_archive(seed=5)
        self.assertEqual(starts[1] - starts[0], 9)
        self.assertTrue(all(b - a >= 2 for a, b in zip(starts, starts[1:])))
        ids = [1, 2, 3, 4]
        random.Random(5).shuffle(ids)
        self.assertEqual(maps, [mid for mid in ids if mid != 4])
        ids = list(range(1, 10))
        random.Random("5-1").shuffle(ids)
        self.assertEqual(attempts, ids[:7])
        status = archive.status(self.root)
        self.assertEqual(status["state"], "complete")
        self.assertEqual(status["processed"], 4)
        self.assertEqual(status["maps"], 2)
        self.assertEqual(status["unavailable"], 1)
        self.assertEqual(status["replays"], 5)
        with closing(sqlite3.connect(self.root / "archive.sqlite3")) as db:
            saved, missing = db.execute(
                "SELECT replay_ids, unavailable_ids FROM maps WHERE map_id=1"
            ).fetchone()
        self.assertEqual(json.loads(saved), attempts[2:])
        self.assertEqual(json.loads(missing), attempts[:2])
        self.download.reset_mock()
        await self.run_archive()
        self.download.assert_not_called()

    async def test_one_broken_replay_can_be_replaced_without_lowering_the_sample(self):
        draw = list(range(1, 7))
        random.Random("12-1").shuffle(draw)
        self.download.side_effect = [
            listing(item(1)), b"GBXmap", listing(*map(replay, draw)),
            b"GBXfirst", *(error("file", 500) for _ in range(3)),
            b"GBXsecond", b"GBXthird", b"GBXfourth", b"GBXfifth",
        ]
        await self.run_archive(upper=1, seed=12)
        attempts = [int(call.args[0].split("/")[1]) for call in self.download.call_args_list[3:]]
        self.assertEqual(attempts, draw[:1] + [draw[1]] * 3 + draw[2:])
        with closing(sqlite3.connect(self.root / "archive.sqlite3")) as db:
            saved, failed = db.execute("SELECT replay_ids, unavailable_ids FROM maps").fetchone()
        self.assertEqual(json.loads(saved), draw[:1] + draw[2:])
        self.assertEqual(json.loads(failed), [draw[1]])
        self.assertEqual(archive.status(self.root)["replays"], 5)

    async def test_replay_substitution_respects_backoff_and_stops_on_outage(self):
        self.download.side_effect = [
            listing(item(1)), b"GBXmap", listing(*map(replay, range(1, 8))),
            *(error("file", 500, {"Retry-After": "60"}) for _ in range(3)),
        ]
        with self.assertRaises(HTTPError):
            await self.run_archive(upper=1, seed=12)
        before = self.now
        self.download.side_effect = [error("file", 500) for _ in range(6)]
        with self.assertRaises(HTTPError):
            await self.run_archive()
        self.assertGreaterEqual(self.now - before, 60)
        self.assertEqual(archive.status(self.root)["processed"], 0)

    async def test_unavailable_alternate_does_not_hide_incomplete_sample(self):
        self.download.side_effect = [
            listing(item(1)), b"GBXmap", listing(*map(replay, range(1, 7))),
            *(error("file", 500) for _ in range(3)),
            *(b"GBXok" for _ in range(4)), error("file", 410),
        ]
        with self.assertRaises(HTTPError) as caught:
            await self.run_archive(upper=1, seed=12)
        self.assertEqual(caught.exception.code, 500)
        self.assertEqual(archive.status(self.root)["processed"], 0)
        self.download.side_effect = [b"GBXrecovered"]
        await self.run_archive()
        self.assertEqual(archive.status(self.root)["replays"], 5)
        self.assertEqual(len(list((self.root / "files").glob("*.Replay.Gbx"))), 5)

    async def test_deferred_map_keeps_complete_files_and_retries_after_restart(self):
        self.download.side_effect = [
            listing(item(1), dict(item(2), ReplayCount=0)), b"GBXmap",
            listing(replay(1), replay(2)), b"GBXone",
            *(error("file", 500) for _ in range(3)), b"GBXother",
        ]
        with self.assertRaisesRegex(RuntimeError, "Deferred maps"):
            await self.run_archive(upper=2, seed=12)
        state = archive.status(self.root)
        self.assertEqual((state["state"], state["maps"], state["deferred"]), ("incomplete", 1, 1))
        self.assertEqual(self.download.call_args.args[0], "mapgbx/2")
        self.download.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Deferred maps"):
            await self.run_archive()
        self.download.assert_not_called()
        self.now += 1801
        self.download.side_effect = [b"GBXtwo"]
        await self.run_archive()
        self.assertEqual(self.download.call_count, 1)
        state = archive.status(self.root)
        self.assertEqual((state["state"], state["deferred"], state["replays"]), ("complete", 0, 2))

    async def test_second_map_with_server_errors_stops_the_run(self):
        self.download.side_effect = [
            listing(item(1), item(2), item(3)), *(error("map", 500) for _ in range(6))
        ]
        with self.assertRaises(HTTPError):
            await self.run_archive(upper=3, seed=12)
        state = archive.status(self.root)
        self.assertEqual((state["processed"], state["deferred"]), (1, 1))

    async def test_resume_partial_map_and_retry_after_across_restart(self):
        self.download.side_effect = [
            listing(item(1)), b"GBXmap", listing(replay(8), replay(9)), b"GBXreplay",
            TimeoutError(), TimeoutError(), error("file", 429, {"Retry-After": "60"}),
        ]
        with self.assertRaises(HTTPError):
            await self.run_archive(upper=1, seed=12)
        self.assertEqual(archive.status(self.root)["processed"], 0)
        with closing(sqlite3.connect(self.root / "archive.sqlite3")) as reader:
            pending, = reader.execute("SELECT map_id, uid, replay_id FROM pending_replays")
            self.assertEqual(pending[:2], (1, "map"))
            self.assertEqual(
                (self.root / "files" / f"{pending[2]}.Replay.Gbx").read_bytes(), b"GBXreplay"
            )
        last = self.download.call_args
        before = self.now
        self.download.reset_mock()
        self.download.side_effect = [b"GBXreplay"]
        await self.run_archive()
        self.assertEqual(self.now - before, 60)
        self.assertEqual(self.download.call_args_list, [last])
        self.assertEqual(archive.status(self.root)["replays"], 2)
        with closing(sqlite3.connect(self.root / "archive.sqlite3")) as reader:
            self.assertFalse(reader.execute("SELECT * FROM pending_replays").fetchall())
        with self.assertRaises(ValueError):
            await self.run_archive(upper=2)
        with self.assertRaises(ValueError):
            await self.run_archive(seed=13)

    async def test_batch_boundary_and_restart(self):
        self.download.side_effect = [listing(), RuntimeError("interrupt")]
        with self.assertRaisesRegex(RuntimeError, "interrupt"):
            await self.run_archive(upper=101)
        self.assertEqual(archive.status(self.root)["processed"], 100)
        last = self.download.call_args
        self.download.reset_mock()
        self.download.side_effect = [listing()]
        await self.run_archive()
        self.assertEqual(self.download.call_args_list, [last])
        self.assertEqual(archive.status(self.root)["processed"], 101)

    async def test_no_space_lock_and_stalled_listing(self):
        self.assertEqual(archive.status(self.root)["state"], "not-started")
        with archive.writer(self.root), self.assertRaisesRegex(RuntimeError, "already running"):
            await self.run_archive()
        with self.assertRaisesRegex(RuntimeError, "reserve"):
            await archive.archive(self.root, reserve_gib=10**8)
        self.download.assert_not_called()
        self.download.side_effect = [listing(item(1), more=True)] * 2
        with self.assertRaisesRegex(ValueError, "stalled"):
            await self.run_archive(upper=1)
        self.assertEqual(archive.status(self.root)["processed"], 0)

    async def test_bad_response_does_not_skip_map_or_replace_corrupt_cache(self):
        self.download.side_effect = [listing(item(1)), b"proxy error"]
        with self.assertRaisesRegex(ValueError, "Expected a GBX"):
            await self.run_archive(upper=1)
        self.assertEqual(archive.status(self.root)["processed"], 0)
        path = self.root / "files" / "1.Map.Gbx"
        path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "Invalid cached GBX"):
            await self.run_archive()
        self.assertEqual(path.read_bytes(), b"bad")
        self.assertEqual(archive.status(self.root)["processed"], 0)

    async def test_two_caches_share_request_starts_retries_and_server_backoff(self):
        search = self.root / "search"
        first = archive.ArchiveExchange(self.root, 0)
        second = archive.ArchiveExchange(search, 0, rate_limit_dir=self.root)
        starts = []

        def download(endpoint):
            starts.append(self.now)
            if len(starts) == 1:
                raise error(endpoint, 503, {"Retry-After": "7"})
            return b"GBXrecord"

        self.download.side_effect = download
        await asyncio.gather(first.map(1), second.replay(2))
        self.assertEqual(starts, [100, 107, 109])
        self.assertEqual(float((self.root / "next-request").read_text()), 111)
        self.assertFalse((search / "next-request").exists())
        with patch.object(archive.fcntl, "flock", side_effect=AssertionError("cached hit")):
            self.assertEqual(await second.replay(2), search / "files/2.Replay.Gbx")
        self.assertEqual(self.now, 109)
        self.assertEqual(float((self.root / "next-request").read_text()), 111)
        self.download.side_effect = [
            TimeoutError(), TimeoutError(), error("map", 429, {"Retry-After": "60"}),
        ]
        with self.assertRaises(HTTPError):
            await first.map(3)
        before = self.now
        self.download.side_effect = [listing()]
        await second._get("records.json", "api/replays?mapid=3")
        self.assertEqual(self.now - before, 60)

    async def test_archive_observes_another_process_deadline_after_lock(self):
        clock = self.root / "clock"
        clock.mkdir()
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            """
from pathlib import Path
import fcntl, sys
root = Path(sys.argv[1])
with (root / 'next-request.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    print('ready', flush=True)
    input()
    (root / 'next-request').write_text('123')
""",
            str(clock),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            self.assertEqual(await asyncio.wait_for(child.stdout.readline(), 5), b"ready\n")
            attempted = asyncio.Event()
            loop = asyncio.get_running_loop()
            flock = archive.fcntl.flock

            def lock(handle, flags):
                if handle.name.endswith("next-request.lock"):
                    loop.call_soon_threadsafe(attempted.set)
                return flock(handle, flags)

            self.download.side_effect = [listing()]
            with patch.object(archive.fcntl, "flock", side_effect=lock):
                run = asyncio.create_task(self.run_archive(upper=1, rate_limit_dir=clock))
                await asyncio.wait_for(attempted.wait(), 5)
                self.download.assert_not_called()
                child.stdin.write(b"release\n")
                await asyncio.wait_for(run, 5)
            self.assertEqual(self.now, 123)
            self.assertEqual(float((clock / "next-request").read_text()), 125)
        finally:
            child.stdin.close()
            await child.wait()

    async def test_invalid_listing_pauses_then_refetches_only_failed_page(self):
        self.download.side_effect = [
            listing(), listing({"MapId": 1}), listing({"MapId": 1}),
            listing(dict(item(1), ReplayCount=1)), b"GBXmap",
            listing({"ReplayId": 3}), listing(replay(3)), b"GBXreplay",
        ]
        for reason, filename in [
            ("no maps", "newest"),
            ("Unexpected map listing", "maps-0"),
            ("Missing file availability", "records-1"),
        ]:
            with self.assertRaisesRegex(ValueError, reason):
                await self.run_archive()
            self.assertFalse((self.root / f"files/{filename}.json").exists())
            self.assertTrue((self.root / f"files/{filename}.invalid").exists())
            self.assertEqual(archive.status(self.root).get("processed", 0), 0)
        await self.run_archive()
        self.assertEqual(archive.status(self.root)["replays"], 1)
        self.assertEqual(self.download.call_count, 8)
