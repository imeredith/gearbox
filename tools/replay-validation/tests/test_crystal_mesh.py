"""Offline regression checks. No server, game files or builds are needed."""

import contextlib
import io
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.crystal_mesh import instrument
from tools.crystal_mesh.compare import compare, load, main

RUN = "tools/crystal_mesh/run.sh"
A, B, C, E = (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 1.0, 0.0)
QUAD = [A, B, C, E], [(0, 1, 2), (2, 1, 3)]
EMPTY = [], []


def save(folder, *meshes):
    folder.mkdir(parents=True, exist_ok=True)
    for i, (points, faces) in enumerate(meshes):
        data = b"".join(struct.pack("<3f", *p) for p in points) + b"".join(struct.pack("<3I", *f) for f in faces)
        (folder / f"{i}-{len(points)}-{len(faces)}").write_bytes(data)


class CompareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def verdict(self, mesh, *server):
        save(self.root / "server", *server)
        save(self.root / "gearbox", mesh)
        [(_, verdict, other, shared)] = compare(load(self.root / "server"), load(self.root / "gearbox"))
        return verdict, other and other["name"], shared

    def run_main(self, server, gearbox):
        save(self.root / "server", *server)
        save(self.root / "gearbox", *gearbox)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = main(self.root / "server", self.root / "gearbox")
        return status, output.getvalue()

    def test_exact_needs_every_bit(self):
        self.assertEqual(self.verdict(QUAD, EMPTY, QUAD), ("exact", "1-4-2", 2))

    def test_signed_zero_differs(self):
        self.assertEqual(self.verdict(([(-0.0, 0.0, 0.0), B, C, E], QUAD[1]), QUAD), ("differs", "0-4-2", 1))

    def test_vertex_numbers_alone_still_match(self):
        self.assertEqual(self.verdict(([E, C, B, A], [(3, 2, 1), (1, 2, 0)]), QUAD)[0], "renumbered")

    def test_split_vertex_is_not_a_renumbering(self):
        split = [A, B, C, E, B], [(0, 1, 2), (2, 4, 3)]
        self.assertEqual(self.verdict(split, QUAD)[0], "vertex sharing differs")

    def test_equal_counts_can_hide_another_split(self):
        # Both have five vertices, but a different one is doubled.
        first = [A, B, C, E, B], [(0, 1, 2), (2, 4, 3)]
        second = [A, B, C, E, C], [(0, 1, 2), (4, 1, 3)]
        self.assertEqual(self.verdict(first, second)[0], "vertex sharing differs")

    def test_triangle_order_differs(self):
        self.assertEqual(self.verdict((QUAD[0], QUAD[1][::-1]), QUAD), ("order differs", "0-4-2", 2))

    def test_winding_differs(self):
        self.assertEqual(self.verdict((QUAD[0], [(0, 2, 1), (2, 1, 3)]), QUAD), ("differs", "0-4-2", 1))

    def test_nearest_mesh_shares_the_most_triangles(self):
        far = [(9.0, 9.0, 9.0), B, C, E], [(0, 1, 2), (0, 1, 3)]
        bigger = [A, B, C, E], [*QUAD[1], (0, 1, 3)]
        self.assertEqual(self.verdict((QUAD[0], [(0, 1, 2), (0, 1, 3)]), far, bigger), ("differs", "1-4-3", 2))

    def test_repeated_triangle_counts_once_per_copy(self):
        self.assertEqual(self.verdict((QUAD[0], [(0, 1, 2)] * 2), QUAD), ("differs", "0-4-2", 1))

    def test_counts_and_status(self):
        status, output = self.run_main([QUAD, QUAD, ([A, B, E], [(0, 1, 2)])], [QUAD, QUAD, EMPTY])
        self.assertEqual(status, 0)
        self.assertIn("3 Gearbox meshes: 2 exact, 1 empty\n3 server meshes: 2 distinct, 1 of them matched", output)

    def test_difference_is_named(self):
        status, output = self.run_main([QUAD], [([A, B, E], [(0, 1, 2)])])
        self.assertEqual(status, 1)
        self.assertIn("0-3-1 differs, server 0-4-2 shares 0 triangles", output)

    def test_nothing_to_compare_is_not_a_match(self):
        for server, gearbox in (([QUAD], []), ([QUAD], [EMPTY]), ([], [QUAD])):
            with self.subTest(server=server), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                with self.assertRaises(ValueError):
                    self.run_main(server, gearbox)

    def test_torn_file_is_unusable(self):
        save(self.root / "server", QUAD)
        save(self.root / "gearbox", QUAD)
        path = self.root / "gearbox/0-4-2"
        for data in (path.read_bytes()[:-1], path.read_bytes()[:-4] + b"\4\0\0\0"):
            path.write_bytes(data)
            result = subprocess.run([sys.executable, "-m", "tools.crystal_mesh.compare",
                                     self.root / "server", self.root / "gearbox"], capture_output=True)
            self.assertEqual(result.returncode, 2)


