"""Find the first unequal contact value between two window logs, bit for bit."""
import json
import struct
import sys


def number(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def flatten(value, name=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from flatten(item, f"{name}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from flatten(item, f"{name}[{i}]")
    else:
        yield name[1:], value


def load(path):
    rows, bodies = [], {}
    with open(path) as lines:
        for row in map(json.loads, lines):
            if row["k"] == "body":
                bodies[row["slot"]] = row
            else:
                rows.append(row)
    return rows, bodies


def compare(server, gearbox):
    """Return the differences in execution order. A shape change ends the list."""
    found = []
    for a, b in zip(server, gearbox):
        left, right = dict(flatten(a)), dict(flatten(b))
        if a["k"] != b["k"] or a["t"] != b["t"]:
            return found + [(a, "record", f"{a['k']} {a['t']}", f"{b['k']} {b['t']}")]
        # Only bracketed fields hold float bits. Slots and counts are integers.
        found += [(a, key, *(number(side[key]) if "[" in key and key in side else side.get(key, "nothing")
                             for side in (left, right)))
                  for key in {**left, **right} if left.get(key, "nothing") != right.get(key, "nothing")]
        if left.keys() != right.keys():
            return found
    if len(server) != len(gearbox):
        # Name the time of the first record that has no partner.
        extra = max(server, gearbox, key=len)[min(len(server), len(gearbox))]
        found.append((dict(k="end", t=extra["t"]), "records", len(server), len(gearbox)))
    return found


def main(server_path, gearbox_path):
    server, _ = load(server_path)
    gearbox, bodies = load(gearbox_path)
    if not server:
        raise ValueError("no server contacts in this window")
    found = compare(server, gearbox)
    print(f"{len(server)} server records, {len(found)} unequal values")
    if not found:
        return 0
    kinds = set()
    for row, key, a, b in found:
        if row["k"] not in kinds:  # first difference at each stage
            kinds.add(row["k"])
            index = f" {row['i']}" if "i" in row else ""
            print(f"  {row['t'] / 1e6:g} ms {row['k']}{index} {key}  server {a}  Gearbox {b}")
    slot = (found[0][0].get("other") or {}).get("slot") if found[0][0]["k"] == "contact" else None
    if slot in bodies:
        print(f"  body {slot} {bodies[slot]['path']} {bodies[slot]['modifier']}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"cannot compare: {error!r}", file=sys.stderr)
        sys.exit(2)
