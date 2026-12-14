import io
import json
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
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

    def grow(self):
        """Save a run of the first reference, then put a new replay ahead of the known ones."""
        self.simulate.return_value = self.result
        self.run_check()
        seed = self.root / "seed.jsonl"
        self.output.rename(seed)
        path = self.root / "3.Replay.Gbx"
        path.write_bytes(b"GBX-3")
        self.rows.insert(0, dict(self.rows[0], replayId=3, replaySha256=reference.sha256(path)))
        self.save_reference()
        self.simulate.reset_mock()
        return seed, list(map(json.loads, seed.read_text().splitlines()))

    def save_reference(self):
        self.reference.write_text("".join(json.dumps(r) + "\n" for r in self.rows))

    def seeded(self, *logs, **options):
        """Run with seed logs, given as paths or rows. Return the replay IDs that ran."""
        paths = []
        for i, log in enumerate(logs):
            if not isinstance(log, Path):
                path = self.root / f"seed{i}.jsonl"
                path.write_text("".join(json.dumps(r) + "\n" for r in log))
                log = path
            paths.append(log)
        self.simulate.reset_mock()
        with redirect_stderr(io.StringIO()):
            qualify.qualify(
                self.reference, self.root, self.output, self.sim, self.root,
                seed_from=paths, **options,
            )
        return [int(call.args[2].name.split(".")[0]) for call in self.simulate.call_args_list]

    def test_seeds_leave_only_new_replays_and_match_a_full_run(self):
        seed, rows = self.grow()
        self.run_check()
        full = self.output.read_bytes()
        self.assertEqual(self.seeded(seed), [3])
        self.assertEqual(self.output.read_bytes(), full)
        # Partial and overlapping logs add up. IDs outside the reference are ignored.
        self.assertEqual(self.seeded(rows[:1]), [3, 1])
        self.assertEqual(self.seeded(rows[:1], rows + [dict(rows[0], id=9, replaySha256="a" * 64)]), [3])
        self.assertEqual(self.output.read_bytes(), full)
        self.assertEqual(self.seeded(self.output.rename(self.root / "all.jsonl")), [])
        self.assertEqual(self.output.read_bytes(), full)

    def test_changed_bytes_and_passing_errors_run_again(self):
        _, rows = self.grow()
        for error, ran in (
            ("transient", [3, 2]), ("adapter_error", [3, 2]), ("identity", [3]), ("replay_error", [3]),
            ("unsupported_vehicle", [3]),
        ):
            with self.subTest(error):
                self.assertEqual(self.seeded([dict(rows[0], data={"error": error}), rows[1]]), ran)
        path = self.root / "1.Replay.Gbx"
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.seeded(rows)
        self.rows[2]["replaySha256"] = reference.sha256(path)
        self.save_reference()
        self.assertEqual(self.seeded(rows), [3, 1])
        last = json.loads(self.output.read_text().splitlines()[-1])
        self.assertEqual(last["replaySha256"], reference.sha256(path))

    def test_doubtful_seed_stops_before_running_and_keeps_output(self):
        seed, rows = self.grow()
        self.output.write_bytes(b"prior")
        first, second = rows
        cut = self.root / "cut.jsonl"
        cut.write_text(seed.read_text()[:-20])
        unhashed = {k: v for k, v in second.items() if k != "replaySha256"}
        for message, logs in {
            "incomplete JSONL": [cut],
            "no rows": [[]],
            "repeated": [[first, second, second]],
            "used another adapter": [[first, dict(second, simSha256="f" * 64)]],
            "both hashes": [[first, unhashed]],
            "is not a qualification": [[first, dict(second, replaySha256=None)]],
            "different map": [[first, dict(second, map=6)]],
            "conflicts with another": [rows, [dict(first, data=dict(self.result, timeMs=19))]],
            "missing or malformed timeMs": [[dict(first, data=dict(self.result, timeMs="20"))]],
            "unknown error": [[dict(first, data={"error": "Gearbox exit 1"})]],
            "missing data": [[dict(first, data=None)]],
        }.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                self.seeded(*logs)
            self.simulate.assert_not_called()
        with self.assertRaisesRegex(ValueError, "separate from the seed"):
            self.seeded(self.output)
        self.assertEqual(self.output.read_bytes(), b"prior")

    def test_command_passes_seed_logs(self):
        seed, _ = self.grow()
        argv = ["qualify", "--reference", self.reference, "--output", self.output, "--sim", self.sim,
                "--packs", self.root, "--seed-from", seed, "--seed-from", seed]
        with patch.object(sys, "argv", list(map(str, argv))), redirect_stderr(io.StringIO()) as err:
            qualify.main()
        self.assertEqual(err.getvalue(), "Reusing 2 of 3 results\n")
        self.assertEqual(self.simulate.call_count, 1)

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