class InstrumentTest(unittest.TestCase):
    def test_dump_goes_before_the_collision_surface(self):
        anchor = ("    Ok(Surface {\n        version: 4,\n        surf_version: 2,\n"
                  "        surf: (!triangles.is_empty()).then_some(SurfNode {\n")
        with tempfile.TemporaryDirectory() as tmp:
            packages = Path(tmp) / "packages"
            for name in ("gbx", "packs", "run"):
                (packages / name / "src").mkdir(parents=True)
                (packages / name / "Cargo.toml").touch()
            (packages / "gbx/src/replay.rs").write_text("pub fn embedded_map(")
            record = packages / "run/src/record.rs"
            record.write_text("pub fn open_for_validation(")
            crystal = packages / "packs/src/crystal.rs"
            crystal.write_text(anchor)
            instrument.main(Path(tmp), Path(tmp) / "adapter")
            self.assertEqual(crystal.read_text(), instrument.DUMP + anchor)
            adapter = (Path(tmp) / "adapter/src/main.rs").read_text()
            self.assertLess(adapter.index("open_for_validation("), adapter.index("CRYSTAL_MESH_DIR"))
            self.assertLess(adapter.index("CRYSTAL_MESH_DIR"), adapter.index("record.step("))
            for code in ("", anchor * 2):  # moved or ambiguous source
                crystal.write_text(code)
                with self.assertRaises(SystemExit):
                    instrument.main(Path(tmp), Path(tmp) / "adapter")
                self.assertEqual(crystal.read_text(), code)
            crystal.write_text(anchor)
            record.write_text("")
            with self.assertRaises(SystemExit):
                instrument.main(Path(tmp), Path(tmp) / "adapter")


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The script writes below the current folder, so run it from another one.
        self.root = root = Path(tmp.name)
        (root / "tools").symlink_to(Path("tools").resolve())
        subprocess.run(["git", "init", "-q", root], check=True)
        (root / "1.Replay.Gbx").touch()
        (root / "bin").mkdir()
        self.script("server", f"touch '{root}/started'\n")

    def script(self, name, text):
        (self.root / name).write_text("#!/bin/sh\n" + text)
        (self.root / name).chmod(0o755)

    def stand_ins(self, server):
        """Replace the build pin, the namespace and the traced server. Nothing real starts."""
        self.script("bin/sha256sum", "exit 0\n")
        self.script("bin/unshare", "while [ \"$1\" != private ]; do shift; done; shift; exec \"$@\"\n")
        self.script("bin/gdb", server)

    def launch(self, *builds):
        path = f"{self.root}/bin:/usr/bin:/bin"
        return subprocess.run(["bash", RUN, "server", ".", ".", "1.Replay.Gbx", *builds], cwd=self.root,
                              env={"PATH": path, "GEARBOX": str(self.root)}, capture_output=True, text=True)

    def test_failed_and_silent_probes_never_pass(self):
        root = self.root
        save(root / "saved", QUAD)
        self.stand_ins(f"cp '{root}/saved/0-4-2' \"$OUT\"\necho 'server meshes 1 unread pages 0'\n")
        copy = f"cp '{root}/saved/0-4-2' \"$CRYSTAL_MESH_DIR\"\n"
        self.script("equal.probe", copy)
        self.script("cut.probe", copy + "echo 'prepare world'\nexit 1\n")
        self.script("silent.probe", "# CRYSTAL_MESH_DIR\n")
        self.script("plain.probe", "exit 0\n")

        self.assertIn("isn't a crystal mesh probe", self.launch("plain.probe").stderr)
        self.assertFalse((root / ".cache").exists())

        result = self.launch("cut.probe", "silent.probe", "equal.probe")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Failed builds: cut silent\n", result.stderr)
        out = root / ".cache/crystal_mesh/1"
        cut = (out / "cut.txt").read_text()
        self.assertTrue(cut.startswith("PROBE FAILED with exit status 1"))
        self.assertIn("1 Gearbox meshes: 1 exact", cut)
        self.assertIn("built no crystal mesh", (out / "silent.txt").read_text())
        self.assertEqual((out / "equal.txt").read_text(),
                         "1 Gearbox meshes: 1 exact\n1 server meshes: 1 distinct, 1 of them matched\n")

        # The same replay is never written twice.
        self.assertIn("File exists", self.launch("equal.probe").stderr)
        out.rename(root / "kept")
        self.assertEqual(self.launch("equal.probe").returncode, 0)

    def test_failed_server_stops_before_the_probes(self):
        self.stand_ins("exit 1\n")
        self.script("saved.probe", f"# CRYSTAL_MESH_DIR\ntouch '{self.root}/probed'\n")
        self.assertNotEqual(self.launch("saved.probe").returncode, 0)
        self.assertFalse((self.root / "probed").exists())

    def test_another_server_build_never_starts(self):
        (self.root / "saved.probe").write_text("CRYSTAL_MESH_DIR")
        result = self.launch("saved.probe")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout)
        self.assertFalse((self.root / "started").exists())
        self.assertFalse((self.root / ".cache/crystal_mesh/1/server.log").exists())


if __name__ == "__main__":
    unittest.main()
