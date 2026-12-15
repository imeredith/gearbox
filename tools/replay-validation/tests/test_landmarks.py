"""Offline checks of the landmark report and run.sh. No game files or builds are needed."""

import contextlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.landmarks.report import flag_names, main, number

RUN = "tools/landmarks/run.sh"
IDENTITY = ["3f800000", "00000000", "00000000", "00000000", "3f800000", "00000000",
            "00000000", "00000000", "3f800000"]
# Map 336655's start gate (2887.6, 258, 1805) and its first parked car (1423, 196, 1775).
GATE = ["33800000", "00000000", "bf800000", "00000000", "3f800000", "00000000",
        "3f800000", "00000000", "33800000", "4534799a", "43810000", "44e1a000"]
CAR = IDENTITY + ["44b1e000", "43440000", "44dde000"]
GOAL = IDENTITY + ["44d96000", "42240000", "44e5a000"]


def landmark(file, index, flags, pose, **source):
    return {"file": file, "event": "landmark", "index": index, "flags": flags,
            "group": None if flags == 1 else index - 1, "order": 0, "respawn": True, "pose": pose,
            "source": "item", "name": "Item", **source}


def head(file, kind):
    return [{"file": file, "event": "map", "input": kind, "mapUid": "uid", "blocks": 1, "items": 3},
            landmark(file, 0, 1, GATE, name="GateStartRight8m", kind="Spawn"),
            landmark(file, 1, 0, CAR, name="CarSport", kind="ParkedCar"),
            landmark(file, 2, 0x100, GOAL),
            {"file": file, "event": "default", "index": 0, "checkpointsPerLap": 0}]


def map_rows(file="a.Map.Gbx"):
    return [*head(file, "map"), {"file": file, "event": "end"}]


def replay_rows(file="b.Replay.Gbx", start=0, landmark_=0, pose=GATE):
    return [*head(file, "replay"),
            {"file": file, "event": "record", "recordedStart": start, "raceTimeMs": 3379, "exe": None},
            {"file": file, "event": "spawn", "landmark": landmark_, "pos": pose[9:], "rot": pose[:9]},
            {"file": file, "event": "end"}]


def error_rows(file="c.Replay.Gbx", stage="driver"):
    return [*head(file, "replay"), {"file": file, "event": "error", "stage": stage, "error": "ambiguous driver"},
            {"file": file, "event": "end"}]


def done(*groups):
    rows = [row for group in groups for row in group]
    files = sum(row["event"] == "end" for row in rows)
    errors = sum(row["event"] == "error" for row in rows)
    return [*rows, {"done": True, "files": files, "errors": errors}]


