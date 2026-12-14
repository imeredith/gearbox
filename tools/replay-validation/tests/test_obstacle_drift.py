import contextlib
import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tmtasengine.reference import sha256
from tools.body_audit.audit import SERVER, SIZE, TICK
from tools.obstacle_drift import instrument
from tools.obstacle_drift.survey import changed_bodies, compare, eligible, main

ROOT = Path(__file__).resolve().parents[1]
STILL = bytes(SIZE)
# Samples are compared by bits, so a lone sign bit counts.
SIGN = bytes(4 * 16 + 3) + b"\x80" + bytes(SIZE - 4 * 17)


def at(x):
    return struct.pack("<22f", *[0] * 9, x, *[0] * 12)


def trace(samples, slot=None):
    """Encode (ms, body, ...) samples the way the probe does, with the car last."""
    out = b""
    for ms, *bodies in samples:
        out += struct.pack("<qI", round(ms * TICK / 10), len(bodies)) + b"".join(bodies)
        out += struct.pack("<i", len(bodies) - 1 if slot is None else slot)
    return out


class CompareTests(unittest.TestCase):
    def run_pair(self, before, after, end=50):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / name for name in ("before", "after")]
            for path, data in zip(paths, (before, after)):
                path.write_bytes(data)
            return compare(*paths, end)

    def test_spans_distance_and_finish_boundary(self):
        r = self.run_pair(
            trace([(10, SIGN), (20, STILL), (30, STILL), (40, STILL), (50, STILL), (60, STILL), (70, STILL)]),
            trace([(10, STILL), (20, STILL), (30, at(2)), (40, at(3)), (50, STILL), (60, at(1)), (70, at(9))]), 70)
        self.assertEqual((r["ticks"], r["carTicks"], r["carDifferentTicks"]), (5, 5, 3))
        self.assertEqual(r["spansMs"], [[30, 40], [60, 60]])
        self.assertEqual((r["maxMeters"], r["last"]["ms"], r["last"]["meters"]), (3, 60, 1))
        self.assertEqual(r["first"], dict(ms=30, word=9, before="00000000", after="00000040"))

    def test_first_difference_can_be_a_substep(self):
        r = self.run_pair(trace([(20, STILL), (25, STILL), (30, STILL), (40, STILL)]),
                          trace([(20, STILL), (25, SIGN), (30, STILL), (40, STILL)]))
        self.assertEqual((r["first"]["ms"], r["first"]["word"]), (25, 16))
        self.assertEqual(r["carDifferentTicks"], 0)

    def test_other_substeps_never_shift_the_pairing(self):
        r = self.run_pair(trace([(20, STILL), (25, at(1)), (30, at(2)), (40, STILL)]),
                          trace([(20, STILL), (23, at(5)), (26, at(1)), (30, at(2)), (40, STILL)]))
        self.assertEqual((r["substepTicks"], r["first"], r["unpairedTicks"]), (1, None, 0))

    def test_added_body_keeps_comparing_the_car(self):
        r = self.run_pair(trace([(20, STILL), (30, STILL), (40, at(1))]),
                          trace([(20, SIGN, STILL), (30, SIGN, STILL), (40, SIGN, at(1))]))
        self.assertEqual((r["layoutTicks"], r["carTicks"], r["first"]), (3, 3, None))
        self.assertEqual(r["otherDifferentTicks"], 0)

    def test_other_body_missing_car_and_missing_tick(self):
        r = self.run_pair(trace([(20, STILL, STILL), (30, STILL, STILL)]),
                          trace([(20, SIGN, STILL), (40, STILL, STILL)]))
        self.assertEqual((r["otherDifferentTicks"], r["unpairedTicks"], r["first"]), (1, 2, None))
        absent = trace([(20, STILL), (30, STILL), (40, STILL)], -1)
        r = self.run_pair(absent, trace([(20, STILL), (30, SIGN), (40, STILL)], -1))
        self.assertEqual((r["carTicks"], r["otherDifferentTicks"], r["layoutTicks"]), (0, 1, 0))

    def test_torn_trace_fails(self):
        good = trace([(20, STILL), (30, STILL)])
        with self.assertRaises((ValueError, struct.error)):
            self.run_pair(good, good[:-2])

    def test_changed_bodies(self):
        self.assertEqual(changed_bodies(["a", "b"], ["a", "c"]), [1])
        self.assertEqual(changed_bodies(["a"], ["b", "c", "d"]), [0, 1, 2])
        self.assertEqual(changed_bodies(["a"], ["a"]), [])


class SurveyTests(unittest.TestCase):
    """The probes are stand-ins, so these tests need no game files."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "packs").mkdir()
        self.rows = []
        for rid in (1, 2, 3):
            path = self.root / f"{rid}.Replay.Gbx"
            path.write_text(str(rid))
            result = dict(mapUid="uid", declaredMs=39, timeMs=39, checkpoints=1, respawns=0)
            self.rows.append(dict(mapId=7, mapUid="uid", declaredMs=39, replayId=rid,
                                  replaySha256=sha256(path),
                                  server=dict(result, status="valid", serverSha256=SERVER)))
        self.reference = self.root / "server.jsonl"
        self.write_reference()
        still = trace([(20, STILL), (30, STILL)])
        # Replay 1 moves differently, 2 has a changed body only, 3 is the control.
        self.probe("before", {1: "a", 2: "a", 3: "a"}, {1: still, 2: still, 3: still})
        self.probe("after", {1: "b", 2: "b", 3: "a"},
                   {1: trace([(20, STILL), (30, at(1))]), 2: still, 3: still})

    def write_reference(self):
        self.reference.write_text("".join(json.dumps(r) + "\n" for r in self.rows))

    def probe(self, name, bodies, traces, extra=""):
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        sim = folder / "sim"
        sim.write_text(f"""#!{sys.executable}
