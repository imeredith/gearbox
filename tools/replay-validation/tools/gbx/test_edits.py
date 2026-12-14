"""After a Release build, run python3 tools/gbx/test_edits.py ROAD_CACHE."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
DLL = HERE / "bin/Release/net10.0/GbxExport.dll"
EDITS = [
    {"action": "steer", "fromMs": 200, "toMs": 500, "value": -42},
    {"action": "accelerate", "fromMs": 500, "toMs": 800, "value": 0},
    {"action": "brake", "fromMs": 300, "toMs": 800, "value": 1},
    {"action": "steer", "fromMs": 320, "toMs": 410, "value": 127},
]


def states(run):
    events = iter(run["events"])
    event = next(events, None)
    state = {"steer": 0, "accelerate": 0, "brake": 0}
    for time in range(run["startOffsetMs"], run["timeMs"], 10):
        while event and event["timeMs"] <= time:
            state[event["action"]] = event["value"]
            event = next(events, None)
        yield time, state.copy()


def check(cache, row, directory):
    cmd = [
        "dotnet",
        DLL,
        cache / f"{row['mapId']}.Map.Gbx",
        cache / f"{row['replayId']}.Replay.Gbx",
    ]
    original = json.loads(subprocess.check_output(cmd))
    assert original["mapUid"] == row["mapUid"] and original["timeMs"] == row["timeMs"]
    ghost = directory / f"{row['replayId']}.Ghost.Gbx"
    path = directory / "edits.json"
    path.write_text(json.dumps(EDITS))
    # --ghost-out also re-decodes and compares the serialized ghost inputs.
    edited = json.loads(subprocess.check_output(cmd + ["--edits", path, "--ghost-out", ghost]))
    assert ghost.stat().st_size and edited["edited"]
    assert original | {"events": edited["events"], "edited": True} == edited
    for (time, expected), (_, actual) in zip(states(original), states(edited), strict=True):
        for edit in EDITS:
            if edit["fromMs"] <= time < edit["toMs"]:
                expected[edit["action"]] = edit["value"]
        assert actual == expected, (row["replayId"], time, actual, expected)
    print(f"Verified {row['mapId']}")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        for row in json.loads((HERE.parents[1] / "tmtasengine/road.json").read_text()):
            check(Path(sys.argv[1]), row, Path(tmp))
