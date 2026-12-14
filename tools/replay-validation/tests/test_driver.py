"""Driver selection checks without game files. TM_TEST_GEARBOX also runs the Rust selection tests."""

import copy
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tmtasengine import benchmark
from tools.driver import build, report

GATE = "replay.ghosts.len() == 1 && replay.ghosts[0].inputs.len() == 1"
STREAMS = [{"startMs": 162990, "offsetMs": -1510, "version": 12, "ticks": 2035},
           {"startMs": 144170, "offsetMs": -1530, "version": 12, "ticks": 1882}]


def ghost(time=-1, score=0, respawns=-1, streams=STREAMS[:1]):
    return {"timeMs": time, "score": score, "respawns": respawns, "streams": streams}


def case(*ghosts, selected, loaded=True, valid=True):
    result = {"Time": 18710, "NbCheckpoints": 15, "NbRespawns": 0}
    rows = [{"MapUid": "uid", "IsValid": valid, "ValidatedResult": result if loaded else None,
             "Desc": "incomplete race\n"}]
    trace = {"ghosts": list(ghosts), "selected": [selected],
             "loaded": [{"ghost": selected, "stream": 0}] if loaded else []}
    return rows, copy.deepcopy(rows), trace


def run(**changes):
    driver = {"ghost": 0, "stream": 0, "ghosts": 1, "streams": 2, "eligible": [0], "rule": "only candidate"}
    data = {"mapUid": "uid", "timeMs": 18710, "checkpoints": 15, "respawns": 0, "driver": driver}
    return {**data, **changes}


class BuildTests(unittest.TestCase):
    def test_official_gates_stay_closed_and_only_the_copies_select(self):
        for path in build.ADAPTERS.values():
            official = (benchmark.ROOT / path).read_text()
            self.assertEqual(official.count(f'ensure!({GATE}, "ambiguous driver");'), 1)
            copied = build.driver_source(official)
            self.assertNotIn(GATE, copied)
            self.assertIn("select::driver(&mut replay, &bytes, traced)?", copied)
            # Playback is the official one, from opening the world to reporting the finish.
            start, end = "let mut session = ", "        json!({\n"
            self.assertEqual(official.partition(start)[2].partition(end)[0],
                             copied.partition(start)[2].partition(end)[0])

    def test_a_changed_official_adapter_stops_the_build(self):
        source = (benchmark.ROOT / build.ADAPTERS["driver-sim"]).read_text()
        for changed in (source.replace("ambiguous driver", "two drivers"), source + source):
            with self.assertRaisesRegex(ValueError, "official adapter changed"):
                build.driver_source(changed)

    @unittest.skipUnless(os.getenv("TM_TEST_GEARBOX"), "set TM_TEST_GEARBOX to a Gearbox checkout")
    def test_selection(self):
        with patch.dict(os.environ, {"CARGO_INCREMENTAL": "0"}):
            build.build(Path(os.environ["TM_TEST_GEARBOX"]), test=True)


class ReportTests(unittest.TestCase):
    def test_two_streams_load_the_first(self):
        lines = report.report(*case(ghost(18710, 4, 0, STREAMS), selected=0), run())
        self.assertIn("stream 0: offset -1510 ticks 2035, simulated", lines)
        self.assertIn("stream 1: offset -1530 ticks 1882, not simulated", lines)
        self.assertIn("same driver", lines[-1])

    def test_any_result_makes_a_ghost_possible(self):
        ghosts = [ghost(), ghost(5, streams=[]), ghost(5, streams=[{**STREAMS[0], "ticks": 0}]),
                  ghost(respawns=0), ghost(score=1), ghost(5)]
        self.assertEqual(report.possible(ghosts), [3, 4, 5])
        # 224087: an unfinished ghost with a respawn count comes before the finished ones.
        lines = report.report(*case(*ghosts, selected=3, loaded=False, valid=False))
        self.assertEqual(lines[-1], "map uid rejected incomplete race")

    def test_contradicting_traces_fail(self):
        for change, message in (
            (lambda p, t, x: t[0].update(IsValid=False), "changed the server's verdict"),
            (lambda p, t, x: x.update(selected=[1]), "first possible"),
            (lambda p, t, x: x.update(selected=[None]), "first possible"),
            (lambda p, t, x: x.update(selected=[0, 0]), "one selection"),
            (lambda p, t, x: x["loaded"][0].update(stream=1), "unexpected streams"),
            (lambda p, t, x: x["loaded"][0].update(ghost=1), "unexpected streams"),
            (lambda p, t, x: (p.clear(), t.clear()), "no verdict"),
        ):
            records = case(ghost(18710), ghost(18000), selected=0)
            change(*records)
            with self.assertRaisesRegex(ValueError, message):
                report.report(*records)

    def test_an_adapter_with_another_driver_or_finish_fails(self):
        driver = run()["driver"]
        for changes, message in (
            ({"driver": {**driver, "ghost": 1}}, "another driver"),
            ({"driver": {**driver, "stream": 1}}, "another driver"),
            ({"driver": {**driver, "ghosts": 2}}, "other ghosts"),
            ({"driver": {**driver, "eligible": [0, 1]}}, "other ghosts"),
            ({"timeMs": None}, "timeMs"), ({"checkpoints": 14}, "checkpoints"),
            ({"respawns": 1}, "respawns"), ({"mapUid": "other"}, "map UID"),
        ):
            with self.assertRaisesRegex(ValueError, message):
                report.report(*case(ghost(18710, 4, 0, STREAMS), selected=0), run(**changes))


if __name__ == "__main__":
    unittest.main()
