"""Offline regression checks. Only the integration test needs a local capture."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools.turnstile import compare


CAPTURE = Path(".cache/turnstile")


def calls():
    records = ["92920 14 []", "contact caller return a5584b 5 ()"]
    for i in range(4):
        records.extend([f"input {i} 0 None", "other () vn 0"])
        records.extend(["next 93ab47"] if i == 1 else ["next 93acc1", "weight 0.0"])
    records.extend([
        "input 4 2 0", "point caller return 93ac0e 0 ()", "slot 0 center ()",
        "other () vn -1", "next 93acc1", "weight 0.0", "solve caller return 93acf5 4",
    ])
    records.extend(["row (13, 0)"] * 4)
    records.extend(f"vx store {i} 0 0" for i in range(4))
    records.append("pass ()")
    for pc in ("93ad1d", "93ad45", "93ad6d"):
        records.extend([f"solve caller return {pc} 4", "pass ()"])
    return records + [
        "exit ()", "92920 14 []", "92930 14 []",
        r'  "Desc" : "wrong simu, but reached some checkpoints (45 out of 117)\n",',
    ]


class TurnstileTest(unittest.TestCase):
    def test_ordered_calls(self):
        records = calls()
        compare.check_calls(records)
        for i, line in enumerate(records):
            with self.subTest(line=line), self.assertRaises(ValueError):
                compare.check_calls(records[:i] + ["unexpected"] + records[i+1:])
        with self.assertRaises(ValueError):
            compare.check_calls(records[:-1])

    def test_wrong_argument_or_branch(self):
        for old, new in [
            ("a5584b 5", "a5584b 4"), ("input 4 2 0", "input 4 2 4294967295"),
            ("93ac0e 0", "93ac0e 1"), ("slot 0", "slot 1"), ("93ab47", "93acc1"),
            ("93acf5 4", "93acf5 3"), ("93ad45", "93ad1d"), ("store 3", "store 2"),
            ("45 out", "145 out"),
        ]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                compare.check_calls([line.replace(old, new) for line in calls()])

    def test_exact_float_and_count(self):
        with self.assertRaises(ValueError):
            compare.compare("bias", [-0.0], [0.0], 1, [])
        with self.assertRaises(ValueError):
            compare.compare("bias", [1], [1], 1, [0])
        with self.assertRaises(ValueError):
            compare.entries(["pass 1"] * 3, "pass", 4)

    @unittest.skipUnless((CAPTURE / "after.json").exists(), "run the local trace first")
    def test_local_capture(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            copy = Path(tmp)
            for name in [*compare.DIGESTS, "before.json", "after.json"]:
                (copy / name).write_bytes((CAPTURE / name).read_bytes())
            compare.verify(copy)
            for name in compare.DIGESTS:
                path = copy / name
                original = path.read_bytes()
                path.write_bytes(original + b"extra\n")
                with self.subTest(name=name), self.assertRaises(ValueError):
                    compare.verify(copy)
                path.write_bytes(original)
            result = json.loads((copy / "after.json").read_text())
            for key, value in [("mapUid", ""), ("respawns", 1), ("declaredMs", 1),
                               ("timeMs", 239014), ("checkpoints", 117)]:
                (copy / "after.json").write_text(json.dumps({**result, key: value}))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    compare.verify(copy)
