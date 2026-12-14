# SPDX-License-Identifier: GPL-3.0-or-later
import unittest

from tools.trajectory.compare import compare


class TrajectoryTest(unittest.TestCase):
    def setUp(self):
        self.run_data = {
            "mapUid": "test", "playerModel": "CarSport", "declaredMs": 110,
            "timeMs": 110, "endMs": 110, "checkpoints": 2, "respawns": 0,
            "declaredSplits": [50, 110], "splits": [50, 110],
            "saved": [[0, [1.0001, 0, 0]], [50, [2, 0, 0]],
                      [100, [3, 0, 0]], [150, [4, 0, 0]]],
            "trace": [[0, [0, 0, 0]], [10, [1, 0, 0]],
                      [60, [2, 0, 0]], [110, [3, 0, 0]]],
        }

    def test_explicit_shift_and_inclusive_finish(self):
        report = compare(self.run_data, 10)
        positions = report["positions"]
        self.assertEqual(positions["equalMm"], 3)
        self.assertIsNone(positions["firstDivergence"])
        self.assertAlmostEqual(positions["maxError"]["errorMm"], 0.1)
        self.assertEqual(report["coverage"]["afterFinish"], 1)
        self.assertEqual(report["coverage"]["finishGapMs"], 0)
        unshifted = compare(self.run_data, 0)
        self.assertEqual(unshifted["positions"]["differentMm"], 1)
        self.assertEqual(unshifted["coverage"]["missingTraceMs"], [50, 100])
        with self.assertRaises(ValueError):
            compare(self.run_data, -10)

    def test_first_difference_is_not_largest(self):
        self.run_data["trace"][2][1] = [2.001, 0, 0]
        self.run_data["trace"][3][1] = [3, -0.003, 0.004]
        result = compare(self.run_data, 10)
        first = result["positions"]["firstDivergence"]
        self.assertEqual((first["savedMs"], first["traceMs"]), (50, 60))
        self.assertEqual(first["deltaMm"], [1, 0, 0])
        self.assertAlmostEqual(result["positions"]["maxError"]["errorMm"], 5)
        self.assertEqual(result["splits"]["differences"], [])

    def test_roll_in_uses_trace_clock_and_preserves_later_drift(self):
        self.run_data.update(
            respawns=1, respawnMs=[100], declaredMs=1120, timeMs=1120, endMs=1120,
            saved=[[t, [0, 0, 0]] for t in (90, 100, 150, 1100, 1110)],
            trace=[[100, [0, 0, 0]], [110, [80, 0, 0]], [160, [0, 0, 0]],
                   [1110, [20, 0, 0]], [1120, [0.004, 0, 0]]],
        )
        result = compare(self.run_data, 10)
        coverage = result["coverage"]
        self.assertEqual(coverage["respawnWindowsMs"], [[100, 1110]])
        self.assertEqual(coverage["excludedRespawnSamples"], 3)
        self.assertEqual(coverage["compared"], 2)
        positions = result["positions"]
        self.assertEqual((positions["equalMm"], positions["differentMm"]), (1, 1))
        self.assertEqual(positions["firstDivergence"]["traceMs"], 1120)
        self.assertAlmostEqual(positions["maxError"]["errorMm"], 4)
        self.assertEqual(result["splits"]["differences"], [])

    def test_repeated_input_extends_animation_but_counts_once(self):
        self.run_data.update(
            respawns=1, respawnMs=[0, 300], declaredMs=1320, timeMs=1320, endMs=1320,
            saved=[[t, [0, 0, 0]] for t in (500, 1310, 1320)],
            trace=[[t, [1, 0, 0]] for t in (500, 1310, 1320)],
        )
        result = compare(self.run_data, 0)
        self.assertEqual(result["coverage"]["excludedRespawnSamples"], 2)
        self.assertEqual(result["positions"]["firstDivergence"]["traceMs"], 1320)
        self.assertEqual(result["run"]["respawns"], 1)

    def test_immediate_restart_does_not_mask_positions(self):
        self.run_data.update(respawns=1, respawnMs=[0], immediateRespawnMs=[0])
        result = compare(self.run_data, 0)
        self.assertEqual(result["coverage"]["respawnWindowsMs"], [])
        self.assertEqual(result["positions"]["differentMm"], 1)

    def test_reject_invalid_respawn_times(self):
        for fields in ({}, {"respawnMs": None}, {"respawnMs": []},
                       {"respawnMs": [True]}, {"respawnMs": [-10]},
                       {"respawnMs": [1]}, {"respawnMs": [110]},
                       {"respawnMs": [20, 10], "respawns": 2},
                       {"respawnMs": [10, 10], "respawns": 2},
                       {"respawnMs": [10], "immediateRespawnMs": [20]}):
            data = dict(self.run_data, respawns=1)
            data.update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                compare(data, 0)

    def test_splits_keep_indices_and_missing_values(self):
        self.run_data["declaredSplits"] = [51, None, 110]
        result = compare(self.run_data, 10)
        self.assertIsNone(result["positions"]["firstDivergence"])
        changes = result["splits"]["differences"]
        self.assertEqual([d["deltaMs"] for d in changes], [-1, None, None])
        self.assertEqual(changes[2]["index"], 3)
        self.assertIsNone(changes[2]["gearboxMs"])

    def test_wrapped_countdown_crossing(self):
        for saved, changes in (
            (-1521, []),
            (-1530, [{"index": 1, "savedMs": -1530, "gearboxMs": -1521, "deltaMs": 9}]),
        ):
            with self.subTest(saved=saved):
                self.run_data.update(declaredSplits=[saved, 110], splits=[4294965775, 110])
                self.assertEqual(compare(self.run_data, 10)["splits"]["differences"], changes)

    def test_dnf_and_incomplete_series(self):
        self.run_data.update(timeMs=None, endMs=60, trace=self.run_data["trace"][:-1])
        coverage = compare(self.run_data, 10)["coverage"]
        self.assertFalse(coverage["traceReachedSavedFinish"])
        self.assertEqual(coverage["missingTraceMs"], [110])
        self.run_data["saved"] = self.run_data["saved"][:1]
        coverage = compare(self.run_data, 10)["coverage"]
        self.assertEqual(coverage["largestGapMs"], 100)
        self.assertEqual(coverage["finishGapMs"], 100)
        self.run_data["saved"] = [[120, [0, 0, 0]]]
        report = compare(self.run_data, 10)
        self.assertEqual(report["coverage"]["compared"], 0)
        self.assertIsNone(report["positions"]["maxError"])

    def test_reject_inconsistent_metadata(self):
        for update in ({"declaredMs": 0}, {"playerModel": "unknown"}, {"mapUid": ""},
                       {"endMs": 120}, {"checkpoints": 1}, {"timeMs": 200}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                compare(dict(self.run_data, **update), 10)

    def test_reject_invalid_series(self):
        for rows in ([], [[0, [1, 2]]], [[0, [0, 0, float("nan")]]],
                     [[0, [0]*3], [0, [1]*3]], [[1, [0]*3], [0, [1]*3]]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                compare(dict(self.run_data, saved=rows), 0)
