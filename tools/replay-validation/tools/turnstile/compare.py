"""Verify the observed path and the first unequal collision response on 233624."""

import ast
import hashlib
import json
import re
import struct
import sys
from pathlib import Path


def entries(trace, tag, count):
    prefix = tag + " "
    values = [line[len(prefix):] for line in trace if line.startswith(prefix)]
    if len(values) != count:
        raise ValueError(f"Expected {count} {tag} records, found {len(values)}")
    return values


def fields(line):
    return re.findall(r": ([-+0-9.eE]+)", line)


def compare(label, server, gearbox, size, expected):
    if len(server) != size or len(gearbox) != size:
        raise ValueError(f"Incomplete {label} comparison")
    diff = [
        i for i, (s, g) in enumerate(zip(server, gearbox))
        if struct.pack("<f", float(s)) != struct.pack("<f", float(g))
    ]
    if diff != expected:
        raise ValueError(f"{label} differs at {diff}, expected {expected}")
    if diff:
        i = diff[0]
        print(f"  {label}[{i}]  server {server[i]}  Gearbox {gearbox[i]}")
    else:
        print(f"  {label}  {size} equal")


# Pin the full ordered observations too, including duplicate samples and
# intermediate values for which there is no corresponding cross-engine probe.
DIGESTS = {
    "server.log": "6dd27cb555339bed20d02ba73b6d03325e3ec99e2ff036c2ac8f3a5eefca5f6a",
    "before.trace": "83d7b7f79006b9b182443019b01567c5dc749c5b16d57cdbf7f3e5f495d498b7",
    "after.trace": "2e7ba4fb48ebf2af80194726f5bf52359e5c9be385ee0ca8f684800430a6a0ef",
}


def check_calls(server):
    expected = ["92920 14 [*", "contact caller return a5584b 5 (*"]
    for i in range(5):
        if i == 4:
            expected.extend(["input 4 2 0", "point caller return 93ac0e 0 (*", "slot 0 center (*"])
        else:
            expected.append(f"input {i} 0 None")
        expected.append("other (*")
        if i == 1:
            expected.append("next 93ab47")
        else:
            expected.extend(["next 93acc1", "weight 0.0"])
    for i, address in enumerate(("93acf5", "93ad1d", "93ad45", "93ad6d")):
        expected.append(f"solve caller return {address} 4")
        if i == 0:
            expected.extend(["row (13,*"] * 4)
            expected.extend(f"vx store {j} *" for j in range(4))
        expected.append("pass (*")
    expected.extend(["exit (*", "92920 14 [*", "92930 14 [*",
                     r'  "Desc" : "wrong simu, but reached some checkpoints (45 out of 117)\n",'])
    if len(server) != len(expected):
        raise ValueError(f"Expected {len(expected)} server records, found {len(server)}")
    for number, (line, prefix) in enumerate(zip(server, expected), 1):
        valid = line.startswith(prefix[:-1]) if prefix.endswith("*") else line == prefix
        if not valid:
            raise ValueError(f"Server record {number}: expected {prefix!r}, got {line!r}")


def verify(directory):
    server = (directory / "server.log").read_text().splitlines()
    check_calls(server)
    print("Contacts 0, 2, 3 and 4 reached the solver. Contact 1 separated.")
    for name, outcome in [("before", (239014, 117)), ("after", (None, 45))]:
        print(name)
        original = name == "before"
        sim = (directory / f"{name}.trace").read_text().splitlines()
        result = json.loads((directory / f"{name}.json").read_text())
        if (result["mapUid"] != "pZaoIjFJvYXWLLUb86EZqMuX4E8"
                or result["declaredMs"] != 239014 or result["respawns"] != 0
                or (result["timeMs"], result["checkpoints"]) != outcome):
            raise ValueError(f"Unexpected {name} result")
        for ms in (92920, 92930):
            a = json.loads(entries(server, f"{ms} 14", 2 if ms == 92920 else 1)[0])
            b = json.loads(entries(sim, f"{ms}000000 14", 1 if ms == 92920 else 2)[0])
            changed = [i for i, pair in enumerate(zip(a, b)) if pair[0] != pair[1]]
            expected = list(range(16, 22)) if original and ms == 92930 else []
            if len(a) != 22 or len(b) != 22 or changed != expected:
                raise ValueError(f"Unexpected body difference at {ms} ms")
            print(f"  {ms} ms  {22-len(changed)}/22 body words equal")
        vn = [line.split()[-1] for line in entries(server, "other", 5)]
        compare("normal speed", vn, entries(sim, "vn", 5), 5, [4] if original else [])
        rows = [v for line in entries(server, "row", 4) for v in ast.literal_eval(line)]
        compare("row fields", rows, fields(entries(sim, "rows", 1)[0]), 40, [37] if original else [])
        vx = [line.split()[-1] for line in entries(server, "vx store", 4)]
        compare("first pass X", vx, entries(sim, "vx", 16)[:4], 4, [3] if original else [])
        passes = [v for line in entries(server, "pass", 4) for v in ast.literal_eval(line)]
        outputs = [v for line in entries(sim, "pass", 4) for v in fields(line)]
        if original:
            print(f"  final X  server {passes[-6]}  Gearbox {outputs[-6]}")
        compare("solver outputs", passes, outputs, 24, list(range(24)) if original else [])

    for name, expected in DIGESTS.items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"{name} differs from pinned observations")
    print("Trace verified. Server rejected this replay. Zero qualifying fixes.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
