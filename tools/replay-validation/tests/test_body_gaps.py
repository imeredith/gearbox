import struct
import tempfile
import unittest
from pathlib import Path

from tools.body_audit.audit import compare_states
from tools.body_audit.gaps import classify


def body(value):
    return struct.pack("<22f", value, *[0.0] * 21)


def flip(data):
    # Only the sign of a zero changes, so a float comparison would miss it.
    return data[:-1] + bytes([data[-1] ^ 0x80])


class BodyGapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # One shared body s and a car switch from a to b during tick 40.
        s, a, b = (lambda t: body(100 + t)), body(1), body(2)
        self.server = [[20, s(20), body(0)], [30, s(30), body(0)], [35, s(35), a],
                       [40, s(40), a, b], [45, s(45), a, body(3)], [40, s(40), a, body(4)],
                       [50, s(50), body(4)], [60, s(60), body(5)]]
        self.gearbox = [[t, *([x[0], x[-1]])] for t, *x in self.server]

    def run_gaps(self, end=70, respawns=0, slot=None):
        for name, rows in (("server.bin", self.server), ("probe.bin", self.gearbox)):
            with (self.root / name).open("wb") as f:
                for ms, *bodies in rows:
                    f.write(struct.pack("<qI", ms * 1_000_000, len(bodies)) + b"".join(bodies))
                    if name == "probe.bin":
                        f.write(struct.pack("<i", len(bodies) - 1 if slot is None else slot))
        result = classify(self.root, end, respawns)
        self.assertEqual(result["strict"], compare_states(self.root, end, respawns))
        return result

    def assert_failed(self, *checks, **options):
        result = self.run_gaps(**options)
        self.assertEqual([g["failed"] for g in result["gaps"]], [list(checks)])
        self.assertEqual(result["gaps"][0]["kind"], "unexplained")
        self.assertEqual(result["explainedCalls"], 0)
        return result

    def test_switch_is_explained_but_still_unmatched(self):
        result = self.run_gaps()
        self.assertEqual(result["gaps"], [dict(
            ms=40, calls=3, extraServer=0, bodies=[3, 2], slot=1, failed=[],
            kind="retainedOutgoingCar")])
        self.assertEqual((result["explainedCalls"], result["unexplainedCalls"]), (3, 0))
        self.assertEqual((result["strict"]["layout"], result["strict"]["matched"]), (3, 5))
        self.assertEqual(result["strict"]["coverage"], "unmatched")
        self.assertFalse(result["strict"]["fullCoverage"])

    def test_extra_server_calls_on_both_sides_of_the_switch(self):
        a, b, c = body(1), body(2), body(3)
        self.server = [[20, body(0)], [20, a], [30, a, b], [30, a, c], [40, c], [40, body(4)]]
        self.gearbox = [[20, body(0)], [30, b], [40, c]]
        result = self.run_gaps(end=50)
        self.assertEqual((result["explainedCalls"], result["gaps"][0]["extraServer"]), (1, 1))
        self.server[3][1] = flip(a)
        self.assert_failed("outgoingCar", end=50)

    def test_one_bit_failures(self):
        for row, column, check in ((4, 1, "shared"), (4, 3, "activeCar"), (4, 2, "outgoingCar"),
                                   (1, 1, "previousTick"), (6, 1, "nextTick")):
            with self.subTest(check=check):
                self.setUp()
                self.server[row][column] = flip(self.server[row][column])
                self.assert_failed(check)

    def test_incoming_car_must_continue_into_the_next_tick(self):
        self.server[6][2] = self.gearbox[6][2] = flip(self.server[6][2])
        self.assert_failed("incomingCar")

    def test_moving_extra_car_is_not_an_inactive_slot(self):
        for step, row in enumerate(self.server[3:6]):
            row[2] = body(10 + step)
        self.assert_failed("outgoingCar")

    def test_identical_cars_are_ambiguous(self):
        for row in (3, 4, 5):
            self.server[row][3] = self.gearbox[row][2] = self.server[row][2]
        self.server[6][2] = self.gearbox[6][2] = self.server[5][3]
        self.assert_failed("ambiguousCar")

    def test_extra_body_must_last_one_tick(self):
        self.server[6].insert(2, body(1))
        result = self.run_gaps()
        self.assertEqual([g["failed"] for g in result["gaps"]],
                         [["nextTick"], ["previousTick", "incomingCar"]])

    def test_unsupported_layouts_fail_closed(self):
        self.assert_failed("layout", slot=0)
        self.setUp()
        self.server[4].insert(1, body(9))
        self.assert_failed("layout")
        self.setUp()
        self.server[3:6] = [[t, x[0]] for t, *x in self.server[3:6]]
        self.assert_failed("layout")

    def test_partial_tick_and_missing_neighbours(self):
        del self.server[4][2]
        result = self.assert_failed("layout")
        self.assertEqual(result["unexplainedCalls"], 2)
        self.setUp()
        self.assert_failed("nextTick", end=50)
        self.setUp()
        del self.server[0:3], self.gearbox[0:3]
        self.server.insert(0, [20, body(0), body(0)])
        self.gearbox.insert(0, [20, body(0), body(0)])
        self.assert_failed("previousTick")

    def test_timing_gaps_are_left_to_the_strict_audit(self):
        self.server[4][0] = 46
        result = self.run_gaps()
        self.assertEqual((result["gaps"], result["strict"]["timing"]), ([], 1))


if __name__ == "__main__":
    unittest.main()
