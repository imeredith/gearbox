import fcntl
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.map_load import report, snapshot


class MapLoadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.files = Path(tmp.name)
        self.data = b'<ident uid="A"/><desc type="Race" maptype="TrackMania\\TM_Royal"/>'
        self.track = self.files / "1.Map.Gbx"
        self.track.write_bytes(self.data)

    def test_inventory_without_replays(self):
        (self.files / "2.Map.Gbx").write_bytes(self.data)
        (self.files / "3.Map.Gbx").write_bytes(self.data + b"revision")
        (self.files / "4.Map.Gbx").write_bytes(b'<ident uid="B"/>')
        (self.files / "5.Map.Gbx").write_bytes(b'<ident uid="C"/>')
        log = [json.dumps(dict(mapId=4, mapUid="C", server={"error": "exit -11"}))]
        rows = list(snapshot.inventory(self.files, log))
        self.assertEqual([r["skip"] for r in rows],
                         [None, "duplicate", None, "server_error", "server_error"])
        self.assertEqual(rows[1]["duplicateOf"], 1)
        self.assertEqual(rows[0]["mode"], "TrackMania\\TM_Royal")

    def test_bundled_crash_exclusions(self):
        exclusions = Path(snapshot.__file__).with_name("exclusions.jsonl")
        for mid in (348540, 350635, 352730):
            (self.files / f"{mid}.Map.Gbx").write_bytes(self.data)
        with exclusions.open() as log:
            rows = list(snapshot.inventory(self.files, log))
        self.assertEqual([row["skip"] for row in rows], [None] + ["server_error"] * 3)

    def test_starting_model_scope(self):
        for i, model in enumerate(("", "CarSport", "CarSnow", "CarRally", "CarDesert",
                                   "BayCar", "IslandCar", "Custom"), 1):
            header = f'<playermodel id="{model}"/><dep file="CarSwitch"/>'
            (self.files / f"{i}.Map.Gbx").write_bytes(header.encode())
        rows = list(snapshot.inventory(self.files, []))
        self.assertEqual([r["mapId"] for r in rows if not r["skip"]], [1, 2, 3, 4, 5])
        self.assertEqual([r["playerModel"] for r in rows if r["skip"] == "unofficial_car"],
                         ["BayCar", "IslandCar", "Custom"])

    def test_repeat_failure_links_only_matching_replay_headers(self):
        (self.files / "7.Replay.Gbx").write_bytes(b'<map uid="A"/>')
        (self.files / "8.Replay.Gbx").write_bytes(b'<map uid="B"/>')
        rows = list(report.results(snapshot.inventory(self.files, []), ["\tmap\tbad data"]))
        with patch.object(report, "load", return_value=rows) as retry:
            result, = report.report(rows, "probe", "packs", [self.files])
            retry.assert_called_once()
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["relatedReplayIds"], [7])
        with patch.object(report, "load", return_value=[dict(rows[0], stage="ok", error="")]):
            with self.assertRaisesRegex(RuntimeError, "Inconsistent"):
                list(report.report(rows, "probe", "packs", []))

    def test_reject_changed_or_misaligned_inputs(self):
        rows = list(snapshot.inventory(self.files, []))
        for output in ([], ["A\tok\t"] * 2, ["B\tok\tbad"], ["B\tuid_mismatch\tbad"]):
            with self.assertRaises(ValueError):
                list(report.results(rows, output))
        loaded = list(report.results(rows, ["A\tok\t"]))
        self.track.write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError, "Changed map"):
            list(report.report(loaded, "probe", "packs", []))

    def test_full_scan_isolates_dispute_and_requires_identical_retry(self):
        (self.files / "7.Replay.Gbx").write_bytes(b'<map uid="A"/>')
        (self.files / "8.Replay.Gbx").write_bytes(b'<map uid="B"/>')
        rows = list(snapshot.inventory(self.files, []))
        loaded = list(report.results(rows, ["B\tprepare\tbad data"]))
        with patch.object(report, "load", return_value=loaded):
            row, = report.report(loaded, "probe", "packs", [self.files])
        self.assertEqual((row["stage"], row["probeStage"], row["error"]),
                         ("uid_mismatch", "prepare", "bad data"))
        self.assertEqual((row["mapUid"], row["parsedUid"]), ("A", "B"))
        self.assertEqual(row["relatedReplayIds"], [])
        for line in ("B\topen\tbad data", "C\tprepare\tbad data", "A\tok\t"):
            with patch.object(report, "load", return_value=list(report.results(rows, [line]))):
                with self.assertRaisesRegex(RuntimeError, "Inconsistent"):
                    list(report.report(loaded, "probe", "packs", []))

    @patch.object(report, "load")
    def test_incremental_isolates_uid_conflict_from_success_and_failure(self, load):
        probe = self.files / "probe"
        probe.write_bytes(b"probe")
        for mid in (2, 3):
            (self.files / f"{mid}.Map.Gbx").write_bytes(self.data + bytes([mid]))
        lines = {1: "B\tok\t", 2: "A\tprepare\tbad data", 3: "A\tok\t"}
        load.side_effect = lambda rows, *_: list(report.results(
            rows, [lines[r["mapId"]] for r in rows]))
        first = self.run_incremental()
        self.assertEqual([r["stage"] for r in first], ["uid_mismatch", "prepare", "ok"])
        self.assertEqual((first[0]["attempts"], first[0]["probeStage"]), (2, "ok"))
        seed = self.files / "seed"
        seed.write_text(json.dumps(dict(first[0], stage="ok", attempts=1)))
        again = self.run_incremental("--seed", str(seed))
        self.assertEqual(again[0], first[0])
        self.assertTrue(all(r["reused"] for r in again[1:]))
        db = sqlite3.connect(self.files / "cache.db")
        self.addCleanup(db.close)
        with db:
            db.execute("INSERT INTO checked VALUES (?, ?, 'B', 'ok', '')",
                       (report.digest(probe), first[0]["sha256"]))
        self.assertEqual(self.run_incremental(), again)
        self.assertEqual(db.execute("SELECT count(*) FROM checked").fetchone(), (2,))

    def run_incremental(self, *options):
        inventory = self.files / "inventory"
        inventory.write_text("".join(json.dumps(r) + "\n"
                                     for r in snapshot.inventory(self.files, [])))
        args = ["report", "--cache", str(self.files / "cache.db"), str(inventory),
                str(self.files / "probe"), "packs", str(self.files), *options]
        with patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO) as stdout:
            report.main()
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def write_probe(self, body):
        probe = self.files / "probe"
        probe.write_text("#!/bin/sh\nulimit -c 0\n" + body)
        probe.chmod(0o755)
        return probe

    def test_incremental_caches_confirmed_abort_and_continues(self):
        for mid in (2, 3):
            (self.files / f"{mid}.Map.Gbx").write_bytes(self.data + bytes([mid]))
        calls = self.files / "calls"
        self.write_probe(r"""
while read -r path; do
    echo "$path" >> "$(dirname "$0")/calls"
    case "$path" in
        */2.Map.Gbx) kill -ABRT $$ ;;
        *) printf 'A\tok\t\n' ;;
    esac
done
""")
        rows = self.run_incremental()
        self.assertEqual([r["stage"] for r in rows], ["ok", "abort", "ok"])
        self.assertEqual((rows[1]["error"], rows[1]["attempts"]), ("SIGABRT", 2))
        self.assertIsNone(rows[1]["parsedUid"])
        before = calls.read_text().splitlines()
        self.assertEqual(before.count(str(self.track)), 1)
        self.assertEqual(before.count(str(self.files / "2.Map.Gbx")), 2)
        new = self.files / "4.Map.Gbx"
        new.write_bytes(self.data + b"new")
        again = self.run_incremental()
        self.assertEqual(again[:3], [dict(row, reused=True) for row in rows])
        self.assertEqual(again[3]["stage"], "ok")
        self.assertEqual(calls.read_text().splitlines(), before + [str(new)])

    def test_full_report_recovers_buffered_results_and_multiple_aborts(self):
        for mid in (2, 3, 4, 5):
            (self.files / f"{mid}.Map.Gbx").write_bytes(self.data + bytes([mid]))
        probe = self.write_probe(r"""
count=0
while read -r path; do
    case "$path" in
        */2.Map.Gbx|*/4.Map.Gbx) kill -ABRT $$ ;;
        *) count=$((count + 1)) ;;
    esac
done
while [ "$count" -gt 0 ]; do
    printf 'A\tok\t\n'
    count=$((count - 1))
done
""")
        maps = list(snapshot.inventory(self.files, []))
        loaded = report.load(maps, probe, self.files)
        rows = list(report.report(loaded, probe, self.files, []))
        self.assertEqual([r["mapId"] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual([r["stage"] for r in rows], ["ok", "abort", "ok", "abort", "ok"])

    def test_loader_startup_errors_and_interruptions_are_fatal(self):
        for body in ("exit 1", "kill -ABRT $$", "read -r path && kill -TERM $$",
                     r"read -r path; printf 'A\tok\t\n'; kill -ABRT $$"):
            with self.subTest(body=body):
                self.write_probe(body)
                with self.assertRaises(subprocess.CalledProcessError):
                    self.run_incremental()
        db = sqlite3.connect(self.files / "cache.db")
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT count(*) FROM checked").fetchone(), (0,))

    def test_unconfirmed_abort_never_seeds_cache(self):
        self.write_probe(r"""
while read -r path; do
    if mkdir "$(dirname "$0")/once" 2>/dev/null; then kill -ABRT $$; fi
    printf 'A\tok\t\n'
done
""")
        with self.assertRaisesRegex(RuntimeError, "Inconsistent"):
            self.run_incremental()
        row, = self.run_incremental()
        self.assertEqual((row["stage"], row["reused"]), ("ok", False))

    @patch.object(report, "load")
    def test_incremental_rebinds_ids_and_rechecks_content_and_loader(self, load):
        probe = self.files / "probe"
        probe.write_bytes(b"v1")
        load.side_effect = lambda rows, *_: list(report.results(rows, ["A\tok\t"]))
        (self.files / "temp.Map.Gbx").write_bytes(b"partial")
        (self.files / "2.Map.Gbx.part").write_bytes(b"partial")
        (self.files / "3.Map.Gbx").write_bytes(b'<playermodel id="Custom"/>')
        first, = self.run_incremental()
        self.assertFalse(first["reused"])
        self.track.rename(self.files / "4.Map.Gbx")
        (self.files / "7.Replay.Gbx").write_bytes(b'<map uid="A"/>')
        hit, = self.run_incremental()
        self.assertTrue(hit["reused"])
        self.assertEqual((hit["mapId"], hit["relatedReplayIds"]), (4, [7]))
        self.assertEqual(load.call_count, 1)
        self.track.write_bytes(self.data + b"revision")
        new, old = self.run_incremental()
        self.assertFalse(new["reused"])
        self.assertTrue(old["reused"])
        self.track.unlink()
        probe.write_bytes(b"v2")
        changed, = self.run_incremental()
        self.assertNotEqual(hit["loaderSha256"], changed["loaderSha256"])
        self.assertFalse(changed["reused"])
        self.assertEqual(load.call_count, 3)

    @patch.object(report, "load")
    def test_resume_after_interrupted_retry_and_cache_confirmed_failure(self, load):
        (self.files / "2.Map.Gbx").write_bytes(self.data + b"revision")
        (self.files / "probe").write_bytes(b"probe")
        failure = "A\tprepare\tbad data"

        def interrupted(rows, *_):
            if len(rows) == 1:
                raise subprocess.CalledProcessError(1, "probe")
            return list(report.results(rows, ["A\tok\t", failure]))

        load.side_effect = interrupted
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_incremental()
        load.side_effect = lambda rows, *_: list(report.results(rows, [failure]))
        success, failed = self.run_incremental()
        self.assertTrue(success["reused"])
        self.assertFalse(failed["reused"])
        self.assertEqual(failed["attempts"], 2)
        self.assertTrue(all(row["reused"] for row in self.run_incremental()))
        self.assertEqual(load.call_count, 4)

    @patch.object(report, "load")
    def test_changed_inputs_and_read_errors_never_seed_cache(self, load):
        probe = self.files / "probe"
        probe.write_bytes(b"probe")

        def mutate(rows, *_):
            self.track.write_bytes(b"changed")
            return list(report.results(rows, ["A\tok\t"]))

        load.side_effect = mutate
        with self.assertRaisesRegex(RuntimeError, "Changed map"):
            self.run_incremental()
        self.track.write_bytes(self.data)
        load.side_effect = lambda rows, *_: list(report.results(rows, ["\tread\tbusy"]))
        with self.assertRaisesRegex(RuntimeError, "Cannot read"):
            self.run_incremental()
        load.side_effect = lambda rows, *_: list(report.results(rows, ["A\tok\t"]))
        row, = self.run_incremental()
        self.assertFalse(row["reused"])

    @patch.object(report, "load")
    def test_legacy_seed_requires_matching_loader(self, load):
        probe = self.files / "probe"
        probe.write_bytes(b"probe")
        seed = self.files / "seed"
        row, = report.results(snapshot.inventory(self.files, []), ["A\tok\t"])
        seed.write_text(json.dumps(dict(row, attempts=1, mapId=99)))
        args = ["--seed", str(seed)]
        for extra in ([], ["--seed-loader-sha256", "wrong"]):
            with self.assertRaisesRegex(ValueError, "Seed loader"):
                self.run_incremental(*args, *extra)
        hit, = self.run_incremental(*args, "--seed-loader-sha256", report.digest(probe))
        self.assertEqual(hit["mapId"], 1)
        self.assertTrue(hit["reused"])
        load.assert_not_called()

    def test_batch_rejects_overlap_before_build(self):
        cache = self.files / "tools/map_load/.cache"
        cache.mkdir(parents=True)
        script = Path(report.__file__).with_name("batch.sh")
        with (cache / "map-load.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            proc = subprocess.run(["bash", script, "--incremental"], cwd=self.files,
                                  capture_output=True, text=True, timeout=5)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("already running", proc.stderr)
        self.assertEqual(list(cache.glob("gearbox-*")), [])

    @unittest.skipUnless(shutil.which("jq"), "needs jq")
    def test_batch_reports_missing_items_of_a_map_that_loads(self):
        root = self.files / "checkout"
        tool = root / "tools/replay-validation/tools/map_load"
        shutil.copytree(Path(report.__file__).parent, tool, ignore=shutil.ignore_patterns(".cache", "__pycache__"))
        (root / "packages/world").mkdir(parents=True)
        (root / "packages/world/Cargo.toml").touch()
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
            subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x", "-C", root, *args], check=True)
        # A stand-in for Cargo "builds" a tolerant loader, and a scan that fails on request.
        stubs = self.files / "bin"
        stubs.mkdir()
        for name, code in {
            "cargo": """while [ $# -gt 0 ]; do
                case $1 in --target-dir) target=$2;; --example) name=$2;; esac; shift
                done
                mkdir -p "$target/release/examples"
                cp "$(dirname "$0")/$name" "$target/release/examples/" """,
            "map_load": r"""while read -r path; do printf 'A\tok\t\n'; done""",
            "missing_items": r"""[ -z "$SCAN_FAILS" ] || exit 1
                while read -r path; do printf '{"path":"%s","result":"missing"}\n' "$path"; done""",
        }.items():
            (stubs / name).write_text("#!/bin/sh\n" + code + "\n")
            (stubs / name).chmod(0o755)
        (self.files / "2.Map.Gbx").write_bytes(self.data)
        env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}", MAP_FILES=str(self.files),
                   PACKS=str(self.files))
        env.pop("SERVER_REFERENCE", None)

        def batch(**extra):
            return subprocess.run(["bash", "tools/map_load/batch.sh"], cwd=tool.parents[1], env=dict(env, **extra),
                                  capture_output=True, text=True, timeout=60)

        done = batch()
        self.assertEqual(done.returncode, 0, done.stderr)
        work, = (tool / ".cache").glob("batch.*")
        loaded, = map(json.loads, (work / "map-results.jsonl").read_text().splitlines())
        scanned, = map(json.loads, (work / "missing-items.jsonl").read_text().splitlines())
        self.assertEqual((loaded["stage"], scanned["result"]), ("ok", "missing"))
        self.assertEqual(scanned["path"], loaded["path"])

        # A failed scan is an error, never an empty report.
        self.assertNotEqual(batch(SCAN_FAILS="1").returncode, 0)
        self.assertEqual(len(list((tool / ".cache").glob("batch.*/missing-items.jsonl"))), 1)
        self.assertEqual(len(list((tool / ".cache").glob("batch.*/map-results.jsonl"))), 2)

    @patch.object(report, "load")
    def test_completed_chunk_survives_interrupted_process(self, load):
        (self.files / "probe").write_bytes(b"probe")
        for i in range(2, 66):
            (self.files / f"{i}.Map.Gbx").write_bytes(self.data + str(i).encode())

        def interrupt_second(rows, *_):
            if len(rows) == 1:
                raise subprocess.CalledProcessError(1, "probe")
            return list(report.results(rows, ["A\tok\t"] * len(rows)))

        load.side_effect = interrupt_second
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_incremental()
        load.side_effect = lambda rows, *_: list(report.results(rows, ["A\tok\t"]))
        rows = self.run_incremental()
        self.assertEqual(sum(row["reused"] for row in rows), 64)
        self.assertEqual(load.call_count, 3)
