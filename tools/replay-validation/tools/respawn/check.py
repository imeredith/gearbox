"""Check one respawn trace and print what the server did with each recorded press."""

import json
import sys
from pathlib import Path

GAME_CALL = "11edf94"
INPUT_CALL = "1219f8e"
# SHA-256 of the untouched recording: verdict and the fate of every recorded press.
HELD, SKIPPED = "held in the buffer, gate shut", "never copied to the buffer"
PINNED = {
    # 182736
    "79403c4e6408a084bf7db3b5086e3c74272fb78752151e870984282137a8b3d1": (
        "NeAbpvRRMM11kot7ChqTP6GbB95", 13981, 2, 0, [(-1530, SKIPPED)]),
    # 235556
    "b0c9bb7b75831f3659430c808e599599dcf1153269682d61800da1566c59d5be": (
        "IpDa0XS5dOYjngmkSPKUSEDsMXe", 19946, 3, 1, [(940, "returned 1, counted")]),
    # 173867
    "b4726b5d0fb4c3130c469cbad12c4c1d36ff86971c1cdf82b24ad2412dd0903b": (
        "m1GkFBJuuWCEaB2yAJ_Kd4szFD4", 37899, 2, 1,
        [(-1520, HELD), (20530, "returned 1, counted")]),
    # 223371
    "80df77f0a526a754f1ea2bdc8aa84840c54418bf035ba7d87905b10180176587": (
        "G0fTUHFXq_ojtIltSfW5ZXMTvhk", 294956, 19, 9,
        [(-1550, HELD), (24420, "returned 1, counted"), (24550, "returned 2"),
         *((ms, "returned 1, counted") for ms in (
             116810, 127090, 137020, 171370, 185790, 205060, 219640, 236620))]),
}


def need(condition, message):
    if not condition:
        raise ValueError(message)


def check(events, plain, traced):
    """Return (verdict, presses). Raise ValueError if the records disagree."""
    need(len(plain) == len(traced) == 1, "expected one validation record")
    need(plain == traced, "the debugger changed the server result")
    need(len(events) > 2 and events[0]["event"] == "recording" and events[-1]["event"] == "end",
         "incomplete trace")
    errors = [e["text"] for e in events if e["event"] == "error"]
    need(not errors, f"trace errors: {errors}")
    recording, end = events[0], events[-1]
    need(recording["caller"] == INPUT_CALL, "unexpected input caller")
    need(end["exitCode"] == 0, "the server did not exit cleanly")
    need(end["ticks"] > 0 and end["bufferMismatches"] == 0, "input buffer differs from the recording")

    states = [e for e in events if e["event"] == "state"]
    starts = {e["raceStart"] for e in states} - {-1}
    need(len(starts) == 1, "expected one race start")
    start = starts.pop()
    need(all(e["ownBuffer"] for e in states), "the server replaced the player's input")
    opened = [e["now"] for e in states if e["gate"]]
    need(opened and opened[0] == start, "the input gate did not open at race start")

    seen, increments = {}, 0
    for event in events:
        kind, now = event["event"], event.get("now")
        if kind == "press":
            need(now >= start and now not in seen, "press read outside the race")
            seen[now] = {"bits": event["bits"], "calls": 0, "value": None, "counted": False}
        elif kind in ("call", "return", "count"):
            need(now in seen, f"respawn {kind} without a press at {now}")
            press = seen[now]
            if kind == "call":
                need(event["caller"] == GAME_CALL, "respawn called from another path")
                press["calls"] += 1
            elif kind == "return":
                press["value"] = event["value"]
            else:
                need(event["before"] == increments and not press["counted"], "counter out of order")
                press["counted"] = True
                increments += 1
    for press in seen.values():
        need(press["calls"] <= 1 and press["calls"] == (press["value"] is not None),
             "respawn call without one return")
        need(press["counted"] == (press["value"] == 1), "count does not follow return 1")

    expected, presses = {}, []
    # Before the start the server copies only the first entry, then the one for -10 ms.
    held = any(i == 0 or ms == -10 for i, ms, _ in recording["presses"])
    need(held == (end["shutPressTicks"] > 0), "countdown buffer differs from the recording")
    for i, ms, bits in recording["presses"]:
        now = start + ms
        if ms < 0:
            presses.append((ms, HELD if i == 0 or ms == -10 else SKIPPED))
        elif now > end["lastNow"]:
            presses.append((ms, "after the simulation"))
        else:
            expected[now] = bits
            press = seen.get(now)
            presses.append((ms, "not called" if not press or not press["calls"]
                            else f"returned {press['value']}" + (", counted" if press["counted"] else "")))
    need(expected == {now: p["bits"] for now, p in seen.items()},
         "presses read differ from the recording")

    row = plain[0]
    result = row.get("ValidatedResult") or {}
    if result:
        need(result["NbRespawns"] == increments, "server count differs from the traced increments")
    verdict = (row.get("MapUid"), result.get("Time"), result.get("NbCheckpoints"),
               result.get("NbRespawns"))
    return row.get("IsValid"), verdict, presses


def main(out):
    events = [json.loads(line) for line in (out / "trace.jsonl").read_text().splitlines()]
    plain, traced = (json.loads((out / f"{name}.json").read_text()) for name in ("plain", "traced"))
    digest, name = (out / "replay.sha256").read_text().split(maxsplit=1)
    valid, verdict, presses = check(events, plain, traced)
    if digest in PINNED:
        need(valid is True and (*verdict, presses) == PINNED[digest], "pinned result changed")
    recording, end = events[0], events[-1]
    print(f"{name.strip()} {digest}")
    print(f"IsValid {valid}, map {verdict[0]}, time {verdict[1]}, checkpoints {verdict[2]}, "
          f"respawns {verdict[3]}")
    print(f"{recording['entries']} recorded entries from {recording['offsetMs']} ms, "
          f"{end['ticks']} ticks, gate shut for {end['shutTicks']}, "
          f"press in the buffer for {end['shutPressTicks']} of those")
    for ms, fate in presses:
        print(f"press {ms} ms: {fate}")
    print("pinned recording" if digest in PINNED else "recording not pinned, trace is consistent")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 tools/respawn/check.py CAPTURE")
    try:
        main(Path(sys.argv[1]))
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"Check failed: {error!r}")
