import io
import json
import unittest

from tmtasengine import archive_alerts as alerts


class ArchiveAlerts(unittest.TestCase):
    def kinds(self, **changes):
        row = dict(mapId=1, replayId=2, regression=False, qualifies=False, retry=False,
                   disposition="exact", candidateVerdict="exact",
                   candidate={"declaredSplits": [12, 30], "splits": [12, 30]})
        return [f["kind"] for f in alerts.findings({**row, **changes})]

    def test_gain_with_baseline_error_and_recorded_split_difference(self):
        self.assertEqual(self.kinds(), [])
        self.assertEqual(self.kinds(disposition="adapter_error", qualifies=True,
                                    candidate={"declaredSplits": [12, 30], "splits": [13, 30]}),
                         ["gain", "split_difference"])
        self.assertEqual(self.kinds(candidate={}), ["missing_splits"])

    def test_wrapped_countdown_crossing(self):
        # On 4691 the car starts inside CP1. Gearbox logs -1581 as 4294965715.
        row = dict(mapId=4691, replayId=225830, regression=False, qualifies=False, retry=False,
                   disposition="exact", candidateVerdict="exact",
                   candidate={"declaredSplits": [-1581, 9610, 16694],
                              "splits": [4294965715, 9610, 16694]})
        self.assertEqual(list(alerts.findings(row)), [])
        # 108005 saved -1530 and Gearbox computes -1521. That 9 ms difference is real.
        row["candidate"] = {"declaredSplits": [-1530, 9598, 16416],
                            "splits": [4294965775, 9598, 16416]}
        self.assertEqual(list(alerts.findings(row)), [
            {"kind": "split_difference", "saved": [-1530, 9598, 16416],
             "actual": [-1521, 9598, 16416]}])
        self.assertEqual(row["candidate"]["splits"][0], 4294965775)  # The logged row stays raw.

    def test_controls_and_errors(self):
        for state in ("dnf", "rejected", "server_time_mismatch", "unsupported_vehicle"):
            self.assertEqual(self.kinds(disposition=state, candidate={}), [])
            self.assertEqual(self.kinds(disposition=state, regression=True), ["regression"])
        self.assertEqual(self.kinds(disposition="adapter_error", candidateVerdict="error"),
                         ["adapter_error"])
        self.assertEqual(self.kinds(disposition="metadata_error", retry=True), ["metadata_error"])
        self.assertEqual(self.kinds(disposition="mismatch", candidateVerdict="no_gearbox_finish"),
                         ["mismatch"])

    def test_map_stages(self):
        for stage in ("ok", "skipped"):
            self.assertEqual(list(alerts.findings({"stage": stage})), [])
        for stage in ("uid_mismatch", "prepare", "map"):
            self.assertEqual(list(alerts.findings({"stage": stage, "error": "x"})),
                             [{"kind": stage, "error": "x"}])

    def test_changed_time_control_can_expose_a_missed_finish(self):
        # 135897 on 56633 passes validation at 47490 ms, faster than the
        # saved 47571 ms. A build that stops after CP6 still needs attention.
        control = dict(disposition="server_time_mismatch", baselineVerdict="mismatch")
        for verdict in ("no_gearbox_finish", "mismatch", "error"):
            self.assertEqual(self.kinds(**control, candidateVerdict=verdict),
                             ["server_time_mismatch"])
        self.assertEqual(self.kinds(**control, candidateVerdict="exact"), [])
        self.assertEqual(self.kinds(**control, candidateVerdict="error", regression=True),
                         ["regression"])
        for state in ("dnf", "rejected"):
            self.assertEqual(self.kinds(disposition=state, candidateVerdict="mismatch"), [])

    def test_follow_only_complete_lines(self):
        row = json.dumps({"mapId": 9, "stage": "prepare", "error": "a" * 5000}).encode()
        for history in (b"", row + b"\n"):
            stream = io.BytesIO(history + row)
            alerts.skip_history(stream)
            self.assertEqual(list(alerts.read_complete(stream)), [])
            offset = stream.tell()
            stream.seek(0, 2)
            stream.write(b"\n")
            stream.seek(offset)
            self.assertEqual([r["mapId"] for r in alerts.read_complete(stream)], [9])
            self.assertEqual(list(alerts.read_complete(stream)), [])

    def test_skip_history_at_complete_line(self):
        stream = io.BytesIO(b'{"mapId":42,"stage":"map"}\n')
        alerts.skip_history(stream)
        self.assertEqual(list(alerts.read_complete(stream)), [])
