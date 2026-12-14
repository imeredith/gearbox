"""Freeze a read-only map inventory before considering any replay listings."""

import hashlib
import json
import re
import sys
from pathlib import Path


OFFICIAL = {"carsport", "carsnow", "carrally", "cardesert"}


def player_model(header):
    match = re.search(rb'<playermodel\s+id="([^"]*)"', header)
    return match[1].decode() if match and match[1] else None


def inventory(files, server_log, *, paths=None):
    crashes = [row for row in map(json.loads, server_log) if "error" in row["server"]]
    blocked_ids = {row["mapId"] for row in crashes}
    blocked_uids = {row["mapUid"] for row in crashes}
    seen = {}
    for path in sorted(files.glob("*.Map.Gbx") if paths is None else paths):
        if not re.fullmatch(r"[0-9]+\.Map\.Gbx", path.name) or not path.is_file():
            continue
        mid = int(path.name.split(".")[0])
        data = path.read_bytes()
        header = data[:65536]
        ident = re.search(rb'<ident\s+uid="([^"]+)"', header)
        mode = re.search(rb'<desc\s+[^>]*maptype="([^"]+)"', header)
        uid = ident[1].decode() if ident else None
        model = player_model(header)
        digest = hashlib.sha256(data).hexdigest()
        skip = None
        if mid in blocked_ids or uid in blocked_uids:
            skip = "server_error"
        elif digest in seen:
            skip = "duplicate"
        else:
            seen[digest] = mid
            if model and model.lower() not in OFFICIAL:
                skip = "unofficial_car"
        row = dict(mapId=mid, mapUid=uid, sha256=digest, path=str(path),
                   playerModel=model, mode=mode[1].decode() if mode else None, skip=skip)
        if skip == "duplicate":
            row["duplicateOf"] = seen[digest]
        yield row


if __name__ == "__main__":
    with Path(sys.argv[2]).open() as log:
        for row in inventory(Path(sys.argv[1]), log):
            print(json.dumps(row))
