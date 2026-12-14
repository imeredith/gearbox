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

    def test_contact_list_before_the_solver(self):
        def step(n, point):
            return [dict(k="list", t=5_000_000, n=n)] + [dict(k="contact", t=5_000_000, i=i, item=7666, point=[point])
                                                         for i in range(n)]

        mesh = dict(k="mesh", t=5_000_000, i=0, size="112-220")
        server = [dict(k="list", t=3_000_000, n=0)] + step(1, ONE)
        status, output = self.run_main(server, server[:1] + step(2, 0) + [mesh])
        self.assertEqual(status, 1)
        self.assertIn("1 server contacts in 2 substeps\n", output)
        self.assertIn("5 ms list n  server 1  Gearbox 2", output)
        self.assertIn("5 ms contact 0 point[0]  server 1.0  Gearbox 0.0", output)
        self.assertIn("5 ms end records  server 3  Gearbox 4", output)
        self.assertIn("5 ms  server 1 contacts  Gearbox 2  equal 0", output)
        self.assertIn("server item 7666\n  Gearbox item 7666 mesh 112-220", output)
        many = [[dict(k=k, t=t, n=1, i=0, point=[point]) for t in range(7) for k in ("list", "contact")]
                for point in (0, ONE)]
        self.assertIn("\n  2 more unequal substeps\n", self.run_main(*many)[1])
        # Later substeps are still counted after a missing contact ends the pairing.
        later = [dict(k="list", t=7_000_000, n=1), dict(contact(ONE, t=7_000_000), i=0)]
        _, output = self.run_main(step(1, ONE) + later, [dict(k="list", t=5_000_000, n=0)] + later)
        self.assertIn("5 ms  server 1 contacts  Gearbox 0  equal 0", output)
        self.assertNotIn("7 ms", output)
        # Item numbers differ between equal runs on some maps, so they are only names.
        renumbered = [{**row, "item": 7668} if row["k"] == "contact" else row for row in server]
        self.assertEqual(self.run_main(server, renumbered + [mesh])[0], 0)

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
    def launch(root, *builds, path="/usr/bin:/bin", options=()):
        args = ["bash", RUN, *options, "server", ".", ".", "1.Replay.Gbx", "10", "20", *builds]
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

    def test_stages_keep_separate_output_and_probes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.stand_in(tmp)
            (root / "bin").mkdir()
            row = '{"k":"list","t":1,"n":0}'
            self.script(root / "bin/sha256sum", "exit 0\n")
            self.script(root / "bin/unshare",
                        f"[ $STAGE != before-solver ] || echo '{row}' >\"$OUT\"\necho '\"IsValid\" : true'\n")
            self.script(root / "solver.probe", '# {"k":"\n')
            self.script(root / "list.probe", f"# \"penetration\":\necho '{row}' >\"$OUT\"\n")

            def run(build, *options):
                return self.launch(root, build, path=f"{root}/bin:/usr/bin:/bin", options=options)

            self.assertIn("logs the solver stage", run("solver.probe", "--before-solver").stderr)
            self.assertIn("logs the before-solver stage", run("list.probe").stderr)
            self.assertFalse((root / ".cache").exists())
            self.assertIn("Run it again with --before-solver", run("solver.probe").stderr)
            result = run("list.probe", "--before-solver")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("0 server contacts in 1 substeps\n1 server records, 0 unequal values\n",
                          (root / ".cache/contact_window/1-10-20-before-solver/list.txt").read_text())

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
