"""Offline regression checks. No server, game files or builds are needed."""

import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tools.waypoint_spawn.compare import IDENTITY, Invalid, main

RUN = "tools/waypoint_spawn/run.sh"
# The start and a checkpoint of map 54158, from the TMT-157 trace.
START = ["3f800000", "00000000", "00000000", "00000000", "3f800000", "80000000",
         "80000000", "00000000", "3f800000", "41800000", "00000000", "41400000"]
CHECK = ["bf800000", "80000000", "b3bbbd2e", "00000000", "3f800000", "80000000",
         "33bbbd2e", "00000000", "bf800000", "41800000", "00000000", "41c00000"]
OTHER = START[:9] + ["42000000", "41200000", "c1400000"]


def spawn_layers(pose, *before):
    light = {"refs": 2, "records": 2}
    return [*({"kind": k, "enabled": 1, **(light if k == 18 else {})} for k in before),
            {"kind": 15, "enabled": 1, "bits": pose[9:] + ["00000000"] * 3}, {"kind": 0, "enabled": 1}]


def lookup(pose, *before, found=1):
    if not found:
        return {"event": "item", "at": "c0c01e", "found": 0, "pose": list(IDENTITY),
                "layers": [{"kind": 0, "enabled": 1}]}
    return {"event": "item", "at": "c0c01e", "found": 1, "pose": pose, "layers": spawn_layers(pose, *before)}


def server(*events):
    items = sum(e.get("event") == "item" for e in events)
    blocks = sum(e.get("event") == "block" for e in events)
    return [*events, {"event": "end", "items": items, "blocks": blocks}]


def item(path, tag, pose=None, error=None):
    row = {"path": path, "tag": tag}
    row.update({"pose": pose} if error is None else {"error": error})
    return row


def gearbox(*items, blocks=0):
    return [{"mapUid": "uid", "embeddedFiles": len(items), "embeddedBlocks": blocks}, *items,
            {"done": True, "items": len(items)}]


class CompareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, rows):
        path = self.root / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def compare(self, server_rows, gearbox_rows):
        a, b = self.write("server.jsonl", server_rows), self.write("gearbox.jsonl", gearbox_rows)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = main(a, b)
        return status, output.getvalue()

    def test_every_waypoint_looked_up(self):
        status, output = self.compare(
            server(lookup(START, 0, 18, 0), lookup(None, found=0), lookup(CHECK, 0, 14)),
            gearbox(item("a\\CH-StartT.Item.Gbx", "Spawn", START), item("b\\CP.Item.Gbx", "Checkpoint", CHECK),
                    item("c\\Deco.Item.Gbx", None, list(IDENTITY))))
        self.assertEqual(status, 0, output)
        self.assertIn("covered Spawn CH-StartT.Item.Gbx: pose returned by 1 lookups, layers [0,18,0,15,0]", output)
        self.assertIn("server: 3 item spawn lookups, 2 with a spawn, 2 distinct poses", output)
        self.assertIn("layer kinds before the spawn layer: 0 x3, 14 x1, 18 x1", output)
        self.assertIn("2 of 2 distinct Gearbox waypoint poses looked up by the server, 0 problems", output)

    def test_missing_waypoint_fails(self):
        status, output = self.compare(server(lookup(START)),
                                      gearbox(item("s.Item.Gbx", "Spawn", START), item("c.Item.Gbx", "Checkpoint", CHECK)))
        self.assertEqual(status, 1)
        self.assertIn("MISSING Checkpoint c.Item.Gbx", output)

    def test_signed_zero_is_another_pose(self):
        zero = START[:5] + ["00000000"] + START[6:]
        status, output = self.compare(server(lookup(START)), gearbox(item("s.Item.Gbx", "Spawn", zero)))
        self.assertEqual(status, 1)
        self.assertIn("MISSING", output)
        self.assertIn("EXTRA server spawn, 1 lookups", output)

    def test_extra_server_spawn_fails(self):
        status, output = self.compare(server(lookup(START), lookup(OTHER)), gearbox(item("s.Item.Gbx", "Spawn", START)))
        self.assertEqual(status, 1)
        self.assertIn("EXTRA server spawn, 1 lookups, layers [15,0], that no Gearbox item has: "
                      + " ".join(OTHER), output)

    def test_non_waypoint_item_pose_is_reported_not_failed(self):
        status, output = self.compare(server(lookup(START), lookup(OTHER)),
                                      gearbox(item("s.Item.Gbx", "Spawn", START), item("x\\FakeStart.Item.Gbx", None, OTHER)))
        self.assertEqual(status, 0)
        self.assertIn("server pose of a non-waypoint item: FakeStart.Item.Gbx (1 lookups)", output)

    def test_shared_poses_are_not_attributed(self):
        status, output = self.compare(server(lookup(CHECK), lookup(CHECK)),
                                      gearbox(item("a.Item.Gbx", "Checkpoint", CHECK), item("b.Item.Gbx", "Checkpoint", CHECK)))
        self.assertEqual(status, 0)
        self.assertIn("shared: 2 Gearbox items have the pose matched by 2 lookups, so the lookups can't be told "
                      "apart: a.Item.Gbx, b.Item.Gbx", output)
        self.assertIn("covered Checkpoint a.Item.Gbx: pose returned by 2 lookups, shared with 1 other items", output)
        self.assertIn("1 of 1 distinct Gearbox waypoint poses", output)

    def test_identity_waypoint_is_not_claimed(self):
        status, output = self.compare(server(lookup(START), lookup(None, found=0)),
                                      gearbox(item("s.Item.Gbx", "Spawn", START), item("c.Item.Gbx", "Checkpoint", list(IDENTITY))))
        self.assertEqual(status, 0)
        self.assertIn("not compared Checkpoint c.Item.Gbx: identity", output)
        self.assertIn("1 of 2 distinct", output)

    def test_unreadable_waypoint_fails(self):
        error = "unsupported spawn crystal layer type 18"
        status, output = self.compare(server(lookup(START, 0, 18, 0)), gearbox(item("s.Item.Gbx", "Spawn", error=error)))
        self.assertEqual(status, 1)
        self.assertIn(f"UNREADABLE Spawn s.Item.Gbx: {error}", output)
        self.assertIn("EXTRA server spawn", output)

    def test_unreadable_type_fails(self):
        row = {"path": "s.Item.Gbx", "tagError": "item model without type header", "pose": START}
        status, output = self.compare(server(lookup(START)), gearbox(row))
        self.assertEqual(status, 1)
        self.assertIn("UNREADABLE TYPE s.Item.Gbx", output)

    def test_unreadable_decoration_is_reported(self):
        status, output = self.compare(server(lookup(START)),
                                      gearbox(item("s.Item.Gbx", "Spawn", START), item("d.Item.Gbx", None, error="bad")))
        self.assertEqual(status, 0)
        self.assertIn("1 non-waypoint items have no readable pose", output)

    def test_custom_blocks_are_named_as_not_compared(self):
        status, output = self.compare(server(lookup(START), {"event": "block", "layers": spawn_layers(OTHER)}),
                                      gearbox(item("s.Item.Gbx", "Spawn", START), blocks=1))
        self.assertEqual(status, 0)
        self.assertIn("NOT COMPARED: 1 custom block spawn layer lists", output)

    def test_layer_18_counts(self):
        light = {"kind": 18, "enabled": 1, "refs": 2, "records": 2}
        start = lookup(START)
        start["layers"].insert(0, light)
        status, output = self.compare(server(start), gearbox(item("s.Item.Gbx", "Spawn", START)))
        self.assertEqual(status, 0)
        self.assertIn("server layer 18 (references, records): 2/2 x1", output)

    def test_malformed_inputs_are_not_compared(self):
        good_server, good_gearbox = server(lookup(START)), gearbox(item("s.Item.Gbx", "Spawn", START))
        wrong_pose = lookup(START)
        wrong_pose["pose"] = START[:11]
        upper = lookup(START)
        upper["pose"] = [w.upper() for w in START]
        not_found = lookup(START)
        not_found["found"] = 0
        moved = lookup(START)
        moved["layers"][0]["bits"][0] = "41900000"
        no_spawn_layer = lookup(START)
        no_spawn_layer["layers"] = [{"kind": 0}]
        both = {"path": "s.Item.Gbx", "tag": "Spawn", "pose": START, "error": "x"}
        cases = {
            "empty server": ([], good_gearbox),
            "empty gearbox": (good_server, []),
            "cut server": (good_server[:-1], good_gearbox),
            "cut gearbox": (good_server, good_gearbox[:-1]),
            "no lookups": (server(), good_gearbox),
            "server count": (good_server[:1] + [{"event": "end", "items": 2, "blocks": 0}], good_gearbox),
            "gearbox count": (good_server, good_gearbox[:-1] + [{"done": True, "items": 3}]),
            "no gearbox header": (good_server, good_gearbox[1:]),
            "short pose": (server(wrong_pose), good_gearbox),
            "uppercase pose": (server(upper), good_gearbox),
            "found without spawn layer": (server(no_spawn_layer), good_gearbox),
            "spawn layer without found": (server(not_found), good_gearbox),
            "position not from layer": (server(moved), good_gearbox),
            "unknown event": (server({"event": "memory"}), good_gearbox),
            "pose and error": (good_server, gearbox(both)),
            "not an object": (good_server, [good_gearbox[0], [1], good_gearbox[-1]]),
        }
        for label, (a, b) in cases.items():
            with self.subTest(label):
                with self.assertRaises(Invalid):
                    self.compare(a, b)

    def test_damaged_files_exit_2(self):
        self.write("gearbox.jsonl", gearbox(item("s.Item.Gbx", "Spawn", START)))
        for data in (b"", b"{", b"\xff\xfe", b"[]\n"):
            (self.root / "server.jsonl").write_bytes(data)
            result = subprocess.run([sys.executable, "-m", "tools.waypoint_spawn.compare",
                                     self.root / "server.jsonl", self.root / "gearbox.jsonl"], capture_output=True)
            self.assertEqual(result.returncode, 2, data)
            self.assertIn(b"cannot compare", result.stderr)
        result = subprocess.run([sys.executable, "-m", "tools.waypoint_spawn.compare", self.root / "absent"],
                                capture_output=True)
        self.assertEqual(result.returncode, 2)