class Report(unittest.TestCase):
    def run_report(self, rows, raw=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "landmarks.jsonl")
            path.write_text(raw if raw is not None else "".join(json.dumps(r) + "\n" for r in rows))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                status = main([str(path)])
        return status, out.getvalue(), err.getvalue()

    def test_numbers_are_the_shortest_f32_decimals(self):
        self.assertEqual([number(w) for w in GATE[9:]], ["2887.6", "258", "1805"])
        self.assertEqual(number("435c0000"), "220")
        self.assertEqual(number("80000000"), "-0")
        self.assertEqual(number("33800000"), "0.000000059604645")

    def test_flag_names(self):
        self.assertEqual(flag_names(0), "none")
        self.assertEqual(flag_names(0x101), "start+goal")
        self.assertEqual(flag_names(0x80 | 0x400), "checkpoint+0x400")

    def test_map_and_replay(self):
        status, out, err = self.run_report(done(map_rows(), replay_rows()))
        self.assertEqual((status, err), (0, ""))
        self.assertIn("3 landmarks, default start 0", out)
        self.assertRegex(out, r"0  start .* 2887\.6 258 1805 .* item GateStartRight8m \(Spawn\)")
        self.assertRegex(out, r"1  none .* item CarSport \(ParkedCar\)")
        self.assertIn("recorded start 0 -> landmark 0, validation spawn 2887.6 258 1805 (at the landmark's pose)", out)

    def test_spawn_away_from_the_landmark_pose(self):
        moved = GATE[:9] + ["4534799b"] + GATE[10:]
        status, out, _ = self.run_report(done(replay_rows(start=None, pose=moved)))
        self.assertEqual(status, 0)
        self.assertIn("recorded start none -> landmark 0", out)
        self.assertIn("(not at the landmark's pose)", out)

    def test_error_rows_fail(self):
        status, out, _ = self.run_report(done(map_rows(), error_rows()))
        self.assertEqual(status, 1)
        self.assertIn("ERROR driver: ambiguous driver", out)
        # A load error has no landmarks at all.
        rows = [{"file": "d.Map.Gbx", "event": "error", "stage": "landmarks", "error": "parked vehicle"},
                {"file": "d.Map.Gbx", "event": "end"}]
        status, out, _ = self.run_report(done(rows))
        self.assertEqual(status, 1)
        self.assertIn("ERROR landmarks: parked vehicle", out)

    def test_repeated_error_parts_are_counted(self):
        rows = [{"file": "d.Map.Gbx", "event": "error", "stage": "open",
                 "error": "map objects incomplete: item car: parked; item car: parked; item tree: x"},
                {"file": "d.Map.Gbx", "event": "end"}]
        status, out, _ = self.run_report(done(rows))
        self.assertEqual(status, 1)
        self.assertIn("ERROR open: map objects incomplete: item car: parked; item car: parked; item tree: x", out)
        rows[0]["error"] = "item car: parked; item car: parked; item car: parked; item tree: x"
        _, out, _ = self.run_report(done(rows))
        self.assertIn("ERROR open: item car: parked (x3); item tree: x", out)

    def test_a_rejected_recorded_start_fails(self):
        rows = replay_rows(start=1)[:-2] + [
            {"file": "b.Replay.Gbx", "event": "error", "stage": "spawn", "error": "invalid start landmark 1"},
            {"file": "b.Replay.Gbx", "event": "end"}]
        status, out, _ = self.run_report(done(rows))
        self.assertEqual(status, 1)
        self.assertIn("recorded start 1\n  ERROR spawn: invalid start landmark 1", out)

    def assertInvalid(self, rows=None, raw=None, message=""):
        status, out, err = self.run_report(rows, raw)
        self.assertEqual((status, out), (2, ""))
        self.assertIn(message, err)

    def test_missing_fields_are_not_null_or_zero(self):
        for event, key in (("record", "recordedStart"), ("map", "input"), ("landmark", "group")):
            with self.subTest(key=key):
                rows = replay_rows()
                del next(r for r in rows if r["event"] == event)[key]
                self.assertInvalid(done(rows), message=key)
        rows = map_rows()
        del rows[0]["input"]
        self.assertInvalid(done(rows), message="input")
        self.assertInvalid(done(), message="no files")
        for key, value in (("files", True), ("errors", False), ("files", 1.0)):
            with self.subTest(key=key, value=value):
                rows = done(map_rows())
                rows[-1][key] = value
                self.assertInvalid(rows, message=key)

    def test_invalid_inputs(self):
        self.assertInvalid(raw="", message="is empty")
        self.assertInvalid(raw="{\n", message="Expecting")
        self.assertInvalid(map_rows(), message="cut off")
        rows = map_rows()
        del rows[2]
        self.assertInvalid(done(rows), message="landmark 2 should be 1")
        rows = map_rows()
        rows[4]["index"] = 1
        self.assertInvalid(done(rows), message="default start 1 isn't a start landmark")
        self.assertInvalid(done(replay_rows(landmark_=2)), message="spawn landmark 2 isn't a start landmark")
        self.assertInvalid(done(replay_rows()[:-3] + replay_rows()[-1:]), message="ends early without an error")
        self.assertInvalid(done(map_rows()[:-1] + replay_rows()), message="a.Map.Gbx has no end row")
        self.assertInvalid(done(map_rows()[:-1]), message="a.Map.Gbx has no end row")
        rows = done(map_rows())
        rows[-1]["files"] = 2
        self.assertInvalid(rows, message="the done line counts 2 files")
        rows = error_rows()
        rows.insert(-1, replay_rows("c.Replay.Gbx")[-2])
        self.assertInvalid(done(rows), message="spawn after an error")
        rows = map_rows()
        rows[1]["pose"] = rows[1]["pose"][:11]
        self.assertInvalid(done(rows), message="expected 12 lowercase hex words")
        rows = map_rows()
        rows.insert(-1, replay_rows("a.Map.Gbx")[-3])
        self.assertInvalid(done(rows), message="record row out of order")


