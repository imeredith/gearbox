import copy
import unittest

from tools.checkpoints import compare


def trace(times, start=2200, segment=None):
    """Two events per crossing. `segment` is (first index, start) for a later second start."""
    events = []
    for i, ms in enumerate(times):
        starts = [start, segment[1] if segment and i >= segment[0] else start]
        events += [{"event": "absolute", "ms": start + ms, "starts": starts},
                   {"event": "relative", "ms": [start + ms - s for s in starts]}]
    return [*events, {"event": "end", "exitCode": 0}]


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        self.reference = {"replayId": 1, "mapId": 2, "replaySha256": "r", "server": {
            "serverSha256": compare.SERVER, "mapUid": "uid", "status": "valid", "timeMs": 900, "checkpoints": 2, "respawns": 0}}
        self.candidate = {"id": 1, "map": 2, "replaySha256": "r", "simSha256": "s", "data": {
            "mapUid": "uid", "splits": [400, 900], "declaredSplits": [400, 900], "respawns": 0}}
        self.server = {"status": "valid", "timeMs": 900, "checkpoints": 2, "respawns": 0,
                       "raw": {"MapUid": "uid"}}

    def report(self, times=(400, 900)):
        row = compare.report(self.reference, self.candidate, self.server, list(times))
        return row["gearboxMatchesServer"], row["recordingMatchesServer"]

    def test_which_side_differs(self):
        self.assertEqual(self.report(), (True, True))
        self.candidate["data"]["declaredSplits"] = [402, 900]
        self.assertEqual(self.report(), (True, False))
        self.candidate["data"].update(splits=[402, 900])
        self.assertEqual(self.report(), (False, False))
        self.candidate["data"].update(declaredSplits=[400, 900])
        self.assertEqual(self.report(), (False, True))

    def test_countdown_crossing_is_signed_but_still_compared(self):
        data = self.candidate["data"]
        data.update(splits=[2**32 - 181, 900], declaredSplits=[-181, 900])
        self.assertEqual(self.report([-181, 900]), (True, True))
        # 225830 on 4691: Gearbox agrees with the recording, not with the server's countdown.
        data.update(splits=[4294965715, 900], declaredSplits=[-1581, 900])
        self.assertEqual(self.report([-181, 900]), (False, False))
        row = compare.report(self.reference, self.candidate, self.server, [-181, 900])
        self.assertEqual(row["gearboxMs"], [-1581, 900])

    def test_respawn_difference_is_not_a_match(self):
        self.candidate["data"]["respawns"] = 1
        self.assertEqual(self.report(), (False, True))

    def test_inputs_must_agree(self):
        for side, key, value in (
            (self.server, "timeMs", 901), (self.server, "respawns", 1), (self.server, "status", "dnf"),
            (self.server, "raw", {"MapUid": "other"}), (self.candidate, "replaySha256", "x"),
            (self.candidate, "map", 3), (self.candidate, "data", {"error": "open"}),
        ):
            with self.subTest(key=key, value=value):
                saved = copy.deepcopy(side)
                side[key] = value
                with self.assertRaises(ValueError):
                    self.report()
                side.update(saved)
        for times in ([], [900], [400, 899], [100, 400, 900]):
            with self.subTest(times=times), self.assertRaises(ValueError):
                self.report(times)

    def test_preflight_rejects_terminal_errors_and_wrong_builds(self):
        for bad in ({"error": "server_error"}, {"status": "dnf"},
                    {"status": "valid", "serverSha256": "wrong"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compare.validate_inputs({**self.reference, "server": bad}, self.candidate)
        self.candidate["data"]["mapUid"] = "other"
        with self.assertRaises(ValueError):
            compare.validate_inputs(self.reference, self.candidate)

    def test_crossings(self):
        self.assertEqual(compare.crossings(trace([400, 900])), [400, 900])
        self.assertEqual(compare.crossings(trace([400, 900], segment=(1, 2600))), [400, 900])

    def test_incomplete_or_inconsistent_trace(self):
        good = trace([400, 900])
        moved = trace([400])[:-1] + trace([900], start=2210)
        wrong = copy.deepcopy(good)
        wrong[1]["ms"][0] += 1
        crashed = [*good[:-1], {"event": "end", "exitCode": None}]
        error = [{"event": "error", "text": "x"}, *good[1:]]
        for events in ([], good[:-1], good[1:], moved, wrong, crashed, error):
            with self.subTest(events=events), self.assertRaises(ValueError):
                compare.crossings(events)


if __name__ == "__main__":
    unittest.main()
