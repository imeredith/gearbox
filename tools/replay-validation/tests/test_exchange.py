import asyncio
import io
import unittest
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError

from tmtasengine import exchange


class ExchangeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.download = self.enterContext(patch.object(exchange, "_download"))

    async def test_shared_spacing_including_retries(self):
        client = exchange.Exchange(self.cache)
        now = 0
        starts = []

        async def sleep(seconds):
            nonlocal now
            now += seconds
            await asyncio.sleep(0)

        def download(endpoint):
            starts.append((endpoint.split("?")[0], now))
            if len(starts) == 1:
                raise TimeoutError()
            if len(starts) == 2:
                error = HTTPError(endpoint, 429, "busy", {"Retry-After": "7"}, io.BytesIO())
                error.close()
                raise error
            return b'{"Results":[]}' if endpoint.startswith("api/") else b"GBX"

        self.download.side_effect = download
        with patch.object(exchange, "time") as clock, patch.object(exchange, "asyncio") as loop:
            clock.monotonic.side_effect = lambda: now
            loop.sleep = sleep
            loop.to_thread = asyncio.to_thread
            await asyncio.gather(
                client.maps(42), client.map(1), client.replays(1), client.replay(2)
            )
        self.assertEqual(
            starts,
            [
                ("api/maps", 0),
                ("api/maps", 2),
                ("api/maps", 9),
                ("mapgbx/1", 11),
                ("api/replays", 13),
                ("recordgbx/2", 15),
            ],
        )

    async def test_interrupted_reads_retry_before_caching(self):
        client = exchange.Exchange(self.cache)
        self.download.side_effect = [
            ConnectionResetError(104, "Connection reset by peer"),
            IncompleteRead(b"GBXpartial", 42),
            b"GBXcomplete",
        ]
        with patch.object(exchange, "time") as clock, patch.object(exchange, "asyncio") as loop:
            clock.monotonic.return_value = 1
            loop.to_thread = asyncio.to_thread
            delays = []

            async def sleep(seconds):
                self.assertFalse((self.cache / "2.Replay.Gbx").exists())
                delays.append(seconds)
                clock.monotonic.return_value += seconds

            loop.sleep = sleep
            path = await client.replay(2)
        self.assertEqual(delays, [0, 2, 4])
        self.assertEqual(path.read_bytes(), b"GBXcomplete")

    async def test_interrupted_download_stops_after_three_attempts(self):
        client = exchange.Exchange(self.cache)
        self.download.side_effect = IncompleteRead(b"GBXpartial", 42)
        with patch.object(exchange, "asyncio") as loop:
            loop.to_thread = asyncio.to_thread
            loop.sleep = AsyncMock()
            with self.assertRaises(IncompleteRead):
                await client.map(3)
        self.assertEqual(self.download.call_count, 3)
        self.assertFalse((self.cache / "3.Map.Gbx").exists())

    async def test_offline_never_refreshes_or_downloads(self):
        client = exchange.Exchange(self.cache, offline=True, refresh=True)
        (self.cache / "pack-42.json").write_text('{"Results":[{"MapId":1}]}')
        track = self.cache / "1.Map.Gbx"
        track.write_bytes(b"GBX")
        self.assertEqual(await client.maps(42), [{"MapId": 1}])
        self.assertEqual(await client.map(1), track)
        with self.assertRaises(FileNotFoundError):
            await client.replay(2)
        self.download.assert_not_called()

    async def test_bad_payloads_do_not_pollute_cache(self):
        self.download.return_value = b"<html>unavailable</html>"
        with self.assertRaises(ValueError):
            await exchange.Exchange(self.cache).replay(2)
        self.assertFalse((self.cache / "2.Replay.Gbx").exists())
        listing = self.cache / "1.json"
        listing.write_bytes(b'{"Results":[]}')
        self.download.return_value = b'{"Results":null}'
        with self.assertRaises(ValueError):
            await exchange.Exchange(self.cache, refresh=True).replays(1)
        self.assertEqual(listing.read_bytes(), b'{"Results":[]}')
