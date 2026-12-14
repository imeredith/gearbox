import contextlib
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tmtasengine import inventory
from tmtasengine.benchmark import error_kind
from tmtasengine.reference import sha256

CRASH = "Server exited with -11: private diagnostics"


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("launched")))
        self.server = self.root / "server"
        self.server.write_bytes(b"server")
        self.digest = sha256(self.server)
        self.files = self.root / "files"
        self.files.mkdir()
        self.logs = []

    def replay(self, rid, uid="map", ms=20, car="CarSport", salt="", folder=None):
        path = (folder or self.files) / f"{rid}.Replay.Gbx"
        path.write_bytes(
            f'GBX<header><map uid="{uid}"/><playermodel id="{car}"/>'
            f'<times best="{ms}"/></header>{salt or rid}'.encode()
        )
        return sha256(path)

    def verdict(self, **changes):
        return {
            "mapUid": "map", "declaredMs": 20, "timeMs": 20, "checkpoints": 1, "respawns": 0,
            "status": "valid", "serverSha256": self.digest, **changes,
        }

    def row(self, rid, sha, server=None, **changes):
        return {"replayId": rid, "mapId": 5, "mapUid": "map", "declaredMs": 20,
                "replaySha256": sha, "server": server or self.verdict(), **changes}

    def jsonl(self, name, rows, tail=""):
        path = self.root / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows) + tail)
        return path

    def sample(self, *rids, ms=20, name="sample.jsonl", files=None):
        manifest = self.jsonl(name, [{
            "mapId": 5, "mapUid": "map",
            "replays": [{"replayId": r, "declaredMs": ms} for r in rids],
        }])
        return "--sample", manifest, files or self.files

    def run_tool(self, *args, output="out", server=("--server",)):
        out = self.root / output
        command = [*server, *([self.server] if server == ("--server",) else []),
                   *args, "--output", out]
        with contextlib.redirect_stdout(io.StringIO()):
            inventory.main(list(map(str, command)))
        self.summary = json.loads((out / "summary.json").read_text())
        self.out = out

        def read(name):
            return [json.loads(line) for line in (out / name).read_text().splitlines()]

        self.union, self.unresolved = read("reference.jsonl"), read("unresolved.jsonl")
        self.rows = {r["replaySha256"]: r for r in read("inventory.jsonl")}
        return self.rows

    def fails(self, message, *args, **kwargs):
        error = io.StringIO()
        with contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as caught:
            self.run_tool(*args, **kwargs)
        self.assertNotEqual(caught.exception.code, 0)
        self.assertIn(message, error.getvalue())
        self.assertFalse((self.root / "out").exists())

    def test_union_keeps_reference_and_lists_unresolved_for_benchmark(self):
        pinned, known, new = (self.replay(i) for i in (3, 1, 2))
        reference = self.jsonl("ref.jsonl", [self.row(3, pinned, note="kept")])
        # An unfinished final line belongs to a live writer.
        log = self.jsonl("log.jsonl", [self.row(1, known)], tail='{"replayId":2,')
        rows = self.run_tool(
            "--reference", reference, *self.sample(1, 2, 3), "--results", log
        )
        self.assertEqual(self.union, [self.row(3, pinned, note="kept"), self.row(1, known)])
        self.assertEqual([rows[s]["disposition"] for s in (pinned, known, new)],
                         ["reference", "added", "unresolved"])
        self.assertEqual(self.unresolved, [
            {"mapId": 5, "mapUid": "map", "replays": [{"replayId": 2, "declaredMs": 20}]}
        ])
        self.assertEqual(sha256(self.out / "replays/2.Replay.Gbx"), new)
        for name in ("inventory", "reference", "unresolved"):
            self.assertEqual(self.summary["outputs"][f"{name}.jsonl"]["sha256"],
                             sha256(self.out / f"{name}.jsonl"))
            self.assertNotIn(str(self.root), (self.out / f"{name}.jsonl").read_text())
        self.assertNotIn(str(self.root), (self.out / "summary.json").read_text())
        # The outputs feed the next run.
        self.run_tool("--reference", self.out / "reference.jsonl", "--sample",
                      self.out / "unresolved.jsonl", self.out / "replays",
                      "--originals", self.out / "replays", output="next")
        self.assertEqual(self.summary["dispositions"], {"reference": 2, "unresolved": 1})

    def test_archive_uses_completed_maps_and_their_listings(self):
        archive = self.root / "archive"
        self.files = archive / "files"
        self.files.mkdir(parents=True)
        kept, unlisted = self.replay(1), self.replay(2)
        self.replay(9)  # Still downloading, not in the database.
        with contextlib.closing(sqlite3.connect(archive / "archive.sqlite3")) as db, db:
            db.execute("CREATE TABLE maps (map_id, uid, downloaded, replay_count, replay_ids)")
            db.execute("INSERT INTO maps VALUES (5, 'map', 1, 3, '[1, 2, 4]')")
        (self.files / "records-5.json").write_text(json.dumps({"More": False, "Results": [
            {"ReplayId": 1, "ReplayTime": 20, "HasFile": True, "Map": {"Type": 0}},
        ]}))
        rows = self.run_tool("--archive", archive)
        self.assertEqual(rows[kept]["disposition"], "unresolved")
        self.assertEqual(rows[unlisted]["issues"], ["unlisted"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.summary["missing"], [{"input": "archive-1", "replayId": 4}])

    def test_originals_use_cached_listings_or_other_inputs(self):
        listed, plain = self.replay(1), self.replay(2)
        (self.files / "maps-0.json").write_text('{"Results":[{"MapId":5,"MapUid":"map"}]}')
        (self.files / "records-5.json").write_text(
            '{"Results":[{"ReplayId":1,"ReplayTime":20,"HasFile":true}]}'
        )
        rows = self.run_tool("--originals", self.files)
        self.assertEqual(rows[listed]["disposition"], "unresolved")
        self.assertEqual(rows[plain]["issues"], ["unlisted"])
        rows = self.run_tool("--originals", self.files / "2.Replay.Gbx", *self.sample(2),
                             output="file")
        self.assertEqual(rows[plain]["inputs"], ["originals-1", "sample-1"])
        self.assertEqual(rows[plain]["disposition"], "unresolved")

    def test_identity_mismatches_are_excluded_even_with_a_valid_result(self):
        cases = {
            "map_uid": self.replay(1, uid="other"), "saved_time": self.replay(2, ms=30),
            "vehicle": self.replay(3, car="BayCar"), "server_identity": self.replay(4),
        }
        log = self.jsonl("log.jsonl", [
            self.row(rid, sha, self.verdict(**({"declaredMs": 21} if rid == 4 else {})))
            for rid, sha in enumerate(cases.values(), 1)
        ])
        rows = self.run_tool(*self.sample(1, 2, 3, 4), "--results", log)
        self.assertEqual({s: r["issues"] for s, r in rows.items()},
                         {sha: [issue] for issue, sha in cases.items()})
        self.assertEqual((self.union, self.unresolved), ([], []))
        self.assertEqual(list((self.out / "replays").iterdir()), [])

    def test_changed_server_time_is_a_control(self):
        sha = self.replay(1)
        changed = self.row(1, sha, self.verdict(timeMs=19))
        self.run_tool(*self.sample(1), "--results", self.jsonl("log.jsonl", [changed]))
        self.assertEqual(self.union, [changed])

    def test_server_errors_are_terminal_only_for_the_same_bytes_and_build(self):
        shas = [self.replay(i) for i in range(1, 7)]
        other = "f" * 64
        log = self.jsonl("log.jsonl", [
            self.row(1, shas[0], {"error": "server_error"}, serverSha256=self.digest),
            self.row(1, shas[0]),
            self.row(2, shas[1], {"error": CRASH}),
            self.row(3, shas[2], {"error": "server_error"}, serverSha256=other),
            self.row(4, shas[3], {"error": "transient"}, serverSha256=self.digest),
            self.row(5, shas[4], self.verdict(serverSha256=other)),
            self.row(6, other, {"error": "server_error"}, serverSha256=self.digest),
        ])
        rows = self.run_tool(*self.sample(*range(1, 7)), "--results", log)
        self.assertEqual(error_kind(CRASH, server=True), "server_error")
        self.assertEqual([rows[s]["issues"] for s in shas],
                         [["server_error"], ["unattributed_server_error"], [], [], [], []])
        self.assertEqual([r["replayId"] for r in self.unresolved[0]["replays"]], [3, 4, 5, 6])
        self.assertEqual(self.union, [])

    def test_replays_the_server_rejects_as_unreadable_are_not_retried(self):
        shas = [self.replay(i) for i in (1, 2, 3)]
        log = self.jsonl("log.jsonl", [
            self.row(1, shas[0], {"error": "replay_error"}, serverSha256=self.digest),
            self.row(2, shas[1], {"error": "replay_error"}),
            self.row(3, shas[2], {"error": "replay_error"}, serverSha256="f" * 64),
        ])
        rows = self.run_tool(*self.sample(1, 2, 3), "--results", log)
        self.assertEqual([rows[s]["issues"] for s in shas],
                         [["replay_error"], ["unattributed_replay_error"], []])
        self.assertEqual([r["replayId"] for r in self.unresolved[0]["replays"]], [3])

    def test_known_manifests_separate_new_files_by_outcome(self):
        shas = {i: self.replay(i, **kw) for i, kw in {
            1: {}, 2: {}, 3: {"salt": "same"}, 4: {}, 5: {}, 6: {"uid": "other"}, 7: {"ms": 30},
            8: {}, 9: {"salt": "same"}, 10: {},
        }.items()}
        pinned = self.jsonl("ref.jsonl", [self.row(10, shas[10])])
        known = self.jsonl("known.jsonl", [self.row(1, shas[1]), self.row(3, shas[3])])
        log = self.jsonl("log.jsonl", [
            self.row(1, shas[1]), self.row(2, shas[2]),
            self.row(4, shas[4], self.verdict(timeMs=19)),
            self.row(5, shas[5], self.verdict(status="dnf", timeMs=None)),
            self.row(6, shas[6]), self.row(7, shas[7]),
        ])
        args = ["--reference", pinned, *self.sample(*range(1, 11)), "--results", log]
        self.run_tool(*args, output="plain")
        self.assertFalse((self.out / "new.jsonl").exists())
        self.assertNotIn("newOutcomes", self.summary)
        self.run_tool(*args, "--known", known, output="known")

        def ids(name):
            return [json.loads(s)["replayId"] for s in (self.out / name).read_text().splitlines()]

        new = [json.loads(s) for s in (self.out / "new.jsonl").read_text().splitlines()]
        self.assertEqual({r["replayId"]: r["outcome"] for r in new}, {
            2: "valid", 4: "changed_time", 5: "dnf", 6: "excluded", 7: "excluded",
            8: "unresolved", 10: "valid",
        })  # 9 repeats known bytes under another ID.
        self.assertEqual((ids("new-valid.jsonl"), ids("new-unresolved.jsonl")), ([2, 10], [8]))
        self.fails("replaySha256", *args, "--known", self.jsonl("bad.jsonl", [{"replayId": 1}]),
                   output="bad")

    def test_duplicates_and_conflicts(self):
        same = self.replay(1, salt="same")
        self.replay(2, salt="same")
        variant = self.root / "variant"
        variant.mkdir()
        edits = {self.replay(3), self.replay(3, salt="edited", folder=variant)}
        relisted, disputed = self.replay(4), self.replay(5)
        log = self.jsonl("log.jsonl", [
            self.row(5, disputed), self.row(5, disputed, self.verdict(respawns=1)),
        ])
        rows = self.run_tool(
            *self.sample(1, 2, 3, 4, 5), *self.sample(4, ms=30, name="later.jsonl"),
            "--originals", variant, "--results", log,
        )
        self.assertEqual((rows[same]["replayId"], rows[same]["aliases"]), (1, [2]))
        self.assertEqual(rows[same]["disposition"], "unresolved")
        self.assertTrue(all(rows[s]["issues"] == ["conflicting_files"] for s in edits))
        self.assertEqual(rows[relisted]["issues"], ["conflicting_listing"])
        self.assertEqual(rows[disputed]["issues"], ["conflicting_verdicts"])

    def test_references_union_and_never_retry_pinned_rows(self):
        crash, mismatch, shared = self.replay(1), self.replay(2, uid="other"), self.replay(3)
        variant = self.root / "variant"
        variant.mkdir()
        edited = self.replay(3, salt="edited", folder=variant)
        first = [self.row(1, crash, {"error": CRASH}),
                 self.row(2, mismatch, self.verdict(mapUid="other"))]
        a = self.jsonl("a.jsonl", first)
        b = self.jsonl("b.jsonl", [first[1], self.row(3, shared)])
        rows = self.run_tool("--reference", a, "--reference", b, "--originals", self.files,
                             "--originals", variant)
        self.assertEqual(self.union, [*first, self.row(3, shared)])
        self.assertEqual(self.unresolved, [])
        self.assertEqual(rows[mismatch]["issues"], ["map_uid", "server_identity"])
        self.assertEqual(rows[edited]["disposition"], "excluded")
        self.assertEqual(sha256(self.out / "replays/3.Replay.Gbx"), shared)

    def test_rejects_unpinned_inputs(self):
        sha = self.replay(1)
        reference = self.jsonl("ref.jsonl", [self.row(1, sha)])
        originals = ("--originals", self.files)
        self.fails("Expected server", *originals, "--server-sha256", "0" * 64)
        self.fails("pinned server", "--reference", reference, *originals,
                   server=("--server-sha256", "0" * 64))
        changed = self.jsonl("changed.jsonl", [self.row(1, sha, self.verdict(respawns=1))])
        self.fails("conflicts", "--reference", reference, "--reference", changed, *originals)
        self.fails("outside", *originals, output="files/out")
        self.fails("invalid JSON", "--reference", self.jsonl("cut.jsonl", [], '{"a":'), *originals)
        self.replay(1, salt="replaced")
        self.fails("Missing original", "--reference", reference, *originals)


if __name__ == "__main__":
    unittest.main()
