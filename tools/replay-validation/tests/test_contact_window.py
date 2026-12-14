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

    def test_empty_gearbox_capture_is_a_difference(self):
        status, output = self.run_main([contact(ONE)], [])
        self.assertEqual(status, 1)
        self.assertIn("17512 ms end records  server 1  Gearbox 0", output)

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

    @staticmethod
    def script(path, text):
        path.write_text("#!/bin/sh\n" + text)
        path.chmod(0o755)

    def stand_in(self, tmp):
        """The script writes below the current folder, so run it from another one."""
        root = Path(tmp)
        (root / "tools").symlink_to(Path("tools").resolve())
        subprocess.run(["git", "init", "-q", root], check=True)
        (root / "1.Replay.Gbx").touch()
        self.script(root / "server", f"touch '{root}/started'\n")
        return root

    @staticmethod
    def launch(root, *builds, path="/usr/bin:/bin"):
        args = ["bash", RUN, "server", ".", ".", "1.Replay.Gbx", "10", "20", *builds]
        return subprocess.run(args, cwd=root, env={"PATH": path, "GEARBOX": str(root)},
                              capture_output=True, text=True)

    def test_failed_and_silent_probes_keep_their_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.stand_in(tmp)
            first, second = (json.dumps(contact(ONE, t), separators=(",", ":")) for t in (1, 2))
            (root / "bin").mkdir()
            # Stand-ins for the build pin and the traced server. Nothing real starts.
            self.script(root / "bin/sha256sum", "exit 0\n")
            self.script(root / "bin/unshare",
                        f"printf '%s\\n' '{first}' '{second}' >\"$OUT\"\necho '\"IsValid\" : true'\n")
            self.script(root / "cut.probe", f"echo '{first}' >\"$OUT\"\nexit 101\n")
            self.script(root / "torn.probe", "printf '{\"k\":\"' >\"$OUT\"\n")
            self.script(root / "silent.probe", "# logs {\"k\":\" only on contact\n")
            self.script(root / "equal.probe", f"printf '%s\\n' '{first}' '{second}' >\"$OUT\"\n")
            self.script(root / "plain.probe", "exit 0\n")

            def run(*builds):
                return self.launch(root, *builds, path=f"{root}/bin:/usr/bin:/bin")

            result = run("plain.probe")
            self.assertIn("isn't a contact window probe", result.stderr)
            self.assertFalse((root / ".cache").exists())

            out = root / ".cache/contact_window/1-10-20"
            result = run("cut.probe", "torn.probe", "silent.probe", "equal.probe")
            self.assertEqual(result.returncode, 1)
            self.assertIn("Failed builds: cut torn\n", result.stderr)
            cut = (out / "cut.txt").read_text()
            self.assertTrue(cut.startswith("PROBE FAILED with exit status 101"))
            self.assertIn("end records  server 2  Gearbox 1", cut)
            self.assertIn("cannot compare", (out / "torn.txt").read_text())
            self.assertIn("end records  server 2  Gearbox 0", (out / "silent.txt").read_text())
            self.assertEqual((out / "equal.txt").read_text(), "2 server records, 0 unequal values\n")
            self.assertTrue((out / "SHA256SUMS").exists())

            out.rename(root / "failed")
            self.assertEqual(run("silent.probe", "equal.probe").returncode, 0)

    def test_another_server_build_never_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.stand_in(tmp)
            (root / "saved.probe").write_text('{"k":"')
            result = self.launch(root, "saved.probe")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAILED", result.stdout)
            self.assertFalse((root / "started").exists())
            self.assertFalse((root / ".cache/contact_window/1-10-20/server.log").exists())
            # The same window is never written twice.
            self.assertIn("File exists", self.launch(root, "saved.probe").stderr)


if __name__ == "__main__":
    unittest.main()
