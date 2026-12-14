# SPDX-License-Identifier: GPL-3.0-or-later
"""Check one driver trace, print the server's choice and compare an adapter result with it."""

import json
import sys
from pathlib import Path


def need(condition, message):
    if not condition:
        raise ValueError(message)


def possible(ghosts):
    """The selector's test as read from the pinned server."""
    return [
        index for index, ghost in enumerate(ghosts)
        if ghost["streams"] and ghost["streams"][0]["ticks"]
        and (ghost["timeMs"] != -1 or ghost["respawns"] != -1 or ghost["score"])
    ]


def report(plain, traced, trace, run=None):
    """Return printable lines. Raise ValueError when the trace or the adapter disagrees."""
    need(plain == traced, "tracing changed the server's verdict")
    need(len(plain) == 1 and plain[0].get("MapUid"), "the server gave no verdict for this replay")
    [row], ghosts = plain, trace["ghosts"]
    need(ghosts is not None and len(trace["selected"]) == 1, "expected one selection")
    [chosen], candidates = trace["selected"], possible(ghosts)
    need(chosen == (candidates[0] if candidates else None), "the server didn't select the first possible ghost")
    loaded = [(item["ghost"], item["stream"]) for item in trace["loaded"]]
    need(loaded in ([], [(chosen, 0)]), f"unexpected streams were loaded: {loaded}")

    result = row.get("ValidatedResult")
    lines = [f"{len(ghosts)} ghosts, possible drivers {candidates}, selected {chosen}"]
    if chosen is not None:
        ghost = ghosts[chosen]
        lines.append("ghost {}: time {timeMs} score {score} respawns {respawns}".format(chosen, **ghost))
        for index, stream in enumerate(ghost["streams"]):
            used = "simulated" if loaded == [(chosen, index)] else "not simulated"
            lines.append(f"stream {index}: offset {stream['offsetMs']} ticks {stream['ticks']}, {used}")
    lines.append(f"map {row['MapUid']} {'valid' if row['IsValid'] else 'rejected'} " + (
        "Time {Time} NbCheckpoints {NbCheckpoints} NbRespawns {NbRespawns}".format(**result)
        if result else row.get("Desc", "no result").partition("\n")[0]))
    if run is None:
        return lines

    driver = run["driver"]
    need(loaded == [(driver["ghost"], driver["stream"])], "the adapter played another driver than the server")
    need((driver["ghosts"], driver["streams"], driver["eligible"])
         == (len(ghosts), len(ghosts[chosen]["streams"]), candidates), "the adapter read other ghosts than the server")
    need(result, "the server gave no finish to compare")
    for key, name in (("timeMs", "Time"), ("checkpoints", "NbCheckpoints"), ("respawns", "NbRespawns")):
        need(run[key] == result[name], f"Gearbox {key} {run[key]}, server {result[name]}")
    need(run["mapUid"] == row["MapUid"], "map UID differs")
    return [*lines, "Gearbox played the same driver with the same finish, checkpoints and respawns"]


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    records = [json.loads((folder / name).read_bytes()) for name in ("plain.json", "traced.json", "trace.json")]
    records += [json.loads(Path(path).read_bytes()) for path in sys.argv[2:]]
    try:
        print("\n".join(report(*records)))
    except ValueError as error:
        sys.exit(f"Driver trace failed: {error}")
