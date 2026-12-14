"""Read a single TM2020 driver using the GBX.NET helper."""

import json
import subprocess
from pathlib import Path


def read(
    map_path: Path, replay: Path, *, ghost: Path | None = None, edits: Path | None = None
) -> dict:
    dll = Path(__file__).resolve().parents[1] / "tools/gbx/bin/Release/net10.0/GbxExport.dll"
    if not dll.exists():
        raise RuntimeError("Build the reader first with dotnet build tools/gbx -c Release")
    command = ["dotnet", dll, map_path, replay]
    if ghost is not None:
        command.extend(["--ghost-out", ghost])
    if edits is not None:
        if ghost is None:
            raise ValueError("Edits require a ghost output")
        command.extend(["--edits", edits])
    try:
        result = subprocess.run(command, check=False, capture_output=True, timeout=45)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("GBX reader timed out") from error
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "GBX reader failed")
    return json.loads(result.stdout)
