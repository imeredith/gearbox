"""Offline regression checks. Every program the script starts is a stand-in."""

import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

RUN = "tools/input_tail/run.sh"
TRACE = "tools/input_tail/trace.gdb"
ROW = {"MapUid": "uid", "IsValid": True,
       "ValidatedResult": {"Time": 1700, "NbCheckpoints": 2, "NbRespawns": 1}}
HELD = {"race": 1600, "has": 1, "bits": 2, "steer": -0.5, "gas": 1.0, "brake": 0.0}
ZERO = {"race": 1680, "has": 1, "bits": 0, "steer": 0.0, "gas": 0.0, "brake": 0.0}


def trace(*changes, ticks=20):
    return {"ticks": ticks, "first": 1600, "last": 1790, "changes": list(changes)}


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The script writes below the current folder, so run it from another one.
        self.root = root = Path(tmp.name)
        self.out = root / ".cache/input_tail/1"
        (root / "tools").symlink_to(Path("tools").resolve())
        (root / "1.Replay.Gbx").touch()
        (root / "bin").mkdir()

    def script(self, name, text):
        (self.root / name).write_text("#!/bin/sh\n" + text)
        (self.root / name).chmod(0o755)

    def stand_ins(self, plain=(ROW,), traced=(ROW,), result=trace(HELD, ZERO), status=0):
        """Replace the build pin, the namespace, the server and GDB. result=None is a failed trace."""
        for name, rows in (("plain", plain), ("traced", traced)):
            (self.root / name).write_text(json.dumps(rows))
        self.script("server", f"touch '{self.root}/started'\ncat '{self.root}/plain'\n")
        self.script("bin/sha256sum", "exit 0\n")
        self.script("bin/unshare", "while [ \"$1\" != private ]; do shift; done; shift; exec \"$@\"\n")
        # GDB also keeps the window it was given.
        text = f"cat '{self.root}/traced' >../traced.json\necho \"$4\" >../window\n"
        if result is not None:
            (self.root / "trace").write_text(json.dumps(result))
            text += f"cp '{self.root}/trace' ../trace.json\n"
        self.script("bin/gdb", f"{text}exit {status}\n")

    def launch(self, *window):
        return subprocess.run(["bash", RUN, "server", ".", "1.Replay.Gbx", *window], cwd=self.root, capture_output=True,
                              env={"PATH": f"{self.root}/bin:/usr/bin:/bin"}, text=True)

    def rejects(self, message="", **stand_ins):
        self.stand_ins(**stand_ins)
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertIn("Failed, see the logs", result.stderr)
        self.assertNotIn("ticks from", result.stdout)

    def report(self, *window, **stand_ins):
        self.stand_ins(**stand_ins)
        result = self.launch(*window)
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.out / "report.txt").read_text()

    def test_report(self):
        self.assertEqual(self.report(),
                         "map uid valid Time 1700 NbCheckpoints 2 NbRespawns 1\n"
                         "race 1600 hasInput 1 mode 2 bits 0x2 steer -0.500000 gas 1 brake 0\n"
                         "race 1680 hasInput 1 mode 0 bits 0x0 steer 0.000000 gas 0 brake 0\n"
                         "20 ticks from 1600 to 1790\nall zero from 1680\n")
        self.assertEqual((self.out / "window").read_text(), "python FROM, TO = 0, 999999999\n")
        # The same replay is never written twice.
        self.assertIn("File exists", self.launch().stderr)

    def test_window_reaches_gdb(self):
        self.report("1600", "1790")
        self.assertEqual((self.out / "window").read_text(), "python FROM, TO = 1600, 1790\n")

    def test_bad_window_starts_nothing(self):
        self.stand_ins()
        for window in (("x",), ("-1",), ("010",), ("1.5",), ("",), ("2", "1"), ("1", "2", "3"), ("0;quit",)):
            with self.subTest(window):
                self.assertEqual(self.launch(*window).returncode, 2)
                self.assertFalse((self.root / ".cache").exists())

    def test_controls_still_held_are_not_a_release(self):
        self.assertNotIn("all zero", self.report(result=trace(HELD)))

    def test_coasting_is_not_a_release(self):
        # A recorded tick without any control keeps its mode.
        self.assertNotIn("all zero", self.report(result=trace(HELD, {**ZERO, "bits": 2})))

    def test_window_after_the_release_gives_no_release_time(self):
        self.assertTrue(self.report(result=trace(ZERO)).endswith("\nall zero in the whole window\n"))

    def test_rejected_run_without_a_finish_is_still_a_result(self):
        rows = [{"MapUid": "uid", "IsValid": False, "ValidatedResult": None}]
        self.assertTrue(self.report(plain=rows, traced=rows).startswith("map uid rejected\nrace 1600"))

    def test_window_without_ticks(self):
        self.rejects("played no tick", result=trace(ticks=0))

    def test_unreadable_replay(self):
        self.rejects("no verdict", plain=(), traced=())

    def test_tracing_must_not_change_the_verdict(self):
        self.rejects("changed the server's verdict", traced=({**ROW, "IsValid": False},))

    def test_incomplete_trace(self):
        self.rejects(result=None)

    def test_failed_gdb(self):
        self.rejects(status=1)

    @unittest.skipIf(len(Path("/proc/net/dev").read_text().splitlines()) == 3, "only loopback here")
    def test_shared_network_never_starts_the_server(self):
        self.stand_ins()
        # Keep the script's own check but skip the new namespace.
        self.script("bin/unshare", "while [ \"$1\" != bash ]; do shift; done; exec \"$@\"\n")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not isolated", (self.out / "plain.log").read_text())
        self.assertFalse((self.root / "started").exists())

    def test_another_server_build_never_starts(self):
        self.stand_ins()
        (self.root / "bin/sha256sum").unlink()
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout)
        self.assertFalse((self.root / "started").exists())


