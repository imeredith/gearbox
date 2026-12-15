"""Print the landmark probe's output as a table per file.

Usage: python3 -m tools.landmarks.report LANDMARKS.jsonl
Exit 0: every file was read. 1: a file has an error row (it can't be loaded, the replay's
driver is ambiguous, or Gearbox rejects its recorded start). 2: the input is empty, cut off,
malformed or inconsistent, so nothing is reported.
"""
import json
import re
import struct
from decimal import Decimal
import sys

WORD = re.compile(r"[0-9a-f]{8}")
FLAGS = ((1, "start"), (2, "special"), (0x80, "checkpoint"), (0x100, "goal"))
SPAWN = 1


class Invalid(ValueError):
    """The input can't be reported."""


def words(value, n, where):
    if not (isinstance(value, list) and len(value) == n
            and all(isinstance(w, str) and WORD.fullmatch(w) for w in value)):
        raise Invalid(f"{where}: expected {n} lowercase hex words")
    return value


def number(word):
    """The shortest decimal that reads back as the same f32."""
    value = struct.unpack("<f", struct.pack("<I", int(word, 16)))[0]
    for digits in range(1, 10):
        text = f"{value:.{digits}g}"
        if struct.pack("<f", float(text)) == struct.pack("<f", value):
            return format(Decimal(text), "f")
    return repr(value)


def flag_names(flags):
    names = [name for bit, name in FLAGS if flags & bit]
    rest = flags & ~sum(bit for bit, _ in FLAGS)
    if rest:
        names.append(f"0x{rest:x}")
    return "+".join(names) or "none"


def integer(row, key, where, null=False):
    value = row.get(key)
    if key in row and value is None and null:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise Invalid(f"{where}: {key} must be a non-negative integer{' or null' if null else ''}")
    return value