import json, os, sys
rid = int(open(sys.argv[2]).read())
{extra}
run = dict(mapUid="uid", declaredMs=39)
if "BODIES" in os.environ:
    run.update(bodies=[{bodies!r}[rid]], obstacles=["ObstacleTurnstile"])
else:
    run.update(timeMs=39, checkpoints=1, respawns=0, endMs=40)
    sys.stderr.buffer.write({traces!r}[rid])
print(json.dumps(run))
""")
        sim.chmod(0o755)
        (folder / "probe.sha256").write_text(sha256(sim) + "\n")

    def survey(self, *extra, output="out.jsonl"):
        args = []
        for name, path in dict(before="before", after="after", reference="server.jsonl",
                               replays=".", packs="packs", output=output).items():
            args += ["--" + name, str(self.root / path)]
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            main([*args, *extra])
        rows = map(json.loads, (self.root / output).read_text().splitlines())
        return {r["id"]: r for r in rows}, text.getvalue()

    def test_screen_then_trace_and_resume(self):
        rows, text = self.survey()
        self.assertEqual({i: r["result"] for i, r in rows.items()},
                         {1: "car_differs", 2: "same_motion", 3: "same_bodies"})
        self.assertEqual(rows[1]["motion"]["first"]["ms"], 30)
        self.assertEqual(rows[1]["verdicts"], dict(before="exact", after="exact"))
        self.assertNotIn("runs", rows[3])
        self.assertIn("'same_bodies': 1", text)
        saved = (self.root / "out.jsonl").read_bytes()
        self.survey()
        self.assertEqual((self.root / "out.jsonl").read_bytes(), saved)
        # A saved row that was only screened can't stand in for a requested trace.
        with self.assertRaisesRegex(ValueError, "3 was saved"):
            self.survey("--ids", "3")
        rows, _ = self.survey("--ids", "3", output="control.jsonl")
        self.assertEqual((list(rows), rows[3]["result"]), ([3], "same_motion"))
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.is_dir()),
                         ["after", "before", "packs"])

    def test_another_build_cannot_resume(self):
        self.survey()
        self.probe("after", {1: "a", 2: "a", 3: "a"}, {})
        with self.assertRaisesRegex(ValueError, "new output"):
            self.survey()
        (self.root / "after/probe.sha256").write_text("0" * 64)
        with self.assertRaisesRegex(ValueError, "after probe hash"):
            self.survey(output="new.jsonl")

    def test_failures_are_reported_not_compared(self):
        self.probe("after", {1: "b", 2: "b", 3: "a"}, {}, extra="""
if rid == 1 or rid == 2 and "BODIES" not in os.environ:
    sys.stderr.buffer.write(bytes(range(256)))
    sys.exit("Error: respawn unavailable at tick 5")""")
        rows, _ = self.survey()
        for rid in (1, 2):
            self.assertEqual(rows[rid]["result"], "error")
            self.assertEqual(rows[rid]["errors"], {"after": "exit 1: respawn unavailable at tick 5"})
            self.assertNotIn("motion", rows[rid])
        self.assertEqual(rows[3]["result"], "same_bodies")

    def test_changed_recording_stops(self):
        (self.root / "1.Replay.Gbx").write_text("2")
        with self.assertRaisesRegex(ValueError, "1 recording hash"):
            self.survey()

    def test_only_accepted_saved_times_are_eligible(self):
        self.assertEqual(list(eligible(self.rows)), [1, 2, 3])
        for change in (dict(status="invalid"), dict(status="dnf", timeMs=None), dict(timeMs=38),
                       dict(declaredMs=38, timeMs=38), dict(mapUid="other"),
                       dict(serverSha256="0" * 64), dict(error="server_error", status=None)):
            row = dict(self.rows[0], server=self.rows[0]["server"] | change)
            self.assertFalse(eligible([row]), change)
        self.rows[0]["server"]["status"] = "invalid"
        self.write_reference()
        with self.assertRaisesRegex(ValueError, "ineligible ID"):
            self.survey("--ids", "1")


class BuildTests(unittest.TestCase):
    def test_instruments_the_current_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "src"
            for package in ("gbx", "packs", "run", "engine"):
                (checkout / "packages" / package / "src").mkdir(parents=True)
                (checkout / "packages" / package / "Cargo.toml").touch()
            (checkout / "packages/gbx/src/replay.rs").write_text("pub fn embedded_map(")
            (checkout / "packages/run/src/record.rs").write_text("pub fn open_for_validation(")
            dyna = checkout / "packages/engine/src/dyna/mod.rs"
            dyna.parent.mkdir()
            dyna.write_text("fn kinematic_update() {\n    }\n\n    pub fn update(")
            instrument.main(checkout, Path(tmp) / "adapter")
            self.assertEqual((Path(tmp) / "adapter/src/main.rs").read_text().count('"BODIES"'), 1)
            self.assertIn("write_all(&frame)", dyna.read_text())
            dyna.write_text("another engine")
            with self.assertRaisesRegex(SystemExit, "unexpected source"):
                instrument.main(checkout, Path(tmp) / "again")

    def test_build_rejects_bad_usage(self):
        for args, message in (([], "Usage"), (["no-such-revision"], "")):
            r = subprocess.run(["bash", "tools/obstacle_drift/build.sh", *args], cwd=ROOT,
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(message, r.stderr)


if __name__ == "__main__":
    unittest.main()
