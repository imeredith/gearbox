"""Install the pinned Linux reference server and its packs into a new directory."""

import argparse
import hashlib
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

URL = "https://nadeo-download.cdn.ubi.com/trackmania/TrackmaniaServer_Latest.zip"
SHA256 = "5379519e729b882f67892b593c65bfe6ff11989e55f3ddd1ca6ab3029ca1df1a"


def install(dest: Path, archive: Path | None = None) -> None:
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"Destination already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        if archive is None:
            archive = Path(tmp) / "server.zip"
            with urlopen(URL, timeout=60) as response, archive.open("wb") as out:
                shutil.copyfileobj(response, out)

        stage = Path(tmp) / "server"
        with archive.open("rb") as source:
            digest = hashlib.sha256()
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
            if digest.hexdigest() != SHA256:
                raise ValueError(f"Unexpected server archive SHA-256: {digest.hexdigest()}")
            source.seek(0)
            with ZipFile(source) as bundle:
                bundle.extract("TrackmaniaServer", stage)
                for item in bundle.infolist():
                    if item.filename.startswith("Packs/") and not item.is_dir():
                        bundle.extract(item, stage)
        (stage / "TrackmaniaServer").chmod(0o700)
        stage.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Use a local ZIP instead of downloading")
    parser.add_argument("--dest", type=Path, default=Path(".cache/server"))
    args = parser.parse_args()
    try:
        install(args.dest, args.archive)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Installed Linux server in {args.dest}")
