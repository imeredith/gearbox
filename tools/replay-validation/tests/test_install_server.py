import hashlib
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from tools import install_server


class InstallServerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "cache" / "server"

    @patch.object(install_server, "urlopen")
    def test_filtered_download(self, download):
        data = io.BytesIO()
        with ZipFile(data, "w") as bundle:
            bundle.writestr("TrackmaniaServer", b"linux")
            bundle.writestr("TrackmaniaServer.exe", b"windows")
            bundle.writestr("Packs/test.pak", b"pack")
            bundle.writestr("UserData/config", b"default")
        digest = hashlib.sha256(data.getvalue()).hexdigest()
        data.seek(0)
        download.return_value = data
        with patch.object(install_server, "SHA256", digest):
            install_server.install(self.dest)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {"TrackmaniaServer", "Packs"})
        self.assertTrue((self.dest / "TrackmaniaServer").stat().st_mode & 0o100)
        self.assertEqual((self.dest / "Packs/test.pak").read_bytes(), b"pack")

    def test_checks_digest_before_opening_zip(self):
        archive = self.dest.parent.parent / "bad.zip"
        archive.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            install_server.install(self.dest, archive)
        self.assertFalse(self.dest.exists())

    @patch.object(install_server, "urlopen")
    def test_existing_destination(self, download):
        self.dest.mkdir(parents=True)
        marker = self.dest / "TrackmaniaServer"
        marker.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            install_server.install(self.dest)
        download.assert_not_called()
        self.assertEqual(marker.read_bytes(), b"existing")
