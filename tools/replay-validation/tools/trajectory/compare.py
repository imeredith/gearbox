# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare one saved ghost to local Gearbox playback. Diagnostic only."""

import argparse
import json
import math
import sys
from pathlib import Path
from itertools import zip_longest


def integer(value):
    if type(value) is not int:
        raise ValueError("expected integer")
    return value


def positions(rows):
    result = {}
    previous = None
    for time, xyz in rows:
        integer(time)
        if previous is not None and time <= previous:
            raise ValueError("expected increasing sample times")
        if not isinstance(xyz, list) or len(xyz) != 3 or not all(
            type(x) in (float, int) and math.isfinite(x) and abs(x) <= 3.403e38 for x in xyz
        ):
            raise ValueError("expected three finite vehicle coordinates")
        result[time] = xyz
        previous = time
    if not result:
        raise ValueError("empty position series")
    return result


def split_report(saved, actual):
    if not isinstance(saved, list) or not isinstance(actual, list):
        raise ValueError("expected split arrays")
    changes = []
    for index, (a, b) in enumerate(zip_longest(saved, actual), 1):
        if a is not None:
            integer(a)
        if index <= len(actual):
            integer(b)
            # Gearbox wraps a checkpoint reached during the countdown to u32.
            if 2**31 <= b < 2**32:
                b -= 2**32
        if a is None or a != b:
            changes.append({"index": index, "savedMs": a, "gearboxMs": b,
                            "deltaMs": None if a is None or b is None else b - a})
    return {"savedCount": len(saved), "gearboxCount": len(actual), "differences": changes}


def respawn_windows(data):
    count = integer(data["respawns"])
    times = data.get("respawnMs", [])
    immediate = data.get("immediateRespawnMs", [])
    if not isinstance(times, list):
        raise ValueError("expected respawnMs array")
    if not isinstance(immediate, list):
        raise ValueError("expected immediateRespawnMs array")
    for events in (times, immediate):
        previous = -1
        for start in events:
            if not previous < integer(start) < data["endMs"] or start % 10:
                raise ValueError("expected increasing in-run respawn times on 10 ms ticks")
            previous = start
    if not set(immediate).issubset(times):
        raise ValueError("immediateRespawnMs must be a subset of respawnMs")
    # Retriggers during a freeze share the release but can restart the animation.
    release = counted = 0
    windows = []
    for start in times:
        if start >= release:
            counted += 1
            if start in immediate:
                continue
            release = start + 1000
        elif start in immediate:
            raise ValueError("immediate restart during pending respawn")
        # Post-step trace times include the tick just after the animation.
        windows.append([start, start + 1010])
    if counted != count:
        raise ValueError("respawnMs inconsistent with respawn count")
    return windows


def compare(data, offset):
    if integer(offset) not in (0, 10):
        raise ValueError("offset must be 0 or 10 ms")
    if not isinstance(data["mapUid"], str) or not data["mapUid"].strip():
        raise ValueError("missing map UID")
    if data["playerModel"] not in ("CarSport", "CarSnow", "CarRally", "CarDesert"):
        raise ValueError("unsupported player model")
    finish = integer(data["declaredMs"])
    if finish <= 0:
        raise ValueError("missing saved finish")
    saved = positions(data["saved"])
    trace = positions(data["trace"])
    if next(reversed(trace)) != integer(data["endMs"]):
        raise ValueError("trace end mismatch")
    if data["timeMs"] is not None and not 0 < integer(data["timeMs"]) <= data["endMs"]:
        raise ValueError("invalid Gearbox finish")
    splits = split_report(data["declaredSplits"], data["splits"])
    if splits["gearboxCount"] != integer(data["checkpoints"]):
        raise ValueError("checkpoint count mismatch")

    windows = respawn_windows(data)
    excluded = 0
    missing = []
    paired = []
    first = worst = None
    before = after = different = 0
    for time, point in saved.items():
        tick = time + offset
        if tick < 0:
            before += 1
        elif tick > finish:
            after += 1
        elif tick not in trace:
            missing.append(tick)
        elif any(start < tick <= end for start, end in windows):
            excluded += 1
        else:
            paired.append(tick)
            actual = trace[tick]
            delta = [round(b * 1000) - round(a * 1000) for a, b in zip(point, actual)]
            error = math.dist(point, actual) * 1000
            sample = {"savedMs": time, "traceMs": tick, "deltaMm": delta, "errorMm": error}
            if any(delta):
                different += 1
                if first is None:
                    first = sample
            if worst is None or error > worst["errorMm"]:
                worst = sample

    # Expose both boundaries even when a truncated series has no unmatched rows.
    boundaries = [0, *paired, finish]
    return {
        "diagnosticOnly": True,
        "run": {k: data[k] for k in ("mapUid", "playerModel", "declaredMs", "timeMs",
                                     "endMs", "checkpoints", "respawns")},
        "coverage": {
            "offsetMs": offset, "saved": len(saved), "beforeStart": before,
            "afterFinish": after, "missingTraceMs": missing, "compared": len(paired),
            "respawnWindowsMs": windows, "excludedRespawnSamples": excluded,
            "firstTraceMs": paired[0] if paired else None,
            "lastTraceMs": paired[-1] if paired else None,
            "finishGapMs": finish - paired[-1] if paired else None,
            "largestGapMs": max(b - a for a, b in zip(boundaries, boundaries[1:])),
            "traceReachedSavedFinish": data["endMs"] >= finish,
        },
        "positions": {"equalMm": len(paired) - different, "differentMm": different,
                      "firstDivergence": first, "maxError": worst},
        "splits": splits,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--offset-ms", type=int, required=True, choices=(0, 10),
                        help="add to saved timestamps before looking up Gearbox ticks")
    args = parser.parse_args()
    try:
        with args.input.open(encoding="utf-8") as stream:
            result = compare(json.load(stream), args.offset_ms)
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        parser.error(f"invalid trajectory data: {exc}")
    print(json.dumps(result, indent=2))
    return 0 if result["coverage"]["compared"] else 1


if __name__ == "__main__":
    sys.exit(main())