class Run(unittest.TestCase):
    """run.sh with a stand-in probe, so nothing is built."""

    def run_sh(self, *args, env=None):
        return subprocess.run(["bash", RUN, *args], capture_output=True, text=True, env={**os.environ, **(env or {})})

    def test_usage_and_inputs(self):
        self.assertEqual(self.run_sh("HEAD").returncode, 2)
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp, "x.Ghost.Gbx")
            other.write_bytes(b"")
            result = self.run_sh("HEAD", tmp, str(other))
            self.assertEqual(result.returncode, 1)
            self.assertIn("neither a .Map.Gbx nor a .Replay.Gbx", result.stderr)
            fake = Path(tmp, "fake.probe")
            fake.write_text("#!/bin/sh\n")
            Path(tmp, "a.Map.Gbx").write_bytes(b"")
            result = self.run_sh(str(fake), tmp, str(Path(tmp, "a.Map.Gbx")), env={"OUT": str(Path(tmp, "out"))})
            self.assertEqual(result.returncode, 1)
            self.assertIn("isn't a landmark probe", result.stderr)

    def probe(self, tmp, rows, status=0):
        fake = Path(tmp, "stand-in.probe")
        lines = "".join(json.dumps(r) + "\n" for r in rows)
        fake.write_text(f"#!/bin/sh\n# usage: landmarks PACKS\ncat <<'X'\n{lines}X\nexit {status}\n")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        Path(tmp, "a.Map.Gbx").write_bytes(b"map")
        return fake

    def test_saved_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self.probe(tmp, done(map_rows()))
            out = Path(tmp, "out")
            result = self.run_sh(str(fake), tmp, str(Path(tmp, "a.Map.Gbx")), env={"OUT": str(out)})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("3 landmarks, default start 0", result.stdout)
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             ["SHA256SUMS", "inputs.sha256", "landmarks.jsonl", "landmarks.txt",
                              "probe.log", "stand-in.probe"])
            # A folder is never reused.
            again = self.run_sh(str(fake), tmp, str(Path(tmp, "a.Map.Gbx")), env={"OUT": str(out)})
            self.assertNotEqual(again.returncode, 0)

    def test_report_and_probe_failures_pass_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self.probe(tmp, done(error_rows()))
            result = self.run_sh(str(fake), tmp, str(Path(tmp, "a.Map.Gbx")), env={"OUT": str(Path(tmp, "1"))})
            self.assertEqual(result.returncode, 1)
            self.assertIn("ERROR driver", result.stdout)
            fake = self.probe(tmp, map_rows())
            result = self.run_sh(str(fake), tmp, str(Path(tmp, "a.Map.Gbx")), env={"OUT": str(Path(tmp, "2"))})
            self.assertEqual(result.returncode, 2)
            self.assertIn("cut off", result.stderr)
            fake = self.probe(tmp, [], status=3)
            result = self.run_sh(str(fake), tmp, str(Path(tmp, "a.Map.Gbx")), env={"OUT": str(Path(tmp, "3"))})
            self.assertEqual(result.returncode, 1)
            self.assertIn("The probe failed with exit status 3", result.stderr)


if __name__ == "__main__":
    unittest.main()
