import hashlib
import json
import shlex
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tmtasengine.reference import validate


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.server = root / "TrackmaniaServer"
        self.map = root / "road.Map.Gbx"
        self.replay = root / "road.Replay.Gbx"
        self.map.write_bytes(b'<ident uid="uid"/>')
        self.replay.write_bytes(b"replay")
        (root / "Packs").mkdir()
        (root / "Packs/test.pak").write_bytes(b"pack")

    def make_server(self, body):
        self.server.write_text("#!/bin/sh\nset -eu\n" + body)
        self.server.chmod(0o700)

    def run_server(self):
        return validate(self.server, self.map, self.replay)

    def test_process_failure(self):
        self.make_server("echo 'missing files' >&2\nexit 7")
        with self.assertRaisesRegex(RuntimeError, "missing files"):
            self.run_server()

    def test_missing_recording(self):
        self.make_server("exit 1")
        self.replay.unlink()
        with self.assertRaises(ValueError):
            self.run_server()

    def test_embedded_map_and_provenance(self):
        self.make_server("""
test "$1" = /validatepath=recordings
test -f UserData/Replays/recordings/road.Replay.Gbx
test -f Packs/test.pak
test ! -e UserData/Maps
test ! -e stale
touch stale
echo '[{"FileName":"road.Replay.Gbx","MapUid":"uid","IsValid":true,
"DeclaredResult":{"Time":7},"ValidatedResult":{"Time":9,"NbCheckpoints":2,"NbRespawns":0}}]'
""")
        for _ in range(2):
            data = self.run_server()
            self.assertIs(data["valid"], True)
            self.assertEqual(data["status"], "valid")
            self.assertEqual(data["timeMs"], 9)
            self.assertEqual(data["checkpoints"], 2)
            self.assertEqual(data["respawns"], 0)
            self.assertEqual(data["raw"]["DeclaredResult"]["Time"], 7)
            self.assertEqual(
                data["serverSha256"], hashlib.sha256(self.server.read_bytes()).hexdigest()
            )
            self.assertEqual(data["packsSha256"], {"test.pak": hashlib.sha256(b"pack").hexdigest()})
        self.assertFalse((self.server.parent / "stale").exists())
        self.map.write_bytes(b'<ident uid="other"/>')
        with self.assertRaisesRegex(ValueError, "map UID"):
            self.run_server()

    def test_invalid_ghost_with_result(self):
        self.replay = self.replay.rename(self.replay.with_name("road.Ghost.Gbx"))
        self.make_server("""
test -f UserData/Replays/recordings/road.Ghost.Gbx
test -f UserData/Maps/track.Map.Gbx
echo '[{"FileName":"road.Ghost.Gbx","IsValid":false,"MapUid":"uid",
"ValidatedResult":{"Time":4294967295,"NbRespawns":-1}}]'
""")
        data = self.run_server()
        self.assertIs(data["valid"], False)
        self.assertEqual(data["status"], "invalid")
        for key in ("respawns", "checkpoints", "timeMs"):
            self.assertIsNone(data[key])
        with self.assertRaisesRegex(ValueError, "needs a map"):
            validate(self.server, None, self.replay)

    def test_no_verdict(self):
        self.make_server(
            """echo '[{"FileName":"road.Replay.Gbx","ValidatedResult":{"Time":123}}]'"""
        )
        data = validate(self.server, None, self.replay)
        self.assertIsNone(data["valid"])
        self.assertEqual(data["status"], "unknown")

    def test_missed_finish(self):
        for description, checkpoints in (
            ("wrong simu\n", None),
            ("wrong simu\nunexcepted walltime (0s)\n", None),
            (
                (
                    "wrong simu, but reached some checkpoints (6 out of 9)\n"
                    "using known-flawed game exe 'Trackmania date=2020-11-05_16_41 "
                    "git=103014-c8b3d9c2b5e GameVersion=3.3.0'\nwalltime not set\n"
                ),
                6,
            ),
            ("wrong simu, but reached some checkpoints (1 out of 2)\n", 1),
            (
                "wrong simu, but reached some checkpoints (3 out of 4)\nhad simulation hazards '0-1-0'\n",
                3,
            ),
        ):
            with self.subTest(description=description):
                row = {
                    "FileName": self.replay.name,
                    "MapUid": "uid",
                    "IsValid": False,
                    "ValidatedResult": None,
                    "DeclaredResult": {"Time": 8036, "NbCheckpoints": 2},
                    "Desc": description,
                }
                self.make_server(f"printf '%s' {shlex.quote(json.dumps([row]))}")
                data = self.run_server()
                self.assertEqual(data["status"], "dnf")
                self.assertIs(data["valid"], False)
                self.assertIsNone(data["timeMs"])
                self.assertIsNone(data["respawns"])
                self.assertEqual(data["checkpoints"], checkpoints)
                self.assertEqual(data["raw"], row)

    def test_bad_output_never_becomes_a_verdict(self):
        row = {"FileName": self.replay.name, "IsValid": False, "ValidatedResult": {"Time": 1}}
        for output in [
            "",
            "[",
            "[]",
            "{}",
            json.dumps([row, row]),
            json.dumps([dict(row, FileName="other")]),
            json.dumps([dict(row, IsValid=0)]),
            json.dumps([dict(row, ValidatedResult=None, Desc="Can't load map")]),
            json.dumps([dict(row, ValidatedResult=None, Desc="wrong simu", IsValid=True)]),
            json.dumps([dict(row, ValidatedResult=None, Desc="wrong simu: unknown error")]),
            json.dumps(
                [
                    dict(
                        row,
                        ValidatedResult=None,
                        Desc="wrong simu, but reached some checkpoints (2 out of 2)",
                    )
                ]
            ),
            json.dumps([dict(row, ValidatedResult={})]),
            json.dumps([dict(row, ValidatedResult={"Time": True})]),
            json.dumps([dict(row, ValidatedResult={"NbRespawns": "2"})]),
        ]:
            with self.subTest(output=output):
                self.make_server(f"cat <<'END'\n{output}\nEND\n")
                with self.assertRaises(RuntimeError):
                    self.run_server()

    def test_timeout(self):
        self.make_server("exec sleep 10")
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            validate(self.server, self.map, self.replay, timeout=0.05)
