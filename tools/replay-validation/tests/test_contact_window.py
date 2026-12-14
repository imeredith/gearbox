"""Offline regression checks. No server, game files or builds are needed."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.contact_window import instrument
from tools.contact_window.compare import compare, main

ONE = 0x3F800000
RUN = "tools/contact_window/run.sh"


def contact(center, t=17_512_000_000):
    return dict(k="contact", t=t, i=4, point=[ONE], other=dict(slot=42, center=[center]))


class CompareTest(unittest.TestCase):
    def run_main(self, server, gearbox):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, rows in (("server", server), ("gearbox", gearbox)):
                path = Path(tmp) / name
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                paths.append(str(path))
            with contextlib.redirect_stdout(io.StringIO()) as output:
                status = main(*paths)
        return status, output.getvalue()

    def test_names_the_obstacle_at_the_first_difference(self):
        body = dict(k="body", t=0, slot=42, path="Turnstile", modifier="Level2")
        status, output = self.run_main([contact(ONE)], [body, contact(0)])
        self.assertEqual(status, 1)
        self.assertIn("17512 ms contact 4 other.center[0]  server 1.0  Gearbox 0.0", output)
        self.assertIn("body 42 Turnstile Level2", output)

    def test_equal_records_pass_and_signed_zero_differs(self):
        self.assertEqual(self.run_main([contact(ONE)], [contact(ONE)])[0], 0)
        self.assertEqual(len(compare([contact(0)], [contact(0x80000000)])), 1)

    def test_missing_records_and_other_times_differ(self):
        self.assertEqual(compare([contact(ONE)] * 2, [contact(ONE)])[0][1:], ("records", 2, 1))
        self.assertEqual(compare([contact(ONE)], [contact(ONE, t=17_514_000_000)])[0][1], "record")

    def test_contact_count_is_named_and_ends_the_comparison(self):
        rows = [dict(k="enter", t=0, n=n, weights=[0] * n) for n in (1, 2)]
        self.assertEqual([found[1:] for found in compare([rows[0], contact(0)], [rows[1], contact(ONE)])],
                         [("n", 1, 2), ("weights[1]", "nothing", 0.0)])

    def test_unusable_captures_are_not_a_difference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capture"
            for text in ("", '{"k": "contact"'):
                path.write_text(text)
                result = subprocess.run([sys.executable, "-m", "tools.contact_window.compare", path, path],
                                        capture_output=True)
                self.assertEqual(result.returncode, 2)


class RunTest(unittest.TestCase):
    def test_changed_source_stops_the_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mod.rs"
            path.write_text("a\nb\n")
            instrument.insert(path, ("a\n", "log\n", "b\n"))
            self.assertEqual(path.read_text(), "a\nlog\nb\n")
            for text in ("b\n", "a\nb\na\nb\n"):
                path.write_text(text)
                with self.assertRaises(SystemExit):
                    instrument.insert(path, ("a\n", "log\n", "b\n"))
                self.assertEqual(path.read_text(), text)

    def test_another_server_build_never_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            # The script writes below the current folder, so run it from a stand-in.
            root = Path(tmp)
            (root / "tools").symlink_to(Path("tools").resolve())
            subprocess.run(["git", "init", "-q", root], check=True)
            server, marker = root / "server", root / "started"
            server.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
            server.chmod(0o755)
            for name in ("1.Replay.Gbx", "saved.probe"):
                (root / name).touch()
            args = ["bash", RUN, server, root, root, "1.Replay.Gbx", "10", "20", "saved.probe"]

            def run():
                return subprocess.run(args, cwd=root, env={"PATH": "/usr/bin:/bin", "GEARBOX": tmp},
                                      capture_output=True, text=True)

            result = run()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAILED", result.stdout)
            self.assertFalse(marker.exists())
            self.assertFalse((root / ".cache/contact_window/1-10-20/server.log").exists())
            # The same window is never written twice.
            self.assertIn("File exists", run().stderr)


if __name__ == "__main__":
    unittest.main()
