"""Offline /validatepath adapter for the Linux TM2020 dedicated server."""

import hashlib
import json
import platform
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _parse(stdout: bytes, filename: str) -> dict:
    try:
        rows = json.loads(stdout)
    except ValueError as exc:
        raise RuntimeError("Malformed server validation JSON") from exc
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RuntimeError(f"Expected one validation record for {filename}")
    raw = rows[0]
    if raw.get("FileName") != filename:
        raise RuntimeError(f"Server returned a result for another file, expected {filename}")

    valid = raw.get("IsValid")
    if valid is not None and type(valid) is not bool:
        raise RuntimeError("Malformed IsValid in server response")

    # Build 128182 emits false + null both for missed finishes and for
    # unavailable maps. Accept only the observed simulation diagnostics.
    result = raw.get("ValidatedResult")
    desc = raw.get("Desc")
    if valid is False and result is None and "ValidatedResult" in raw and isinstance(desc, str):
        match = re.fullmatch(
            r"wrong simu(?:, but reached some checkpoints \(([0-9]+) out of ([0-9]+)\))?"
            r"(?:\r?\nusing known-flawed game exe 'Trackmania date=[^'\r\n]+')?"
            r"(?:\r?\n(?:walltime not set|unexcepted walltime \([0-9]+s\)))?"
            r"(?:\r?\nhad simulation hazards '[0-9]+-[0-9]+-[0-9]+')?",
            desc.strip(),
        )
        if match:
            reached = int(match[1]) if match[1] else None
            if reached is not None and reached >= int(match[2]):
                raise RuntimeError(f"Inconsistent checkpoint count: {desc}")
            return {
                "status": "dnf",
                "valid": False,
                "timeMs": None,
                "checkpoints": reached,
                "respawns": None,
                "raw": raw,
            }
    if not isinstance(result, dict) or result.keys().isdisjoint(
        {"Time", "NbRespawns", "NbCheckpoints", "Score"}
    ):
        raise RuntimeError(
            f"No validated result for {filename}: {raw.get('Desc', 'unknown error')}"
        )

    def number(key):
        value = result.get(key)
        if value is None:
            return None
        if type(value) is not int or not -1 <= value <= 0xFFFFFFFF:
            raise RuntimeError(f"Malformed {key} in server response")
        return None if value in (-1, 0xFFFFFFFF) else value

    return {
        "status": {True: "valid", False: "invalid", None: "unknown"}[valid],
        "valid": valid,
        "timeMs": number("Time"),
        "checkpoints": number("NbCheckpoints"),
        "respawns": number("NbRespawns"),
        "raw": raw,
    }


def exact_match(drive: dict, result: dict) -> bool:
    """An accepted faster resimulation is still a mismatch for physics tests."""
    return (
        result["valid"] is True
        and result["timeMs"] == drive["timeMs"]
        and result["checkpoints"] == len(drive["checkpointsMs"])
        and (drive["respawns"] is None or result["respawns"] == drive["respawns"])
    )


def validate(
    server: Path, map_path: Path | None, replay_path: Path, *, timeout: float = 60
) -> dict:
    """Validate one recording in a fresh process with its own UserData.

    Replays use their embedded map. A supplied external map checks UID
    agreement. For a standalone ghost the external map is required and
    is the only map placed in UserData/Maps. mapSha256 always describes
    the supplied external file, even when only used for the UID check.
    """
    ghost = replay_path.name.lower().endswith(".ghost.gbx")
    if not ghost and not replay_path.name.lower().endswith(".replay.gbx"):
        raise ValueError("Expected a .Replay.Gbx or .Ghost.Gbx file")
    if ghost and map_path is None:
        raise ValueError("A standalone ghost needs a map")
    for path in (server, map_path, replay_path):
        if path is not None and not path.is_file():
            raise ValueError(f"Missing file: {path}")
    packs = server.resolve().parent / "Packs"
    if not packs.is_dir():
        raise ValueError(f"Missing Packs directory: {packs}")

    command = ["./TrackmaniaServer", "/validatepath=recordings"]
    try:
        with TemporaryDirectory(prefix="tm-validate-") as tmp:
            root = Path(tmp)
            executable = root / "TrackmaniaServer"
            shutil.copy(server, executable)
            (root / "Packs").symlink_to(packs, target_is_directory=True)
            recordings = root / "UserData/Replays/recordings"
            recordings.mkdir(parents=True)
            shutil.copyfile(replay_path, recordings / replay_path.name)
            map_uid = None
            if ghost:
                maps = root / "UserData/Maps"
                maps.mkdir()
                map_path = shutil.copyfile(map_path, maps / "track.Map.Gbx")
            if map_path is not None:
                # Replays can succeed even with an unrelated external map.
                # Read the identity in the TM2020 map's XML header.
                with map_path.open("rb") as stream:
                    header = stream.read(65536)
                match = re.search(rb'<ident\s+uid="([^"]+)"', header)
                if not match:
                    raise ValueError("Missing map UID in TM2020 header")
                map_uid = match[1].decode("ascii")
            manifest = {
                "serverSha256": sha256(executable),
                "packsSha256": {p.name: sha256(p) for p in sorted(packs.iterdir()) if p.is_file()},
                "mapSha256": sha256(map_path) if map_path else None,
                "mapSource": "external" if ghost else "embedded",
                "recordingSha256": sha256(recordings / replay_path.name),
                "command": command,
                "platform": platform.platform(),
            }
            proc = subprocess.run(
                command,
                cwd=root,
                stdin=subprocess.DEVNULL,
                check=False,
                capture_output=True,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Server validation timed out after {timeout}s") from exc
    except OSError as exc:
        raise RuntimeError(f"Cannot run server validation: {exc}") from exc

    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode:
        raise RuntimeError(f"Server exited with {proc.returncode}: {stderr}")
    try:
        parsed = _parse(proc.stdout, replay_path.name)
    except RuntimeError as exc:
        raise RuntimeError(f"{exc}\n{stderr}") from exc
    if map_uid is not None and map_uid != parsed["raw"].get("MapUid"):
        raise ValueError(f"Mismatched map UID, expected {map_uid}")
    return {**manifest, **parsed, "stderr": stderr}
