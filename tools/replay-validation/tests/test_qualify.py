import json
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tmtasengine import pr_summary, qualify, reference
from tmtasengine.benchmark import simulate


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sim = self.root / "sim"
        self.sim.write_bytes(b"adapter")
        self.sim.chmod(0o700)
        self.reference = self.root / "server.jsonl"
        self.output = self.root / "output.jsonl"
        self.result = dict(mapUid="map", declaredMs=20, timeMs=20, checkpoints=1, respawns=0)
        self.rows = []
        for rid in (2, 1):
            path = self.root / f"{rid}.Replay.Gbx"
            path.write_bytes(f"GBX-{rid}".encode())
            self.rows.append(dict(
                mapId=5, replayId=rid, mapUid="map", declaredMs=20,
                replaySha256=reference.sha256(path),
                server=dict(self.result, status="valid", serverSha256="e" * 64),
            ))
        self.reference.write_text("".join(json.dumps(r) + "\n" for r in self.rows))
        self.simulate = self.enterContext(patch.object(qualify.benchmark, "simulate"))

    def run_check(self):
        qualify.qualify(self.reference, self.root, self.output, self.sim, self.root)

    def test_output_matches_pr_summary_and_preserves_adapter_errors(self):
        self.simulate.side_effect = [RuntimeError("private"), self.result, self.result, self.result]
        self.run_check()
        self.assertNotIn("private", self.output.read_text())
        before = list(map(json.loads, self.output.read_text().splitlines()))
        self.run_check()
        after = list(map(json.loads, self.output.read_text().splitlines()))
        self.assertEqual([row["id"] for row in after], [2, 1])
        self.assertEqual(after[0]["simSha256"], reference.sha256(self.sim))
        summary = pr_summary.compare(self.rows, before, after)
        self.assertEqual([r["id"] for r in summary if r["qualifies"]], [2])

    def test_abort_records_replay_error_and_continues(self):
        self.simulate.side_effect = simulate
        exact = subprocess.CompletedProcess([], 0, stdout=json.dumps(self.result))
        for diagnostic in (b"memory allocation failed", b""):
            abort = subprocess.CompletedProcess([], -signal.SIGABRT, stderr=diagnostic)
            with self.subTest(stderr=diagnostic), patch.object(
                subprocess, "run", side_effect=[abort, exact]
            ):
                self.run_check()
                failed, passed = map(json.loads, self.output.read_text().splitlines())
                self.assertEqual(failed["id"], 2)
                self.assertEqual(failed["data"], {"error": "adapter_error"})
                self.assertEqual(passed["data"], self.result)

    def test_unofficial_vehicle_is_no_proof_but_cannot_hide_a_lost_exact_run(self):
        unsupported = RuntimeError("Error: prepare world\n\nCaused by:\n    unsupported session car LagoonCar")
        self.simulate.side_effect = [unsupported, self.result, self.result, unsupported]
        self.run_check()
        before = list(map(json.loads, self.output.read_text().splitlines()))
        self.assertEqual(before[0]["data"], {"error": "unsupported_vehicle"})
        self.run_check()
        after = list(map(json.loads, self.output.read_text().splitlines()))
        report = pr_summary.compare(self.rows, before, after)
        fixed, lost = sorted(report, key=lambda item: -item["id"])
        self.assertFalse(fixed["qualifies"] or fixed["regression"])
        self.assertEqual(fixed["reason"], "Out-of-scope vehicle")
        self.assertEqual((lost["qualifies"], lost["regression"]), (False, True))
        text = pr_summary.render(report)
        self.assertIn("Out-of-scope vehicle replay IDs excluded from comparison\n\n2\n", text)
        self.assertIn("Regressions: **1** (1)", text)
        self.assertIn("exact → out-of-scope vehicle", text)
        self.assertIn("Exact matches with the server: 1 → 0", text)
        self.assertNotIn("LagoonCar", text)

    def test_baseline_exclusions_survive_redaction(self):
        self.simulate.side_effect = [
            RuntimeError("ambiguous driver PRIVATE"), RuntimeError("map UID mismatch PRIVATE"),
            self.result, self.result,
        ]
        self.run_check()
        before = list(map(json.loads, self.output.read_text().splitlines()))
        self.assertEqual([r["data"]["error"] for r in before], ["replay_error", "identity"])
        self.run_check()
        after = list(map(json.loads, self.output.read_text().splitlines()))
        self.assertFalse(any(r["qualifies"] for r in pr_summary.compare(self.rows, before, after)))

    def test_changed_replay_and_timeout_preserve_previous_output(self):
        self.output.write_bytes(b"prior")
        self.simulate.side_effect = subprocess.TimeoutExpired("example", 120)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_check()
        self.simulate.reset_mock()
        (self.root / "1.Replay.Gbx").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.run_check()
        self.simulate.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b"prior")

    def test_offline_build_uses_available_map_and_playback_apis(self):
        for package in ("gbx", "run", "packs"):
            folder = self.root / "packages" / package
            (folder / "src").mkdir(parents=True)
            (folder / "Cargo.toml").touch()
        gbx = self.root / "packages/gbx/src/replay.rs"
        run = self.root / "packages/run/src/record.rs"
        gbx.touch()
        run.touch()
        original = (qualify.SIM / "src/main.rs").read_text()
        manifest, legacy = qualify.adapter_source(self.root)
        self.assertIn("Map::parse(", legacy)
        self.assertIn("record.open(&map, &packs)", legacy)
        self.assertIn("replay.embedded_map()", original)
        self.assertIn("record.open_for_validation(", original)
        self.assertNotIn("https://", manifest)
        gbx.write_text("pub fn embedded_map(&self)")
        _, middle = qualify.adapter_source(self.root)
        self.assertIn("replay.embedded_map()", middle)
        self.assertIn("record.open(&map, &packs)", middle)
        run.write_text("pub fn open_for_validation(&self)")
        with (
            patch.object(qualify.benchmark, "ROOT", self.root),
            patch.object(qualify.subprocess, "run") as cargo,
        ):
            sim = qualify.build(self.root)
        self.assertIn("--offline", cargo.call_args.args[0])
        generated = (sim.parents[2] / "src/main.rs").read_text()
        self.assertIn("record.open_for_validation(&map, &packs)", generated)
        self.assertIn("ambiguous driver", generated)
        self.assertEqual(generated, original)
        self.assertEqual((qualify.SIM / "src/main.rs").read_text(), original)
