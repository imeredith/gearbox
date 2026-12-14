# SPDX-License-Identifier: GPL-3.0-or-later
"""python3 -m unittest tests.test_crystal_groups"""
import unittest

from tools.crystal_groups.report import NONE, changes, select


def layer(name, used, parents, faces):
    groups = [[0, u, NONE if p is None else p] for u, p in zip(used, parents)]
    return {"id": name, "groupIds": list(range(len(used))), "groups": groups, "now": faces}


def total(layers, refs, server):
    return sum(select(layers, refs, server)[0].values())


class Selection(unittest.TestCase):
    def test_map_37160(self):
        layers = [layer("L", [1]+[0]*7, [None]*8, [984]+[0]*7)]
        refs = [(g, "L") for g in range(8)]
        self.assertEqual(total(layers, refs, False), 984)
        self.assertEqual(total(layers, refs, True), 7872)

    def test_unused_group_crosses_layers(self):
        layers = [layer("A", [1], [None], [10]), layer("B", [1, 0], [None]*2, [5, 0])]
        self.assertEqual(total(layers, [(1, "B")], False), 0)
        self.assertEqual(total(layers, [(1, "B")], True), 15)

    def test_parent_and_child_both_count(self):
        layers = [layer("L", [1, 1], [None, 0], [3, 4])]
        for server in (False, True):
            self.assertEqual(total(layers, [(0, "L"), (1, "L")], server), 11)

    def test_unused_parent_cuts_the_chain(self):
        layers = [layer("L", [1, 0, 1], [None, 0, 1], [0, 0, 4])]
        self.assertEqual(total(layers, [(0, "L")], False), 4)
        self.assertEqual(total(layers, [(0, "L")], True), 0)

    def test_cycles_and_missing_references_end(self):
        layers = [layer("L", [1, 1], [1, 0], [1, 2])]
        self.assertEqual(total(layers, [(0, "L"), (9, "L"), (0, "gone")], True), 3)


class Changes(unittest.TestCase):
    def test_copies_come_from_the_recorded_deformation(self):
        geometry = {"event": "geometry", "kind": 0, "enabled": True, "collidable": True, "id": "L",
                    "groupIds": [0, 1], "groups": [[0, 1, NONE], [0, 0, NONE]], "faces": [6, 0]}
        modifier = {"event": "modifier", "kind": 12, "enabled": True, "refs": [[0, "L"], [1, "L"]],
                    "collision": [[6, 0]], "trigger": []}
        crystal = {"layers": [geometry, {**modifier, "collision": []}],
                   "build": [geometry, modifier, {"event": "deform", "faces": 6, "repeats": 4}]}
        found = next(c for c in changes(crystal) if c["mesh"] == "collision")
        self.assertEqual((found["oursFaces"], found["serverFaces"], found["copies"], found["effect"]), (6, 12, 4, "repeats"))
        self.assertFalse(found["approximate"])


if __name__ == "__main__":
    unittest.main()
