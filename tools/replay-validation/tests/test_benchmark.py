import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tmtasengine.benchmark import error_kind, simulate, verdict
from tmtasengine.exchange import Exchange
from tmtasengine.sample import pinned, sample


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.row = {"mapUid": "a", "declaredMs": 1234}
        run = dict(self.row, timeMs=1233, checkpoints=2, respawns=1)
        self.row.update(server=dict(run, status="valid"), gearbox=run)

    def test_compare_against_server_even_if_recording_differs(self):
        self.assertEqual(verdict(self.row), "exact")
        self.row["gearbox"]["timeMs"] = 1234
        self.assertEqual(verdict(self.row), "mismatch")

    def test_signal_with_stderr_is_still_a_process_failure(self):
        for code in (-9, -11):
            failure = subprocess.CompletedProcess([], code, stderr=b"adapter diagnostic")
            with patch("tmtasengine.benchmark.subprocess.run", return_value=failure):
                with self.assertRaisesRegex(RuntimeError, f"Gearbox exit {code}") as caught:
                    simulate("sim", "packs", "file")
                self.assertEqual(error_kind(str(caught.exception)), "transient")

    def test_only_unambiguous_unofficial_car_diagnostics_are_excluded(self):
        for name in ("CarSport", "CarSnow", "CarRally", "CarDesert", "carsport", "", "BayCar failed"):
            with self.subTest(name=name):
                self.assertEqual(error_kind(f"unsupported session car {name}"), "adapter_error")
        self.assertEqual(error_kind("Error: unsupported session car BayCar"), "unsupported_vehicle")
        self.assertEqual(error_kind("failed parsing unsupported session car BayCar"), "adapter_error")
        self.assertEqual(error_kind("unsupported session car BayCar", server=True), "transient")

    def test_missing_embedded_map_is_a_replay_error_in_both_playback_apis(self):
        for cause in ("missing embedded map", "replay has no embedded map"):
            with self.subTest(cause=cause):
                message = f"Error: decode embedded map\n\nCaused by:\n    {cause}"
                self.assertEqual(error_kind(message), "replay_error")
        self.assertEqual(error_kind("Error: decode embedded map\n\nCaused by:\n    bad chunk"), "adapter_error")

    def test_incomplete_race_is_terminal_only_as_a_server_verdict(self):
        message = "No validated result for 224087.Replay.Gbx: incomplete race\n\nStarting Trackmania"
        self.assertEqual(error_kind(message, server=True), "replay_error")
        self.assertEqual(error_kind(message), "adapter_error")
        self.assertEqual(error_kind("Timed out\n" + message, server=True), "transient")
        self.assertEqual(error_kind(message.replace("incomplete race", "unknown"), server=True), "transient")

    def test_counts_required(self):
        for field in ["respawns", "checkpoints"]:
            with self.subTest(field=field):
                updated = {**self.row["server"], field: 0}
                self.assertEqual(verdict({**self.row, "server": updated}), "mismatch")
                updated[field] = None
                self.assertEqual(verdict({**self.row, "server": updated}), "incomplete")

    def test_missing_finishes_and_errors_never_exact(self):
        for key, label in [("server", "no_server_finish"), ("gearbox", "no_gearbox_finish")]:
            for edit, outcome in [
                ({"timeMs": None}, label),
                ({"mapUid": "b"}, "identity"),
                ({"declaredMs": 999}, "identity"),
                ({"error": "unsupported"}, "error"),
            ]:
                with self.subTest(key=key, edit=edit):
                    self.assertEqual(verdict({**self.row, key: {**self.row[key], **edit}}), outcome)


class SampleTests(unittest.IsolatedAsyncioTestCase):
    async def test_seeded_draw_fewer_than_five_and_deduplication(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            client = AsyncMock(spec=Exchange)
            client.offline = False

            def get(name, endpoint):
                if name.startswith("maps-"):
                    rows = [
                        {"MapId": i, "MapUid": uid, "ReplayCount": n, "Type": ty}
                        for i, uid, n, ty in [
                            (1, "a", 10, 0),
                            (2, "a", 10, 0),
                            (3, "b", 1, 0),
                            (4, "c", 1, 2),
                            (5, "d", 0, 0),
                            (6, "e", 1, 0),
                        ]
                    ]
                else:
                    mid = int(name.split("-")[1].split(".")[0])
                    rows = [
                        {"ReplayId": mid * 100 + i, "ReplayTime": 100, "HasFile": mid != 6}
                        for i in range(10 if mid in (1, 2) else 1)
                    ]
                path = folder / name
                path.write_text(json.dumps({"More": False, "Results": rows}))
                return path

            client._get.side_effect = get

            async def draw():
                return [row async for row in sample(client, 123, 6, 2) if row["replays"]]

            first = await draw()
            self.assertEqual(first, await draw())
            self.assertEqual({m["mapUid"]: len(m["replays"]) for m in first}, {"a": 5, "b": 1})
            self.assertEqual(len({r["replayId"] for m in first for r in m["replays"]}), 6)

    async def test_pinned_files_are_verified_before_simulation(self):

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            data = b"GBX example"
            digest = hashlib.sha256(data).hexdigest()
            manifest = cache / "sample.csv"
            manifest.write_text(
                f"map_id,listed_uid,replay_id,tmx_ms,replay_sha256\n12,uid,34,5678,{digest}\n"
            )
            path = cache / "34.Replay.Gbx"
            path.write_bytes(data)
            client = Exchange(cache, offline=True)
            self.assertEqual(
                [m async for m in pinned(client, manifest)],
                [{"mapId": 12, "mapUid": "uid", "replays": [{"replayId": 34, "declaredMs": 5678}]}],
            )
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                await anext(pinned(client, manifest))