def load(path):
    """Group the rows by file, checking order and consistency."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line for line in f.read().splitlines() if line.strip()]
    except (OSError, UnicodeDecodeError) as error:
        raise Invalid(f"{path}: {error}") from None
    if not lines:
        raise Invalid(f"{path} is empty")
    rows = []
    for number_, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise Invalid(f"{path}:{number_}: {error}") from None
        if not isinstance(row, dict):
            raise Invalid(f"{path}:{number_}: not an object")
        rows.append((f"{path}:{number_}", row))
    done_where, done = rows[-1]
    if done.get("done") is not True:
        raise Invalid(f"{path} is cut off: no done line")
    files, current = [], None
    for where, row in rows[:-1]:
        event, name = row.get("event"), row.get("file")
        if not isinstance(name, str) or not isinstance(event, str):
            raise Invalid(f"{where}: a row needs a file and an event")
        if current is None:
            current = {"file": name, "landmarks": [], "default": None, "map": None,
                       "record": None, "spawn": None, "errors": []}
        elif name != current["file"]:
            raise Invalid(f"{where}: {current['file']} has no end row")
        landmarks = current["landmarks"]
        if current["errors"] and event != "end":
            raise Invalid(f"{where}: {event} after an error")
        if event == "map":
            if current["map"] or landmarks:
                raise Invalid(f"{where}: map row out of order")
            if row.get("input") not in ("map", "replay"):
                raise Invalid(f"{where}: input must be map or replay")
            current["map"] = row
        elif event == "landmark":
            if not current["map"] or current["default"] is not None:
                raise Invalid(f"{where}: landmark row out of order")
            if integer(row, "index", where) != len(landmarks):
                raise Invalid(f"{where}: landmark {row['index']} should be {len(landmarks)}")
            integer(row, "flags", where)
            integer(row, "group", where, null=True)
            words(row.get("pose"), 12, where)
            if "respawnPose" in row:
                words(row["respawnPose"], 12, where)
            landmarks.append(row)
        elif event == "default":
            if not current["map"] or current["default"] is not None:
                raise Invalid(f"{where}: default row out of order")
            index = integer(row, "index", where)
            if index >= len(landmarks) or not landmarks[index]["flags"] & SPAWN:
                raise Invalid(f"{where}: default start {index} isn't a start landmark")
            current["default"] = index
        elif event == "record":
            if current["default"] is None or current["record"] or current["map"].get("input") != "replay":
                raise Invalid(f"{where}: record row out of order")
            integer(row, "recordedStart", where, null=True)
            current["record"] = row
        elif event == "spawn":
            if not current["record"] or current["spawn"]:
                raise Invalid(f"{where}: spawn row out of order")
            index = integer(row, "landmark", where)
            if index >= len(landmarks) or not landmarks[index]["flags"] & SPAWN:
                raise Invalid(f"{where}: spawn landmark {index} isn't a start landmark")
            words(row.get("pos"), 3, where)
            words(row.get("rot"), 9, where)
            current["spawn"] = row
        elif event == "error":
            if not (isinstance(row.get("stage"), str) and isinstance(row.get("error"), str)):
                raise Invalid(f"{where}: an error needs a stage and a message")
            current["errors"].append(row)
        elif event == "end":
            complete = current["default"] is not None and (
                current["map"]["input"] == "map" or current["spawn"] is not None)
            if not (complete or current["errors"]):
                raise Invalid(f"{where}: {name} ends early without an error")
            files.append(current)
            current = None
        else:
            raise Invalid(f"{where}: unknown event {event!r}")
    if current is not None:
        raise Invalid(f"{path}: {current['file']} has no end row")
    errors = sum(bool(f["errors"]) for f in files)
    if not files:
        raise Invalid(f"{path}: no files before the done line")
    if integer(done, "files", done_where) != len(files) or integer(done, "errors", done_where) != errors:
        raise Invalid(f"{path}: the done line counts {done.get('files')} files and {done.get('errors')} errors, "
                      f"the rows {len(files)} and {errors}")
    return files


def shorten(error):
    """Collapse repeated "; "-separated parts, such as one message per placed item."""
    parts = []
    for part in error.split("; "):
        if parts and parts[-1][0] == part:
            parts[-1][1] += 1
        else:
            parts.append([part, 1])
    return "; ".join(part if n == 1 else f"{part} (x{n})" for part, n in parts)


def position(pose):
    return " ".join(number(w) for w in pose)


def report(f):
    out = [f["file"]]
    m = f["map"]
    if m:
        out[0] += f"  {m.get('input')} {m.get('mapUid')}"
    landmarks = f["landmarks"]
    if f["default"] is not None:
        out.append(f"  {len(landmarks)} landmarks, default start {f['default']}")
        out.append("     #  flags             group  order  position                          source")
        for w in landmarks:
            group = "-" if w.get("group") is None else w["group"]
            name = w.get("name") or "?"
            kind = w.get("kind") or w.get("tag")
            source = f"{w.get('source')} {name}" + (f" ({kind})" if kind else "")
            if "respawnPose" in w:
                source += ", own respawn pose"
            out.append(f"  {w['index']:>4}  {flag_names(w['flags']):<16}  {group!s:>5}  {w.get('order', '-')!s:>5}  "
                       f"{position(w['pose'][9:]):<32}  {source}")
    if f["record"]:
        recorded = f["record"].get("recordedStart")
        line = f"  recorded start {'none' if recorded is None else recorded}"
        if f["spawn"]:
            s = f["spawn"]
            pose = landmarks[s["landmark"]]["pose"]
            same = "at the landmark's pose" if s["rot"] + s["pos"] == pose else "not at the landmark's pose"
            line += f" -> landmark {s['landmark']}, validation spawn {position(s['pos'])} ({same})"
        out.append(line)
    for e in f["errors"]:
        out.append(f"  ERROR {e['stage']}: {shorten(e['error'])}")
    return "\n".join(out)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        files = load(argv[0])
    except Invalid as error:
        print(f"Not reported: {error}", file=sys.stderr)
        return 2
    print("\n\n".join(report(f) for f in files))
    return 1 if any(f["errors"] for f in files) else 0


if __name__ == "__main__":
    sys.exit(main())
