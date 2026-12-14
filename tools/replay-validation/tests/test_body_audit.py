import struct
import tempfile
import unittest
from pathlib import Path

from tools.body_audit.audit import SERVER, SIZE, TICK, compare_states, eligible


class BodyAuditTests(unittest.TestCase):
    zero = bytes(SIZE)
    # A single sign bit distinguishes two numerically equal float values.
    negative = bytes(3) + b"\x80" + bytes(SIZE - 4)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_pair(self, server, probe, end=40, respawns=0):
        for name, rows in (("server.bin", server), ("probe.bin", probe)):
            with (self.root / name).open("wb") as f:
                for ms, *bodies in rows:
                    f.write(struct.pack("<qI", ms * TICK // 10, len(bodies)))
                    f.write(b"".join(bodies))
                    if name == "probe.bin":
                        f.write(struct.pack("<i", len(bodies) - 1))
        return compare_states(self.root, end, respawns)

    def test_call_order_and_finish_boundary(self):
        z, n = self.zero, self.negative
        common = [(30, z), (35, n), (30, z)]
        r = self.run_pair([(10, n), (20, z), (20, n), *common, (40, n)],
                          [(20, z), *common])
        self.assertEqual((r["matched"], r["extraServer"], r["different"]), (4, 1, 0))
        self.assertFalse(r["fullCoverage"])
        self.assertEqual((r["server"]["prelude"], r["server"]["tail"]), (1, 1))
        self.assertEqual(r["server"]["bodySha256"], r["gearbox"]["bodySha256"])

    def test_car_and_other_body_first_mismatch(self):
        z, n = self.zero, self.negative
        r = self.run_pair([(20, z, z), (30, z, z)], [(20, n, z), (30, n, n)])
        self.assertEqual((r["different"], r["carDifferent"]), (2, 1))
        self.assertEqual((r["first"]["body"], r["firstCar"]["body"]), (0, 1))
        self.assertEqual(r["firstCar"]["ns"], 3 * TICK)
        self.assertEqual(r["first"]["gearbox"], "00000080")

    def test_missing_and_mistimed_ticks_do_not_shift_later_samples(self):
        z = self.zero
        r = self.run_pair([(20, z), (25, z), (40, z)], [(20, z), (26, z), (30, z), (40, z)], 50)
        self.assertEqual((r["timing"], r["matched"], r["coverage"]), (2, 1, "unmatched"))

    def test_absence_and_layout(self):
        z = self.zero
        rows = [(20, z), (30,), (40,)]
        r = self.run_pair(rows, rows, 50, 1)
        self.assertEqual(r["noCarNs"], [[3 * TICK, 4 * TICK]])
        self.assertFalse(r["fullCoverage"])
        self.assertEqual((r["matched"], r["carMatched"]), (3, 1))
        r = self.run_pair(rows, [(20, z), (30, z), (40, z)], 50, 1)
        self.assertEqual(r["layout"], 2)

    def test_empty_and_truncated_fail_closed(self):
        with self.assertRaises(ValueError):
            self.run_pair([], [])
        self.run_pair([(20, self.zero)], [(20, self.zero)], 30)
        (self.root / "server.bin").write_bytes(struct.pack("<qI", 2*TICK, 1))
        with self.assertRaises(ValueError):
            compare_states(self.root, 30, 0)


class InputTests(unittest.TestCase):
    def setUp(self):
        self.adapter = "a" * 64
        self.result = dict(mapUid="uid", declaredMs=39, timeMs=39, checkpoints=1, respawns=0)
        self.reference = dict(replayId=17, mapId=42, mapUid="uid", declaredMs=39,
                              replaySha256="b" * 64,
                              server=dict(self.result, status="valid", serverSha256=SERVER))
        self.run = dict(id=17, map=42, replaySha256="b" * 64, simSha256=self.adapter,
                        data=dict(self.result, endMs=40))

    def test_arbitrary_subset(self):
        self.assertEqual(list(eligible([self.reference], [self.run], self.adapter)), [17])

    def test_missing_and_wrong_hashes(self):
        for field in ("simSha256", "replaySha256"):
            for value in (None, "c" * 64):
                row = self.run.copy()
                if value is None:
                    del row[field]
                else:
                    row[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    eligible([self.reference], [row], self.adapter)
        self.reference["server"]["serverSha256"] = "f" * 64
        with self.assertRaises(ValueError):
            eligible([self.reference], [self.run], self.adapter)

    def test_exclusions(self):
        for change in (dict(mapUid="wrong"), dict(declaredMs=40), dict(timeMs=None),
                       dict(checkpoints=2), dict(respawns=1), dict(error="unsupported_vehicle")):
            row = dict(self.run, data=self.run["data"] | change)
            self.assertFalse(eligible([self.reference], [row], self.adapter))
        for change in (dict(status="invalid"), dict(timeMs=38), dict(timeMs=None)):
            ref = dict(self.reference, server=self.reference["server"] | change)
            row = dict(self.run, data=dict(self.run["data"], timeMs=ref["server"]["timeMs"]))
            self.assertFalse(eligible([ref], [row], self.adapter))

    def test_changed_recording_rejected_before_resume(self):
        from types import SimpleNamespace
        from tools.body_audit.audit import audit

        row = eligible([self.reference], [self.run], self.adapter)[17]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "17.Replay.Gbx").write_bytes(b"changed")
            (root / "17.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "recording hash"):
                audit(row, SimpleNamespace(replays=root), root, {})

    def test_server_executable_pin(self):
        from unittest.mock import patch
        from tools.body_audit.audit import main

        args = ["audit", "--ids", "17"]
        for name in ("replays", "server", "packs", "adapter", "reference", "candidate", "build"):
            args.extend(["--" + name, __file__])
        with patch("sys.argv", args), self.assertRaisesRegex(ValueError, "server hash"):
            main()
