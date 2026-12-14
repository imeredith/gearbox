import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tmtasengine import fixtures


class FixtureTests(unittest.TestCase):
    def test_campaign(self):
        rows = [fixtures.entry(n) for n in range(1, 16)]
        self.assertEqual([r["mapId"] for r in rows], list(range(53794, 53809)))
        self.assertEqual(len({r["mapUid"] for r in rows}), 15)
        self.assertEqual(len({r["replayId"] for r in rows}), 15)
        self.assertEqual(
            [(r["replayId"], r["timeMs"]) for r in rows[:2]], [(228007, 8978), (228005, 8036)]
        )
        for r in rows:
            for key in ("mapSha256", "replaySha256"):
                self.assertRegex(r[key], "^[0-9a-f]{64}$")
        for n in (0, 16):
            with self.assertRaises(ValueError):
                fixtures.entry(n)

    def test_cache(self):
        row = fixtures.entry(1)
        row["mapSha256"] = hashlib.sha256(b"map").hexdigest()
        row["replaySha256"] = hashlib.sha256(b"replay").hexdigest()
        with TemporaryDirectory() as tmp, patch.object(fixtures, "entry", return_value=row):
            directory = Path(tmp)
            paths = directory / "53794.Map.Gbx", directory / "228007.Replay.Gbx"
            paths[0].write_bytes(b"map")
            paths[1].write_bytes(b"replay")
            self.assertEqual(fixtures.verify(1, directory), paths)
            for path in reversed(paths):
                path.write_bytes(b"bad")
                with self.assertRaisesRegex(ValueError, f"SHA-256 mismatch for {path}"):
                    fixtures.verify(1, directory)
                self.assertEqual(path.read_bytes(), b"bad")

    def test_missing_cache(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "road"
            with self.assertRaises(FileNotFoundError):
                fixtures.verify(1, directory)
            self.assertFalse(directory.exists())
