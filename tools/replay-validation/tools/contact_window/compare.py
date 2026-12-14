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
    rows, names = [], {}
    with open(path) as lines:
        for row in map(json.loads, lines):
            if row["k"] == "body":
                names[row["slot"]] = f"body {row['slot']} {row['path']} {row['modifier']}"
            elif row["k"] == "mesh":
                names[row["t"], row["i"]] += f" mesh {row['size']}"
            else:
                if "item" in row:  # each side numbers items its own way
                    names[row["t"], row["i"]] = f"item {row.pop('item')}"
                rows.append(row)
    return rows, names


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


def substeps(rows):
    """Group contacts by substep without their index, as one extra contact moves the rest."""
    steps = {row["t"]: [] for row in rows if row["k"] == "list"}
    for row in rows:
        if steps and row["k"] == "contact":
            steps[row["t"]].append({**row, "i": 0})
    return steps


def main(server_path, gearbox_path):
    server, server_names = load(server_path)
    gearbox, names = load(gearbox_path)
    if not server:
        raise ValueError("no server contacts in this window")
    found = compare(server, gearbox)
    before, after = substeps(server), substeps(gearbox)
    if before:
        print(f"{sum(map(len, before.values()))} server contacts in {len(before)} substeps")
    print(f"{len(server)} server records, {len(found)} unequal values")
    if not found:
        return 0
    kinds = set()
    for row, key, a, b in found:
        if row["k"] not in kinds:  # first difference at each stage
            kinds.add(row["k"])
            index = f" {row['i']}" if "i" in row else ""
            print(f"  {row['t'] / 1e6:g} ms {row['k']}{index} {key}  server {a}  Gearbox {b}")
    steps = [(t, before.get(t, []), after.get(t, [])) for t in sorted({**before, **after})]
    steps = [step for step in steps if step[1] != step[2]]
    for t, a, b in steps[:5]:
        print(f"  {t / 1e6:g} ms  server {len(a)} contacts  Gearbox {len(b)}  equal {sum(c in b for c in a)}")
    if steps[5:]:
        print(f"  {len(steps) - 5} more unequal substeps")
    # A wrong contact count comes first, so name the first unequal contact after it.
    row = next((row for row, *_ in found if row["k"] != "list"), found[0][0])
    if row["k"] == "contact":
        slot, contact = (row.get("other") or {}).get("slot"), (row["t"], row["i"])
        if slot in names:
            print(f"  {names[slot]}")
        for side, known in (("server", server_names), ("Gearbox", names)):
            if contact in known:
                print(f"  {side} {known[contact]}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"cannot compare: {error!r}", file=sys.stderr)
        sys.exit(2)
