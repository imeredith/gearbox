"""Pinned TMX fixtures for TMSchool Road 2022 (map pack 1363)."""

import hashlib
import json
from pathlib import Path

_ROAD = json.loads(Path(__file__).with_name("road.json").read_text(encoding="utf-8"))


def entry(number: int) -> dict:
    """Look up a one-based campaign number."""
    if not 1 <= number <= len(_ROAD):
        raise ValueError(f"Road number must be in 1..{len(_ROAD)}")
    return _ROAD[number - 1].copy()


def verify_file(path: Path, expected: str) -> Path:
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path}: expected {expected}, got {actual}")
    return path


def verify(number: int, directory: Path) -> tuple[Path, Path]:
    """Verify the cached map and replay without modifying the cache."""
    row = entry(number)
    return (
        verify_file(directory / f"{row['mapId']}.Map.Gbx", row["mapSha256"]),
        verify_file(directory / f"{row['replayId']}.Replay.Gbx", row["replaySha256"]),
    )
