import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from tmtasengine import pr_summary
from tmtasengine.pr_summary import compare, main, render


def run(time=1000, **extra):
    base = {"mapUid": "u", "declaredMs": 1000, "timeMs": time, "checkpoints": 2, "respawns": 0}
    return {**base, **extra}


def logs(*cases):
    """Each case is (server, before, after)."""
    results, before, after = [], [], []
    for rid, (server, old, new) in enumerate(cases, 1):
        server = {"status": "valid", "serverSha256": "f" * 64, **server}
        results.append(
            {
                "replayId": rid,
                "mapId": 70 + rid,
                "mapUid": "u",
                "declaredMs": 1000,
                "replaySha256": f"{rid:064x}",
                "server": server,
            }
        )
        before.append({"id": rid, "map": 70 + rid, "data": old})
        after.append({"id": rid, "map": 70 + rid, "data": new})
    return results, before, after


ERROR = {"error": "panicked at /home/someone/secret.rs"}


class SummaryTests(unittest.TestCase):
    def one(self, *case):
        return compare(*logs(case))[0]

    def test_qualifying_fixes(self):
        for before in (run(1001), run(None), run(respawns=1), run(checkpoints=1), ERROR):
            with self.subTest(before=before):
                item = self.one(run(), before, run())
                self.assertTrue(item["qualifies"])
                self.assertFalse(item["regression"])
        self.assertFalse(self.one(run(), run(), run())["qualifies"])
        self.assertFalse(self.one(run(), run(1001), run(1002))["qualifies"])
        self.assertFalse(self.one(run(), run(mapUid="x"), run())["qualifies"])
        self.assertFalse(self.one(run(), run(declaredMs=9), run())["qualifies"])

    def test_excluded_baseline_errors_cannot_qualify(self):
        for error in (
            "identity", "replay_error", "transient", "Error: map UID mismatch",
            "ambiguous driver", "decode controls", "open game packs", "timed out",
        ):
            with self.subTest(error=error):
                item = self.one(run(), {"error": error}, run())
                self.assertFalse(item["qualifies"])
                self.assertIn("Excluded baseline", item["reason"])
        for error in ("adapter_error", "Gearbox exit -6"):
            self.assertTrue(self.one(run(), {"error": error}, run())["qualifies"])

    def test_server_exclusions_are_distinct(self):
        for server, after, reason in (
            (run(1005, status="invalid"), run(1005), "Server time differs from declared"),
            (run(status="invalid"), run(), "Server rejection"),
            (run(None, status="dnf", respawns=None), run(None), "Server DNF"),
        ):
            with self.subTest(reason=reason):
                item = self.one(server, run(1001), after)
                self.assertEqual((item["qualifies"], item["reason"]), (False, reason))
                self.assertIn(reason, render([item]))

    def test_regressions(self):
        dnf = run(None, status="dnf")
        for server, before, after in (
            (run(), run(), run(1001)),
            (run(1005, status="invalid"), run(1005), run(1004)),
            (dnf, run(None), run()),
            (dnf, run(None), run(None, checkpoints=1)),
            (dnf, run(None), run(None, respawns=1)),
            (run(), run(1001), ERROR),
        ):
            with self.subTest(before=before, after=after):
                self.assertTrue(self.one(server, before, after)["regression"])
        self.assertFalse(self.one(run(), ERROR, dict(ERROR))["changed"])
        unknown = run(None, status="dnf", checkpoints=None, respawns=None)
        self.assertFalse(self.one(unknown, run(None), run(None, checkpoints=1))["regression"])

    def test_conflicting_listing_cannot_qualify_or_hide_a_regression(self):
        server = run(mapUid="old")
        for after, lost in (
            (run(mapUid="old"), False),
            (run(1001, mapUid="old"), True),
            (run(None, mapUid="old"), True),
            (run(), True),
            (ERROR, True),
        ):
            with self.subTest(after=after):
                item = self.one(server, run(mapUid="old"), after)
                self.assertEqual((item["qualifies"], item["regression"]), (False, lost))
        item = self.one(server, run(1001, mapUid="old"), run(mapUid="old"))
        self.assertFalse(item["qualifies"] or item["regression"])

    def test_split_changes_in_exact_runs_are_diagnostics(self):
        good = run(splits=[400, 1000], declaredSplits=[400, 1000])
        bad = run(splits=[417, 1000], declaredSplits=[400, 1000])
        worse = run(splits=[450, 1000], declaredSplits=[400, 1000])
        for before, after, text in (
            (good, bad, "splits no longer match the recording"),
            (bad, good, "splits now match the recording"),
            (bad, worse, "splits changed"),
        ):
            with self.subTest(text=text):
                item = self.one(run(), before, after)
                self.assertFalse(item["qualifies"] or item["regression"])
                self.assertEqual(item["reason"], f"Already exact, {text}")
                self.assertIn(text, render([item]))
        self.assertEqual(self.one(run(), good, good)["reason"], "Already exact")

    def test_wrapped_countdown_split(self):
        def early(ms):
            return run(splits=[ms, 1000], declaredSplits=[-1530, 1000])

        # The same time as u32 and i32 is no change. A real 9 ms move still is.
        for before, after, reason in (
            (4294965766, -1530, "Already exact"),
            (4294965766, 4294965775, "Already exact, splits no longer match the recording"),
            (4294965775, 4294965766, "Already exact, splits now match the recording"),
        ):
            with self.subTest(before=before, after=after):
                item = self.one(run(), early(before), early(after))
                self.assertEqual(item["reason"], reason)
                self.assertFalse(item["qualifies"] or item["regression"])

    def test_markdown_has_every_id_and_no_raw_errors(self):
        data = logs((run(), ERROR, run()), (run(), run(), run()), (run(), run(), ERROR))
        text = render(compare(*data))
        self.assertIn("| 1 | 71 | 1000 | 1000 / 2 / 0 | error | 1000 / 2 / 0 |", text)
        self.assertIn("Regressions: **1** (3)", text)
        self.assertIn("\n1, 2, 3\n", text)
        self.assertNotIn("panicked", text)
        self.assertNotIn("/home", text)

    def test_incomparable_inputs_are_rejected(self):
        good = logs((run(), run(1001), run()), (run(), run(), run()))
        edits = {
            "missing candidate": lambda d: d[2].pop(),
            "extra baseline": lambda d: d[1].append({"id": 9, "map": 9, "data": run()}),
            "repeated ID": lambda d: d[2].append(d[2][0]),
            "different map": lambda d: d[2][0].update(map=5),
            "different file": lambda d: d[1][0].update(replaySha256="a" * 64),
            "partial hashes": lambda d: d[1][0].update(replaySha256=d[0][0]["replaySha256"]),
            "missing adapter hash": lambda d: d[2][0].update(simSha256="b" * 64),
            "mixed builds": lambda d: [r.update(simSha256=c * 64) for r, c in zip(d[1], "ab")],
            "repeated hash": lambda d: d[0][1].update(replaySha256=d[0][0]["replaySha256"]),
            "missing hash": lambda d: d[0][0].pop("replaySha256"),
            "missing data": lambda d: d[2][0].pop("data"),
            "missing time": lambda d: d[2][0]["data"].pop("timeMs"),
            "missing respawns": lambda d: d[1][0]["data"].pop("respawns"),
            "missing server": lambda d: d[0][0].pop("server"),
            "other server": lambda d: d[0][0]["server"].update(serverSha256="e" * 64),
        }
        for name, edit in edits.items():
            with self.subTest(name=name):
                data = copy.deepcopy(good)
                edit(data)
                with self.assertRaises(ValueError):
                    compare(*data)

    def test_size_limit(self):
        report = compare(*logs(*[(run(), run(1001), run())] * 3000))
        with self.assertRaisesRegex(ValueError, "limit"):
            render(report)

    def test_command(self):
        def call(data, *options):
            with tempfile.TemporaryDirectory() as tmp:
                paths = [Path(tmp) / name for name in "abc"]
                for path, rows in zip(paths, data, strict=True):
                    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    return main([*map(str, paths), *options]), out.getvalue()

        fixes = [(run(), run(1001), run())] * 5
        code, text = call(logs(*fixes), "--base", "a" * 40, "--head", "b" * 40)
        self.assertEqual(code, 0)
        self.assertIn("`" + "b" * 40 + "`", text)
        self.assertLess(len(text), pr_summary.LIMIT)
        self.assertEqual(call(logs(*fixes[:1]))[0], 0)
        self.assertEqual(call(logs((run(), run(), run())))[0], 1)
        self.assertEqual(call(logs(*fixes[:4]), "--minimum", "5")[0], 1)
        self.assertEqual(call(logs(*fixes, (run(), run(), run(1001))))[0], 1)
        data = logs(*fixes)
        data[2].pop()
        self.assertEqual(call(data), (2, ""))


if __name__ == "__main__":
    unittest.main()