class TraceTest(unittest.TestCase):
    """Run the GDB script's own Python against a fake process."""

    def play(self, records, first, last, start=5000):
        memory = {}
        registers = {"r12": 0x1000, "r15": 0x2000, "rbp": 0x3000, "r13": 0}

        def read_memory(address, size):
            return memoryview(memory[address][:size])

        frame = SimpleNamespace(read_register=registers.__getitem__)
        gdb = SimpleNamespace(
            Breakpoint=type("Breakpoint", (), {"__init__": lambda *a, **k: None}), BP_HARDWARE_BREAKPOINT=0,
            selected_inferior=lambda: SimpleNamespace(pid=1, read_memory=read_memory),
            selected_frame=lambda: frame,
            events=SimpleNamespace(exited=SimpleNamespace(connect=lambda f: None)))
        scope = {"FROM": first, "TO": last, "open": lambda path: io.StringIO("400000-500000 TrackmaniaServer\n")}
        with mock.patch.dict(sys.modules, gdb=gdb):
            exec(Path(TRACE).read_text().split("\npython\n")[1].split("\nend\n")[0], scope)
        memory[0x1000 + 0x218] = struct.pack("<i", start)
        memory[0x3000 - 0x30] = struct.pack("<I", 1)
        for race, *record in records:
            registers["r13"] = start + race
            memory[0x2000] = struct.pack("<I3f", *record)
            self.assertFalse(scope["Tick"]().stop())
        self.assertEqual(scope["errors"], [])
        return scope["trace"]

    def test_window_is_inclusive_and_repeats_are_dropped(self):
        held, zero = (2, 0.0, 1.0, 0.0), (0, 0.0, 0.0, 0.0)
        ticks = [(race, *(held if race < 30 else zero)) for race in range(-20, 70, 10)]
        result = self.play(ticks, 10, 50)
        self.assertEqual([result[k] for k in ("ticks", "first", "last")], [5, 10, 50])
        self.assertEqual([(c["race"], c["bits"], c["gas"]) for c in result["changes"]], [(10, 2, 1.0), (30, 0, 0.0)])

    def test_ticks_before_the_race_has_a_start_are_ignored(self):
        self.assertEqual(self.play([(10, 2, 0.0, 1.0, 0.0)], 0, 100, start=0)["ticks"], 0)


if __name__ == "__main__":
    unittest.main()
