import argparse
import json
import signal
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tmtasengine import archive_check as worker
from tmtasengine.benchmark import simulate


class ArchiveCheckTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.files = self.root / "files"
        self.files.mkdir()
        self.db = self.root / "archive.sqlite3"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE maps (map_id, uid, downloaded, replay_count, replay_ids)")
        self.args = argparse.Namespace(
            data_dir=self.root, results=self.root / "checks.jsonl", limit=None,
            packs=self.root, follow_until=None, seed_from=[],
        )
        for name in worker.TOOLS:
            path = self.root / name
            path.write_bytes(name.encode())
            setattr(self.args, name, path)
        self.valid = dict(
            mapUid="abc", declaredMs=123, timeMs=123, checkpoints=1, respawns=0,
            splits=[123], declaredSplits=[123], Login="SECRET",
        )
        self.server_result = dict(
            self.valid, status="valid", serverSha256=worker.reference.sha256(self.args.server)
        )
        self.server = self.enterContext(patch.object(
            worker.benchmark, "run_server", return_value=self.server_result
        ))
        self.sim = self.enterContext(patch.object(
            worker.benchmark, "simulate", return_value=self.valid
        ))

    def add(self, mid, rid):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO maps VALUES (?, 'abc', 1, 1, ?)", (mid, json.dumps([rid])))
        (self.files / f"{mid}.Map.Gbx").write_bytes(b'GBX<ident uid="abc" />')
        (self.files / f"{rid}.Replay.Gbx").write_bytes(f"GBX{rid}".encode())
        self.listing(str(mid), rid)

    def listing(self, name, rid, *, more=False, ms=123):
        page = {"More": more, "Results": [
            {"ReplayId": rid, "HasFile": True, "ReplayTime": ms, "User": {"Login": "SECRET"}}
        ]}
        (self.files / f"records-{name}.json").write_text(json.dumps(page))

    def rows(self):
        data = self.args.results.read_text()
        self.assertNotIn("SECRET", data)
        return list(map(json.loads, data.splitlines()))

    def test_read_only_paginated_selection_resume_limit_and_torn_record(self):
        self.add(7, 111)
        self.add(8, 222)
        self.listing("7", 110, more=True)
        self.listing("7&after=110", 111)
        before = self.db.read_bytes()
        self.args.limit = 1
        self.assertEqual(worker.run(self.args), 1)
        first, = self.rows()
        self.assertEqual(first["disposition"], "exact")
        self.assertEqual(first["candidateVerdict"], "exact")
        self.assertEqual(first["mapSha256"], worker.reference.sha256(self.files / "7.Map.Gbx"))
        self.assertEqual(first["baseline"]["splits"], [123])
        with self.args.results.open("ab") as out:
            out.write(b'{"mapId":')
        self.assertEqual(worker.run(self.args), 1)
        self.assertEqual(worker.run(self.args), 0)
        self.assertEqual([row["replayId"] for row in self.rows()], [111, 222])
        self.assertEqual(self.server.call_count, 2)
        self.assertEqual(self.sim.call_count, 4)
        self.assertEqual(before, self.db.read_bytes())
        self.args.baseline.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "executables"):
            worker.run(self.args)

    def seed(self):
        self.args.seed_from.append(self.args.results)
        self.args.results = self.root / f"new-{len(self.args.seed_from)}.jsonl"
        self.server.reset_mock()
        self.sim.reset_mock()

    def test_seed_live_log_rechecks_changed_candidate_and_reclassifies(self):
        self.add(7, 111)
        self.sim.return_value = dict(self.valid, respawns=1)
        worker.run(self.args)
        source = self.args.results
        original = source.read_bytes() + b'{"mapId":'
        source.write_bytes(original)
        self.seed()
        self.args.candidate.write_bytes(b"new")
        self.sim.return_value = self.valid
        self.assertEqual(worker.run(self.args), 1)
        self.assertEqual(worker.run(self.args), 0)
        self.assertEqual(source.read_bytes(), original)
        self.server.assert_not_called()
        self.sim.assert_called_once()
        self.assertEqual(self.sim.call_args.args[0], self.args.candidate)
        row, = self.rows()
        self.assertTrue(row["qualifies"])
        self.assertEqual(row["disposition"], "exact")
        self.assertEqual(row["candidateSha256"], worker.reference.sha256(self.args.candidate))
        self.args.baseline.write_bytes(b"new baseline")
        with self.assertRaisesRegex(ValueError, "executables"):
            worker.run(self.args)

    def test_seed_rejects_changed_identity_and_unverified_measurements(self):
        self.add(7, 111)
        worker.run(self.args)
        row, = self.rows()
        self.seed()
        for key in ("replaySha256", "mapSha256", "mapUid", "mapId", "replayId", "declaredMs"):
            with self.subTest(key=key):
                changed = dict(row, **{key: 999})
                self.args.seed_from[0].write_text(json.dumps(changed) + "\n")
                self.args.results = self.root / key
                worker.run(self.args)
                self.assertEqual(self.sim.call_count, 2)
                self.server.assert_called_once()
                self.sim.reset_mock()
                self.server.reset_mock()
        row["server"]["serverSha256"] = "wrong"
        row["baseline"]["mapUid"] = "wrong"
        row["candidate"]["Login"] = "SECRET"
        self.args.seed_from[0].write_text(json.dumps(row) + "\n")
        self.args.results = self.root / "clean"
        worker.run(self.args)
        self.server.assert_called_once()
        self.sim.assert_called_once()
        self.assertEqual(self.rows()[0]["disposition"], "exact")

    def test_seed_combines_tools_without_copying_verdicts(self):
        self.add(7, 111)
        worker.run(self.args)
        row, = self.rows()
        self.seed()
        other = self.root / "other.jsonl"
        self.args.seed_from.append(other)
        other.write_text(json.dumps(dict(
            row, baselineSha256="other", server={"error": "transient"},
            candidate=dict(row["candidate"], checkpoints=0),
        )) + "\n")
        worker.run(self.args)
        self.sim.assert_not_called()
        self.server.assert_not_called()
        result, = self.rows()
        self.assertTrue(result["regression"])
        self.assertEqual(result["disposition"], "mismatch")

    def test_seed_skipped_and_transient_results_run_again(self):
        self.add(1, 3)
        self.add(2, 4)
        unsupported = RuntimeError("unsupported session car BayCar")
        self.sim.side_effect = [unsupported, unsupported, TimeoutError(), self.valid]
        worker.run(self.args)
        self.seed()
        self.args.candidate.write_bytes(b"new")
        self.sim.side_effect = None
        worker.run(self.args)
        self.assertEqual(self.sim.call_count, 3)
        self.server.assert_called_once()
        self.assertEqual(self.rows()[1]["disposition"], "exact")

    def test_seed_crash_follows_only_server_and_replay_bytes(self):
        self.add(1, 242563)
        self.server.side_effect = [{"error": "Server exited with -11: SECRET"}]
        worker.run(self.args)
        self.seed()
        self.listing("1", 242563, ms=456)
        self.args.candidate.write_bytes(b"new")
        worker.run(self.args)
        self.server.assert_not_called()
        self.assertEqual(self.sim.call_count, 2)
        self.assertEqual(self.rows()[0]["disposition"], "server_error")
        self.seed()
        self.args.server.write_bytes(b"new server")
        self.server.side_effect = None
        self.server.return_value = dict(
            self.server_result, serverSha256=worker.reference.sha256(self.args.server)
        )
        worker.run(self.args)
        self.server.assert_called_once()

    def test_seed_alias_cannot_truncate_live_log(self):
        self.args.results.write_bytes(b'{"mapId":')
        alias = self.root / "alias"
        alias.hardlink_to(self.args.results)
        self.args.seed_from = [alias]
        with self.assertRaisesRegex(ValueError, "separate"):
            worker.run(self.args)
        self.assertEqual(alias.read_bytes(), b'{"mapId":')

    def test_shared_dnf_can_lose_a_matching_checkpoint_count(self):
        self.add(1, 3)
        dnf = dict(self.valid, timeMs=None, checkpoints=7)
        self.server.return_value = dict(self.server_result, status="dnf", timeMs=None, checkpoints=7)
        self.sim.side_effect = [dnf, dict(dnf, checkpoints=6)]
        self.assertEqual(worker.run(self.args), 1)
        row, = self.rows()
        self.assertTrue(row["regression"])
        self.assertFalse(row["qualifies"])
        self.assertEqual(row["disposition"], "dnf")

    def test_candidate_abort_loses_exact_replay_without_retry(self):
        self.add(1, 3)
        self.sim.side_effect = simulate
        exact = subprocess.CompletedProcess([], 0, stdout=json.dumps(self.valid))
        abort = subprocess.CompletedProcess([], -signal.SIGABRT, stderr=b"SECRET overflowed its stack")
        with patch.object(subprocess, "run", side_effect=[exact, abort]):
            self.assertEqual(worker.run(self.args), 1)
        row, = self.rows()
        self.assertEqual(row["baselineVerdict"], "exact")
        self.assertEqual(row["disposition"], "adapter_error")
        self.assertTrue(row["regression"])
        self.assertFalse(row["retry"])
        self.assertEqual(worker.run(self.args), 0)

    def test_transient_retry_only_reruns_failed_engine(self):
        self.add(1, 3)
        self.sim.side_effect = [self.valid, subprocess.TimeoutExpired("SECRET", 120), self.valid]
        self.assertEqual(worker.run(self.args), 1)
        self.assertEqual(worker.run(self.args), 1)
        self.assertEqual(worker.run(self.args), 0)
        first, second = self.rows()
        self.assertTrue(first["retry"])
        self.assertFalse(first["regression"])
        self.assertEqual(second["disposition"], "exact")
        self.assertEqual(self.server.call_count, 1)
        self.assertEqual(self.sim.call_count, 3)

    def test_unsupported_vehicle_skips_server_even_on_legacy_retry(self):
        self.add(1, 242563)
        self.add(2, 238882)
        hashes = {k + "Sha256": worker.reference.sha256(getattr(self.args, k)) for k in worker.TOOLS}
        previous = dict(
            hashes, replayId=242563, retry=True, disposition="transient",
            replaySha256=worker.reference.sha256(self.files / "242563.Replay.Gbx"),
            baseline={"error": "adapter_error"}, candidate={"error": "adapter_error"},
            server={"error": "transient"},
        )
        self.args.results.write_text(json.dumps(previous) + "\n")
        self.sim.side_effect = RuntimeError("Error: prepare world\n\nCaused by:\n    unsupported session car BayCar")
        self.assertEqual(worker.run(self.args), 2)
        self.assertEqual(worker.run(self.args), 0)
        self.server.assert_not_called()
        for row in self.rows()[1:]:
            self.assertEqual(row["disposition"], "unsupported_vehicle")
            self.assertEqual(row["server"], {"status": "skipped"})
            self.assertFalse(row["retry"] or row["regression"] or row["qualifies"])

    def test_official_car_error_still_runs_server_and_flags_regression(self):
        self.add(1, 3)
        self.sim.side_effect = [self.valid, RuntimeError("unsupported session car CarSnow")]
        self.assertEqual(worker.run(self.args), 1)
        self.server.assert_called_once()
        row, = self.rows()
        self.assertTrue(row["regression"])
        self.assertEqual(row["disposition"], "adapter_error")

    def test_one_vehicle_exclusion_cannot_prove_a_fix_but_losing_an_exact_run_is_a_regression(self):
        self.add(1, 3)
        self.add(2, 4)
        unsupported = RuntimeError("unsupported session car CanyonCar")
        self.sim.side_effect = [unsupported, self.valid, self.valid, unsupported]
        self.assertEqual(worker.run(self.args), 2)
        self.assertEqual(self.server.call_count, 2)
        rows = self.rows()
        self.assertEqual([row["regression"] for row in rows], [False, True])
        for row in rows:
            self.assertEqual(row["disposition"], "unsupported_vehicle")
            self.assertFalse(row["qualifies"])

    def test_server_crash_is_terminal_for_same_server_and_replay(self):
        self.add(1, 242563)
        self.add(2, 4)
        self.server.side_effect = [
            {"error": "Server exited with -11: SECRET"},
            {"error": "Server exited with -6: SECRET"},
            self.server_result,
        ]
        self.assertEqual(worker.run(self.args), 2)
        self.assertEqual(worker.run(self.args), 0)
        for row in self.rows():
            self.assertEqual(row["server"], {"error": "server_error"})
            self.assertEqual(row["disposition"], "server_error")
            self.assertFalse(row["retry"])
            self.assertFalse(row["qualifies"])
        self.assertEqual(self.server.call_count, 2)

        (self.files / "242563.Replay.Gbx").write_bytes(b"changed")
        self.assertEqual(worker.run(self.args), 1)
        self.assertEqual(self.rows()[-1]["disposition"], "exact")
        self.assertEqual(self.server.call_count, 3)

        self.args.server.write_bytes(b"another server")
        with self.assertRaisesRegex(ValueError, "executables"):
            worker.run(self.args)
        self.args.results = self.root / "another.jsonl"
        self.server.side_effect = None
        self.server.return_value = dict(
            self.server_result, serverSha256=worker.reference.sha256(self.args.server)
        )
        self.assertEqual(worker.run(self.args), 2)
        self.assertEqual(self.server.call_count, 5)

    def test_server_kill_still_retries(self):
        self.add(1, 3)
        self.server.side_effect = [{"error": "Server exited with -9: SECRET"}, self.server_result]
        self.assertEqual(worker.run(self.args), 1)
        self.assertEqual(worker.run(self.args), 1)
        first, second = self.rows()
        self.assertTrue(first["retry"])
        self.assertEqual(second["disposition"], "exact")
        self.assertEqual(self.sim.call_count, 2)

    def test_metadata_conflict_and_wrong_map_never_qualify(self):
        self.add(3, 4)
        self.add(5, 6)
        self.listing("3", 4, more=True)
        self.listing("3&after=4", 4, ms=456)
        (self.files / "5.Map.Gbx").write_bytes(b'GBX<ident uid="wrong" />')
        self.assertEqual(worker.run(self.args), 2)
        first, second = self.rows()
        self.assertEqual(first["disposition"], "metadata_error")
        self.assertEqual(second["disposition"], "identity")
        self.server.assert_not_called()
        self.sim.assert_not_called()

    def test_distinct_outcomes_and_regression(self):
        for mid in range(1, 10):
            self.add(mid, mid + 10)
        invalid = dict(self.server_result, status="invalid")
        dnf = dict(self.server_result, status="dnf", timeMs=None, respawns=None)
        self.server.side_effect = [
            dnf, invalid, dict(self.server_result, timeMs=122), *[self.server_result] * 6,
        ]
        bad = dict(self.valid, timeMs=120)
        self.sim.side_effect = [
            self.valid, dict(self.valid, timeMs=None),
            self.valid, self.valid, self.valid, self.valid,
            self.valid, bad, bad, self.valid,
            RuntimeError("ambiguous driver SECRET"), self.valid,
            self.valid, dict(self.valid, declaredMs=122),
            RuntimeError("unsupported surface SECRET"), self.valid,
            self.valid, RuntimeError("unsupported surface SECRET"),
        ]
        self.assertEqual(worker.run(self.args), 9)
        rows = self.rows()
        self.assertEqual([r["disposition"] for r in rows], [
            "dnf", "rejected", "server_time_mismatch", "mismatch", "exact",
            "replay_error", "identity", "adapter_error", "adapter_error",
        ])
        self.assertEqual(rows[0]["candidateVerdict"], "neither_finished")
        self.assertEqual([r["mapId"] for r in rows if r["qualifies"]], [5, 8])
        self.assertEqual([r["mapId"] for r in rows if r["regression"]], [4, 7, 9])

    def test_follow_reads_new_lower_ids_without_holding_database(self):
        self.add(9, 99)
        self.args.follow_until = 40
        with patch.object(worker, "time") as clock:
            now = 0

            def wait(seconds):
                nonlocal now
                now += seconds
                if now == 30:
                    self.add(1, 11)

            clock.time.side_effect = lambda: now
            clock.sleep.side_effect = wait
            self.assertEqual(worker.run(self.args), 2)
            self.assertEqual(now, 40)
        self.assertEqual([r["mapId"] for r in self.rows()], [9, 1])
        self.assertEqual(worker.utc_timestamp("1970-01-01T00:00:10Z"), 10)
        with self.assertRaises(argparse.ArgumentTypeError):
            worker.utc_timestamp("2026-12-15T07:15:00")

    def test_results_cannot_overwrite_archive(self):
        self.args.results = self.db
        with self.assertRaisesRegex(ValueError, "separate"):
            worker.run(self.args)
