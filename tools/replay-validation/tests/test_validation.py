import unittest

from tmtasengine.reference import exact_match


class MatchTests(unittest.TestCase):
    def test_strict_result(self):
        drive = {"timeMs": 17685, "checkpointsMs": [7501, 12112, 17685], "respawns": 0}
        result = {"valid": True, "timeMs": 17685, "checkpoints": 3, "respawns": 0}
        self.assertTrue(exact_match(drive, result))
        for changes in [
            {"valid": None},
            {"valid": False},
            {"timeMs": 17684},
            {"timeMs": None},
            {"checkpoints": 2},
            {"respawns": 1},
            {"respawns": None},
        ]:
            with self.subTest(changes=changes):
                self.assertFalse(exact_match(drive, result | changes))
        self.assertTrue(exact_match(drive | {"respawns": None}, result))