class TraceTest(unittest.TestCase):
    def test_only_hardware_breakpoints_and_no_memory_scan(self):
        trace = Path("tools/waypoint_spawn/trace.gdb").read_text()
        self.assertEqual(trace.count("super().__init__("), 1)
        self.assertIn("gdb.BP_HARDWARE_BREAKPOINT", trace)
        # x86-64 has four debug registers: the lookup, its two returns and the block list.
        offsets = re.findall(r"0x[0-9a-f]{6,7}\b", trace.split("class At")[1])
        self.assertEqual(sorted(set(offsets)), ["0x18d9ca0", "0xc0bc00", "0xc0c023", "0xc0cad5"])
        self.assertNotRegex(trace, r"(?m)^\s*t?break\b|execute\(.t?break")
        self.assertNotIn("rw-p", trace)
        self.assertNotIn("tbreak", trace)


@unittest.skipUnless(shutil.which("gdb") and shutil.which("sleep"), "needs gdb and sleep")
class StopTest(unittest.TestCase):
    """Run trace.gdb on a copy of sleep named like the server. Only the marked SIGINT keeps a trace."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copy(shutil.which("sleep"), self.root / "TrackmaniaServer")

    def trace(self, signal=None, marker=True, seconds="30"):
        env = dict(os.environ, OUT=str(self.root / "out"), LIVE=str(self.root / "live"), STOP=str(self.root / "stop"))
        (self.root / "stop").unlink(missing_ok=True)
        (self.root / "out").unlink(missing_ok=True)
        if marker:
            (self.root / "stop").touch()
        gdb = subprocess.Popen(["gdb", "-nx", "-batch", "-x", Path("tools/waypoint_spawn/trace.gdb").resolve(),
                                "--args", "./TrackmaniaServer", seconds], cwd=self.root, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            if signal:
                for _ in range(100):
                    child = subprocess.run(["pgrep", "-P", str(gdb.pid), "-x", "TrackmaniaServe"],
                                           capture_output=True, text=True).stdout.split()
                    if child and (self.root / "live").exists():
                        break
                    time.sleep(0.1)
                else:
                    self.skipTest("gdb didn't start the stand-in")
                time.sleep(1)  # let gdb continue past starti
                os.kill(int(child[0]), signal)
            output, _ = gdb.communicate(timeout=60)
        finally:
            gdb.kill()
        if "ptrace" in output and "not permitted" in output.lower():
            self.skipTest("gdb can't debug a child here")
        return (self.root / "out").read_text() if (self.root / "out").exists() else None, output

    def test_marked_sigint_keeps_the_trace(self):
        out, output = self.trace(signal.SIGINT)
        self.assertEqual(out, '{"event": "end", "items": 0, "blocks": 0}\n', output)

    def test_other_stops_leave_no_trace(self):
        for label, args, reason in (("other signal", dict(signal=signal.SIGUSR1), "stopped by ['SIGUSR1']"),
                                    ("no marker", dict(signal=signal.SIGINT, marker=False), "never sent its SIGINT"),
                                    ("exit", dict(seconds="0"), "stopped by itself")):
            with self.subTest(label):
                out, output = self.trace(**args)
                self.assertIsNone(out, output)
                self.assertIn(reason, output)


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The script writes below the current folder, so run it from another one.
        self.root = root = Path(tmp.name)
        (root / "tools").symlink_to(Path("tools").resolve())
        subprocess.run(["git", "init", "-q", root], check=True)
        (root / "1.Map.Gbx").touch()
        (root / "server").touch()
        (root / "bin").mkdir()

    def script(self, name, text):
        (self.root / name).write_text("#!/bin/sh\n" + text)
        (self.root / name).chmod(0o755)

    def stand_ins(self, server_rows, console="Load succeeds\n"):
        """Replace the build pin, the namespace and the traced server. Nothing real starts."""
        rows = self.root / "trace.jsonl"
        rows.write_text("".join(json.dumps(r) + "\n" for r in server_rows))
        self.script("bin/sha256sum", "exit 0\n")
        self.script("fake-server", f"touch '{self.root}/started'\nmkdir -p Logs\n"
                    f"printf '{console}' >Logs/Console.txt\n"
                    + (f"cp '{rows}' \"$OUT\"\n" if server_rows else ""))
        self.script("bin/unshare", "while [ \"$1\" != private ]; do shift; done; shift\n"
                    f"case \"$2\" in */server.sh) exec sh '{self.root}/fake-server';; esac\nexec \"$@\"\n")

    def launch(self, *builds):
        path = f"{self.root}/bin:/usr/bin:/bin"
        return subprocess.run(["bash", RUN, "server", ".", "1.Map.Gbx", *builds], cwd=self.root,
                              env={"PATH": path, "GEARBOX": str(self.root)}, capture_output=True, text=True)

    def probe(self, name, rows, status=0):
        lines = "".join(json.dumps(r) + "\n" for r in rows)
        self.script(name, f"# usage: waypoint_spawn MAP.Map.Gbx\ncat <<'X'\n{lines}X\nexit {status}\n")

    def test_usage(self):
        result = subprocess.run(["bash", RUN, "server", ".", "1.Replay.Gbx", "x.probe"], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)

    def test_failed_and_partial_probes_never_pass(self):
        root = self.root
        self.stand_ins(server(lookup(START), lookup(CHECK)))
        both = gearbox(item("s.Item.Gbx", "Spawn", START), item("c.Item.Gbx", "Checkpoint", CHECK))
        self.probe("equal.probe", both)
        self.probe("cut.probe", both[:-1])
        self.probe("crash.probe", both, status=101)
        self.probe("short.probe", both[:2] + [{"done": True, "items": 1}])
        self.script("plain.probe", "exit 0\n")

        self.assertIn("isn't a waypoint spawn probe", self.launch("plain.probe").stderr)
        self.assertFalse((root / ".cache").exists())

        result = self.launch("cut.probe", "crash.probe", "short.probe", "equal.probe")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Builds that don't match: cut crash short\n", result.stderr)
        out = root / ".cache/waypoint_spawn/1"
        self.assertIn("cut off", (out / "cut.txt").read_text())
        self.assertTrue((out / "crash.txt").read_text().startswith("PROBE FAILED with exit status 101"))
        self.assertIn("EXTRA server spawn", (out / "short.txt").read_text())
        self.assertIn("2 of 2 distinct", (out / "equal.txt").read_text())
        for gone in ("run", "sim", "target", "tmp"):
            self.assertFalse((out / gone).exists(), gone)

        # The same map is never written twice.
        self.assertIn("File exists", self.launch("equal.probe").stderr)

    def test_incomplete_trace_stops_before_the_probes(self):
        for rows, console in (([], "Load succeeds\n"), (server(lookup(START)), "Loading map\n"),
                              (server(lookup(START)), "Load succeeds\nLoad failed\n")):
            with self.subTest(console=console, rows=bool(rows)):
                for old in (self.root / ".cache", self.root / "probed"):
                    subprocess.run(["rm", "-rf", old], check=True)
                self.stand_ins(rows, console)
                self.script("saved.probe", f"# usage: waypoint_spawn MAP.Map.Gbx\ntouch '{self.root}/probed'\n")
                result = self.launch("saved.probe")
                self.assertEqual(result.returncode, 1)
                self.assertTrue((self.root / "started").exists())
                self.assertFalse((self.root / "probed").exists())

    def test_another_server_build_never_starts(self):
        self.stand_ins(server(lookup(START)))
        (self.root / "bin/sha256sum").unlink()
        (self.root / "saved.probe").write_text("usage: waypoint_spawn MAP.Map.Gbx")
        result = self.launch("saved.probe")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout)
        self.assertFalse((self.root / "started").exists())


if __name__ == "__main__":
    unittest.main()
