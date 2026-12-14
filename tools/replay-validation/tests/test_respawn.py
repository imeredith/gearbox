"""Offline regression checks. Only the integration test needs local captures."""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools.respawn import check

CAPTURES = Path(".cache/respawn")


def state(now, gate, start):
    return {"event": "state", "now": now, "gate": gate, "raceStart": start, "ownBuffer": True}


def trace():
    """One skipped countdown press, one counted respawn and one that returned 2."""
    def press(now, value):
        return [{"event": "press", "now": now, "bits": 32},
                {"event": "call", "now": now, "caller": check.GAME_CALL},
                {"event": "return", "now": now, "value": value}]
    return [
        {"event": "recording", "caller": check.INPUT_CALL, "entries": 400, "offsetMs": -1540,
         "presses": [[1, -1530, 32], [254, 1000, 32], [264, 1100, 32], [399, 2450, 32]]},
        state(1010, 0, -1), state(2010, 0, 2200), state(2200, 1, 2200),
        *press(3200, 1), {"event": "count", "now": 3200, "before": 0}, *press(3300, 2),
        {"event": "end", "exitCode": 0, "ticks": 300, "shutPressTicks": 0,
         "bufferMismatches": 0, "lastNow": 4000},
    ]


def rows(respawns=1):
    return [{"IsValid": True, "MapUid": "uid", "ValidatedResult": {
        "Time": 1700, "NbCheckpoints": 2, "NbRespawns": respawns}}]


class RespawnTest(unittest.TestCase):
    def rejects(self, events, plain=None, traced=None):
        plain = plain or rows()
        with self.assertRaises(ValueError):
            check.check(events, plain, traced or plain)

    def test_fate_of_each_press(self):
        self.assertEqual(check.check(trace(), rows(), rows()), (True, ("uid", 1700, 2, 1), [
            (-1530, check.SKIPPED), (1000, "returned 1, counted"), (1100, "returned 2"),
            (2450, "after the simulation")]))

    def test_held_countdown_press(self):
        events = trace()
        events[0]["presses"][0] = [0, -1540, 32]
        self.rejects(events)
        events[-1]["shutPressTicks"] = 118
        self.assertEqual(check.check(events, rows(), rows())[2][0], (-1540, check.HELD))

    def test_every_record_is_needed(self):
        events = trace()
        for i in range(len(events)):
            if events[i] in (state(1010, 0, -1), state(2010, 0, 2200)):
                continue
            with self.subTest(event=events[i]):
                self.rejects(events[:i] + events[i+1:])

    def test_changed_records(self):
        for i, key, value in [
            (0, "caller", "0"), (2, "gate", 1), (3, "ownBuffer", False), (3, "raceStart", 2300),
            (4, "now", 670), (4, "bits", 4096), (5, "caller", "11f2d0a"), (6, "value", 2),
            (7, "before", 1), (10, "value", 1), (11, "exitCode", 1), (11, "bufferMismatches", 1),
            (11, "shutPressTicks", 1),
        ]:
            events = copy.deepcopy(trace())
            events[i][key] = value
            with self.subTest(event=i, key=key):
                self.rejects(events)

    def test_server_result(self):
        self.rejects(trace(), rows(0))
        self.rejects(trace(), rows(), rows(0))
        self.rejects(trace() + [{"event": "error", "text": "x"}])

    @unittest.skipUnless(CAPTURES.is_dir(), "run a local trace first")
    def test_local_captures(self):
        for capture in sorted(CAPTURES.iterdir()):
            with self.subTest(capture=capture.name), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                for name in ("trace.jsonl", "plain.json", "traced.json", "replay.sha256"):
                    (out / name).write_bytes((capture / name).read_bytes())
                with contextlib.redirect_stdout(io.StringIO()):
                    check.main(out)
                events = [json.loads(x) for x in (out / "trace.jsonl").read_text().splitlines()]
                (out / "trace.jsonl").write_text("\n".join(map(json.dumps, events[:-1])))
                with self.assertRaises(ValueError):
                    check.main(out)
