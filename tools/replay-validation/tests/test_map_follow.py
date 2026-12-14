import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.map_load import follow, report


class MapFollowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.probe = self.root / "loader"
        self.probe.write_bytes(b"probe")
        self.log = self.root / "results"
        self.track = self.root / "1.Map.Gbx"
        self.track.write_bytes(b'GBX<ident uid="a"/>')
        self.load = self.enterContext(patch.object(report, "load"))
        self.load.side_effect = lambda rows, *_: list(report.results(
            rows, [f'{r["mapUid"]}\tok\t' for r in rows]
        ))

    def run_check(self, until=None, covered=None, exclusions=()):
        follow.follow(self.root, self.probe, self.root, self.log, exclusions, until, covered)
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_new_and_replaced_files_without_any_replay(self):
        with patch.object(follow, "time") as clock:
            clock.time.return_value = 0

            def publish(delay):
                clock.time.return_value += delay
                if clock.time.return_value == 30:
                    (self.root / "2.Map.Gbx").write_bytes(b'GBX<ident uid="b"/>')
                if clock.time.return_value == 60:
                    self.track.write_bytes(b'GBX<ident uid="c"/>')

            clock.sleep.side_effect = publish
            rows = self.run_check(until=91)
        self.assertEqual([r["parsedUid"] for r in rows], ["a", "b", "c"])
        self.assertEqual(self.load.call_count, 3)
        with self.log.open("ab") as log:
            log.write(b'{"mapId":2')
        self.assertEqual(self.run_check(), rows)
        self.assertEqual(self.load.call_count, 3)
        self.probe.write_bytes(b"different loader")
        with self.assertRaisesRegex(ValueError, "different map loader"):
            self.run_check()

    def test_delegated_batch_only_covers_unchanged_bytes(self):
        covered = self.root / "maps.jsonl"
        covered.write_text(json.dumps({"mapId": 1, "sha256": report.digest(self.track)}))
        self.assertEqual(self.run_check(covered=covered), [])
        self.track.write_bytes(b'GBX<ident uid="new"/>')
        self.assertEqual(self.run_check(covered=covered)[0]["parsedUid"], "new")
        self.load.assert_called_once()

    def test_exclusions_and_uid_conflicts_are_separate_from_failures(self):
        (self.root / "2.Map.Gbx").write_bytes(b'GBX<ident uid="crash"/>')
        (self.root / "3.Map.Gbx").write_bytes(b'GBX<ident uid="u"/><playermodel id="BayCar"/>')
        (self.root / "4.Map.Gbx").write_bytes(b'GBX<ident uid="bad"/>')
        self.load.side_effect = lambda rows, *_: list(report.results(
            rows, ["other\tok\t" if r["mapId"] == 1 else "bad\tprepare\terror" for r in rows]
        ))
        with patch("builtins.print"):
            rows = self.run_check(exclusions=[
                '{"mapId":9,"mapUid":"crash","server":{"error":"crash"}}'
            ])
        self.assertEqual({r["mapId"]: (r["stage"], r["attempts"]) for r in rows}, {
            1: ("uid_mismatch", 2), 2: ("skipped", 0), 3: ("skipped", 0), 4: ("prepare", 2),
        })
        self.assertEqual(self.load.call_count, 2)
        self.assertTrue(all(len(c.args[0]) == 2 for c in self.load.call_args_list))
