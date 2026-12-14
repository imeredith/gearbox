"""Compare every checkpoint time from the dedicated server with Gearbox and the recording."""

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from tmtasengine.benchmark import signed_splits
from tmtasengine.fixtures import verify_file
from tmtasengine.reference import _parse

SERVER = "3b6107824feea402bd32c888e994dcd6df4a10afc8676a2647ac9560ccf0d779"
TRACE = Path(__file__).resolve().with_name("trace.gdb")
# A fresh network namespace has only a loopback interface, which stays down.
PRIVATE = """[[ $(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ") == lo ]] || exit 99
exec nice gdb -nx -batch -x "$1" ./TrackmaniaServer"""


def crossings(events):
    """Race times in event order. Any gap in the trace is an error."""
    if not events or events[-1] != {"event": "end", "exitCode": 0}:
        raise ValueError("Incomplete server trace")
    times, starts, body = [], set(), events[:-1]
    if len(body) % 2:
        raise ValueError("Unpaired checkpoint event")
    for before, after in zip(body[::2], body[1::2]):
        if (before["event"], after["event"]) != ("absolute", "relative"):
            raise ValueError(f"Unexpected trace events: {before}, {after}")
        if after["ms"] != [before["ms"] - start for start in before["starts"]]:
            raise ValueError(f"Inconsistent subtraction: {before}, {after}")
        # The first start belongs to the race. The second moves on during some runs, such
        # as 142927 after CP3, so the second time covers only the current segment.
        starts.add(before["starts"][0])
        times.append(after["ms"][0])
    if len(starts) > 1:
        raise ValueError(f"The race start changed: {sorted(starts)}")
    return times


def validate_inputs(reference, candidate):
    """Reject known failures and unrelated evidence before running the server."""
    logged = reference["server"]
    if logged.get("status") != "valid" or logged.get("serverSha256") != SERVER:
        raise ValueError("Expected a valid reference from the pinned server")
    if (reference["replayId"], reference["mapId"], reference["replaySha256"]) != (
        candidate["id"], candidate["map"], candidate["replaySha256"]
    ):
        raise ValueError("The two logs describe different recordings")
    if candidate["data"].get("mapUid") != logged["mapUid"]:
        raise ValueError("Gearbox did not identify the same embedded map")


def report(reference, candidate, server, times):
    """Require the logged verdict, then compare all three lists of splits."""
    validate_inputs(reference, candidate)
    logged, data = reference["server"], candidate["data"]
    if server["raw"].get("MapUid") != logged["mapUid"]:
        raise ValueError("The server read another map")
    for key in ("status", "timeMs", "checkpoints", "respawns"):
        if server[key] != logged[key]:
            raise ValueError(f"Traced server changed {key}: {server[key]}, logged {logged[key]}")
    if server["status"] != "valid":
        raise ValueError("The server did not accept this recording")
    if len(times) != server["checkpoints"] or not times or times[-1] != server["timeMs"]:
        raise ValueError(f"Trace {times} does not end at the reported finish and count")
    if "splits" not in data:
        raise ValueError(f"Gearbox has no result: {data.get('error')}")
    recorded, gearbox = data["declaredSplits"], signed_splits(data["splits"])
    return {
        "replayId": reference["replayId"], "mapId": reference["mapId"], "mapUid": logged["mapUid"],
        "replaySha256": reference["replaySha256"], "simSha256": candidate["simSha256"],
        "serverSha256": SERVER, "buildDate": data.get("buildDate"), "respawns": server["respawns"],
        "serverMs": times, "gearboxMs": gearbox, "recordedMs": recorded,
        "gearboxMatchesServer": gearbox == times and data["respawns"] == server["respawns"],
        "recordingMatchesServer": recorded == times,
    }


def trace(server, packs, replay, digest, timeout=900):
    with TemporaryDirectory(prefix="tm-checkpoints-") as tmp:
        root = Path(tmp) / "server"
        run = root / "UserData/Replays/run"
        run.mkdir(parents=True)
        verify_file(Path(shutil.copy(server, root / "TrackmaniaServer")), SERVER)
        (root / "Packs").symlink_to(packs.resolve(strict=True), target_is_directory=True)
        verify_file(Path(shutil.copyfile(replay, run / replay.name)), digest)
        proc = subprocess.run(
            ["unshare", "--user", "--map-root-user", "--net", "--pid", "--fork", "--kill-child",
             "--mount-proc", "bash", "-c", PRIVATE, "private", str(TRACE)],
            cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            env={**os.environ, "DEBUGINFOD_URLS": ""}, check=False,
        )
        log = Path(tmp) / "trace.jsonl"
        if proc.returncode or not log.is_file():
            raise RuntimeError(f"Trace exited with {proc.returncode}: {proc.stderr.decode()[-1000:]}")
        events = [json.loads(line) for line in log.read_text().splitlines()]
        return _parse((Path(tmp) / "server.json").read_bytes(), replay.name), crossings(events)


def load(path, key):
    with path.open() as stream:
        rows = [json.loads(line) for line in stream]
    found = {row[key]: row for row in rows}
    if len(found) != len(rows):
        raise ValueError(f"Duplicate replay IDs in {path}")
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, required=True, help="pinned TrackmaniaServer")
    parser.add_argument("--packs", type=Path, help="server Packs, defaults to the server's folder")
    parser.add_argument("--reference", type=Path, required=True, help="server JSONL")
    parser.add_argument("--candidate", type=Path, required=True, help="qualify JSONL for one Gearbox build")
    parser.add_argument("--replays", type=Path, help="defaults to the reference directory")
    parser.add_argument("--ids", type=int, nargs="+", required=True)
    args = parser.parse_args()
    failed = differs = False
    try:
        references, candidates = load(args.reference, "replayId"), load(args.candidate, "id")
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"Cannot read the logs: {exc}\n")
    for rid in args.ids:
        try:
            reference = references[rid]
            validate_inputs(reference, candidates[rid])
            replay = (args.replays or args.reference.parent) / f"{rid}.Replay.Gbx"
            server, times = trace(
                args.server, args.packs or args.server.resolve().parent / "Packs",
                replay, reference["replaySha256"])
            row = report(reference, candidates[rid], server, times)
            differs |= not row["gearboxMatchesServer"]
        except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            failed, row = True, {"replayId": rid, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(row, separators=(",", ":")), flush=True)
    parser.exit(2 if failed else int(differs))


if __name__ == "__main__":
    main()
