import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from tmtasengine import refill
from tmtasengine.exchange import Exchange
from tmtasengine.sample import draw_order

SEED = 7


class RefillTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source"
        self.cache = Path(tmp.name) / "cache"
        self.source.mkdir()
        self.cache.mkdir()
        self.server = Path(tmp.name) / "TrackmaniaServer"
        self.server.write_bytes(b"server")
        self.server_hash = hashlib.sha256(b"server").hexdigest()
        self.page = {
            "More": False,
            "Results": [{"ReplayId": i, "ReplayTime": 1000 + i, "HasFile": True} for i in range(14)]
            + [{"ReplayId": 99, "ReplayTime": 1, "HasFile": False}],
        }
        self.ids = draw_order(self.page, SEED, 1)[1]
        self.client = AsyncMock(spec=Exchange)
        self.client.offline = False
        self.client.cache = self.cache
        self.client.replay.side_effect = self.download
        self.unavailable = set()
        self.content = {}
        # Differs, matches, DNF, rejected despite matching, differs
        self.edits = [{"timeMs": 5}, {}, {"timeMs": None, "status": "dnf"}]
        self.edits += [{"status": "invalid"}, {"timeMs": 6, "status": "invalid"}]
        self.write()

    def result(self, rid, **edit):
        return {
            "mapUid": "uid",
            "declaredMs": 1000 + rid,
            "serverSha256": self.server_hash,
            "status": "valid",
            "timeMs": 1000 + rid,
            **edit,
        }

    def write(self):
        item = {"mapId": 1, "mapUid": "uid", "available": 14, "unavailable": []}
        item["replays"] = [{"replayId": i, "declaredMs": 1000 + i} for i in self.ids[:5]]
        rows = []
        for rid, edit in zip(self.ids, self.edits):
            data = b"GBX%d" % rid
            (self.source / f"{rid}.Replay.Gbx").write_bytes(data)
            rows.append(
                {
                    "mapId": 1,
                    "replayId": rid,
                    "declaredMs": 1000 + rid,
                    "replaySha256": hashlib.sha256(data).hexdigest(),
                    "server": self.result(rid, **edit),
                }
            )
        (self.source / "sample.jsonl").write_text(json.dumps(item) + "\n")
        (self.source / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        (self.source / "records-1.json").write_text(json.dumps(self.page))

    async def download(self, rid):
        if rid in self.unavailable:
            raise FileNotFoundError
        path = self.cache / f"{rid}.Replay.Gbx"
        path.write_bytes(self.content.get(rid, b"GBX%d" % rid))
        return path

    async def run_refill(self, edits=()):
        edits = dict(edits)

        def run_server(server, path):
            rid = int(path.name.split(".")[0])
            return edits.get(rid) or self.result(rid)

        self.log = []
        with patch.object(refill, "run_server", side_effect=run_server):
            run = refill.run(self.source, self.client, self.server, SEED, self.log.append)
            return [item async for item in run]

    async def test_only_contradicted_finishes_are_replaced(self):
        before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        [item] = await self.run_refill()
        self.assertEqual(
            [r["replayId"] for r in item["replays"]], self.ids[1:4] + self.ids[5:7]
        )
        self.assertEqual(
            [(r["action"], r["outcome"], r["server"]["status"]) for r in self.log],
            [
                ("discard", "time_differs", "valid"),
                ("keep", "match", "valid"),
                ("keep", "dnf", "dnf"),
                ("keep", "match", "invalid"),
                ("discard", "time_differs", "invalid"),
                ("accept", "match", "valid"),
                ("accept", "match", "valid"),
            ],
        )
        self.assertEqual(self.client.replay.await_count, 2)
        self.assertEqual({p.name: p.read_bytes() for p in self.source.iterdir()}, before)
        self.assertEqual(
            {p.name for p in self.cache.iterdir()},
            {f"{r['replayId']}.Replay.Gbx" for r in item["replays"]},
        )

    async def test_replacements_need_accepted_matching_finish_and_identity(self):
        fresh = self.ids[5:]
        self.unavailable = {fresh[0]}
        self.content = {fresh[1]: b"GBX%d" % self.ids[0]}
        edits = {
            fresh[2]: self.result(fresh[2], timeMs=None, status="dnf"),
            fresh[3]: self.result(fresh[3], status="invalid"),
            fresh[4]: self.result(fresh[4], mapUid="other"),
            fresh[5]: self.result(fresh[5], timeMs=3),
            fresh[6]: self.result(fresh[6], declaredMs=3, timeMs=3),
            fresh[7]: {"error": "unsupported"},
        }
        [item] = await self.run_refill(edits)
        self.assertEqual(
            [(r["replayId"], r["action"], r["outcome"]) for r in self.log[5:]],
            [
                (fresh[0], "reject", "unavailable"),
                (fresh[1], "reject", "duplicate"),
                (fresh[2], "reject", "dnf"),
                (fresh[3], "reject", "match"),
                (fresh[4], "reject", "match"),
                (fresh[5], "reject", "time_differs"),
                (fresh[6], "reject", "match"),
                (fresh[7], "reject", "error"),
                (fresh[8], "accept", "match"),
            ],
        )
        self.assertEqual(
            [r["replayId"] for r in self.log if not r.get("identified", True)],
            [fresh[4], fresh[6], fresh[7]],
        )
        self.assertEqual([r["replayId"] for r in item["replays"]], self.ids[1:4] + [fresh[8]])
        self.assertEqual(item["unavailable"], [fresh[0]])

    async def test_no_discard_means_no_requests(self):
        self.edits = [{}, {"timeMs": None, "status": "dnf"}, {}, {}, {}]
        self.write()
        [item] = await self.run_refill()
        self.assertEqual([r["replayId"] for r in item["replays"]], self.ids[:5])
        self.client.replay.assert_not_called()

    async def test_originals_with_another_identity_are_kept_and_flagged(self):
        self.edits = [{"mapUid": "other"}, {"declaredMs": 3, "timeMs": 3}, {}, {}, {}]
        self.write()
        [item] = await self.run_refill()
        self.assertEqual(len(item["replays"]), 5)
        self.assertEqual([r["identified"] for r in self.log], [False, False, True, True, True])

    async def test_changed_inputs_are_refused(self):
        self.page["Results"].pop(0)
        (self.source / "records-1.json").write_text(json.dumps(self.page))
        with self.assertRaisesRegex(ValueError, "original draw"):
            await self.run_refill()
        self.write()
        self.server_hash = "other"
        self.write()
        with self.assertRaisesRegex(ValueError, "Unusable"):
            await self.run_refill()
        (self.source / f"{self.ids[0]}.Replay.Gbx").write_bytes(b"GBXchanged")
        self.server.write_bytes(b"new")
        self.server_hash = hashlib.sha256(b"new").hexdigest()
        lines = (self.source / "results.jsonl").read_text().replace("other", self.server_hash)
        (self.source / "results.jsonl").write_text(lines)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            await self.run_refill()
        (self.source / "results.jsonl").write_text("")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            await self.run_refill()


if __name__ == "__main__":
    unittest.main()
