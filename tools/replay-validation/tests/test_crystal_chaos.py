"""Offline regression checks. Every program the script starts is a stand-in."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = "tools/crystal_chaos/run.sh"
ROW = {"MapUid": "uid", "IsValid": True,
       "ValidatedResult": {"Time": 1700, "NbCheckpoints": 2, "NbRespawns": 1}}
LAYER = {"from": -0.05000000074505806, "to": 0.20000000298023224, "seed": 3041934647,
         "draws": 731, "first": ["0x3e3784a2"]}


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The script writes below the current folder, so run it from another one.
        self.root = root = Path(tmp.name)
        self.out = root / ".cache/crystal_chaos/1"
        (root / "tools").symlink_to(Path("tools").resolve())
        (root / "1.Replay.Gbx").touch()
        (root / "bin").mkdir()

    def script(self, name, text):
        (self.root / name).write_text("#!/bin/sh\n" + text)
        (self.root / name).chmod(0o755)

    def stand_ins(self, plain=(ROW,), traced=(ROW,), layers=(LAYER,), status=0):
        """Replace the build pin, the namespace, the server and GDB. layers=None is a failed trace."""
        for name, rows in (("plain", plain), ("traced", traced)):
            (self.root / name).write_text(json.dumps(rows))
        self.script("server", f"touch '{self.root}/started'\ncat '{self.root}/plain'\n")
        self.script("bin/sha256sum", "exit 0\n")
        self.script("bin/unshare", "while [ \"$1\" != private ]; do shift; done; shift; exec \"$@\"\n")
        trace = f"cat '{self.root}/traced' >../traced.json\n"
        if layers is not None:
            (self.root / "layers").write_text("".join(json.dumps(x) + "\n" for x in layers))
            trace += f"cp '{self.root}/layers' ../layers.jsonl\n"
        self.script("bin/gdb", f"{trace}exit {status}\n")

    def launch(self):
        return subprocess.run(["bash", RUN, "server", ".", "1.Replay.Gbx"], cwd=self.root, capture_output=True,
                              env={"PATH": f"{self.root}/bin:/usr/bin:/bin"}, text=True)

    def rejects(self, message="", **stand_ins):
        self.stand_ins(**stand_ins)
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertIn("Failed, see the logs", result.stderr)
        self.assertNotIn("chaos layers applied", result.stdout)

    def test_report(self):
        self.stand_ins()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out / "report.txt").read_text(),
                         "map uid valid Time 1700 NbCheckpoints 2 NbRespawns 1\n"
                         "from -0.0500000007 to 0.200000003 seed 3041934647 draws 731 0x3e3784a2\n"
                         "1 chaos layers applied\n")
        # The same replay is never written twice.
        self.assertIn("File exists", self.launch().stderr)

    def test_rejected_run_without_layers_is_still_a_result(self):
        rows = [{"MapUid": "uid", "IsValid": False, "ValidatedResult": None}]
        self.stand_ins(plain=rows, traced=rows, layers=())
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out / "report.txt").read_text(), "map uid rejected\n0 chaos layers applied\n")

    def test_unreadable_replay_is_not_a_map_without_layers(self):
        self.rejects("no verdict", plain=(), traced=(), layers=())

    def test_tracing_must_not_change_the_verdict(self):
        self.rejects("changed the server's verdict", traced=({**ROW, "IsValid": False},))

    def test_incomplete_trace(self):
        self.rejects(layers=None)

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


if __name__ == "__main__":
    unittest.main()
