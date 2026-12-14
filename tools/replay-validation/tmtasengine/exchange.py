"""Cached asynchronous TMX access. All request starts share a two-second gap."""

import asyncio
import json
import time
from contextlib import nullcontext
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def _download(endpoint: str) -> bytes:
    request = Request(
        "https://trackmania.exchange/" + endpoint,
        headers={"User-Agent": "tmtasengine/0.1 (offline replay validation)"},
    )
    with urlopen(request, timeout=45) as response:
        return response.read()


def _retry_delay(header):
    if not header:
        return 0
    try:
        return int(header)
    except ValueError:
        try:
            return parsedate_to_datetime(header).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return 0


class Exchange:
    def __init__(self, cache: Path, *, offline=False, refresh=False):
        self.cache = cache
        self.offline = offline
        self.refresh = refresh
        self.lock = asyncio.Lock()
        self.next_request = 0.0
        cache.mkdir(parents=True, exist_ok=True)

    def _request_lock(self):
        return nullcontext()

    async def _get(self, filename: str, endpoint: str) -> Path:
        path = self.cache / filename
        listing = filename.endswith(".json")
        async with self.lock:
            if path.is_file() and (self.offline or not (listing and self.refresh)):
                return path
            if self.offline:
                raise FileNotFoundError(f"Not cached: {path}")
            for attempt in range(3):
                async with self._request_lock():
                    await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                    self.next_request = time.monotonic() + 2
                    try:
                        data = await asyncio.to_thread(_download, endpoint)
                        break
                    # A connection can fail after urlopen returned the headers.
                    except (URLError, TimeoutError, ConnectionError, IncompleteRead) as exc:
                        delay = 0
                        if isinstance(exc, HTTPError):
                            if exc.code in (404, 410):
                                raise FileNotFoundError(f"Unavailable TMX file: {endpoint}") from exc
                            if exc.code != 429 and exc.code < 500:
                                raise
                            delay = _retry_delay(exc.headers.get("Retry-After"))
                        self.next_request = time.monotonic() + max(delay, 2 ** (attempt + 1))
                        if attempt == 2:
                            raise
            if listing:
                payload = json.loads(data)
                if not isinstance(payload, dict) or not isinstance(payload.get("Results"), list):
                    raise ValueError(f"Invalid TMX listing: {endpoint}")
            elif not data.startswith(b"GBX"):
                raise ValueError(f"Expected a GBX download from {endpoint}")
            with TemporaryDirectory(dir=self.cache) as tmp:
                stage = Path(tmp) / filename
                stage.write_bytes(data)
                stage.replace(path)
        return path

    async def maps(self, pack: int) -> list[dict]:
        query = urlencode({"fields": "MapId,Name,MapUid", "mappackid": pack, "count": 100})
        file = await self._get(f"pack-{int(pack)}.json", "api/maps?" + query)
        listing = json.loads(file.read_bytes())
        if listing.get("More"):
            raise ValueError("Packs over 100 maps are not supported")
        return listing["Results"]

    async def replays(self, map_id: int) -> list[dict]:
        query = urlencode({"mapid": map_id, "count": 100})
        file = await self._get(f"{int(map_id)}.json", "api/replays?" + query)
        return [r for r in json.loads(file.read_bytes())["Results"] if r.get("HasFile")]

    async def map(self, map_id: int) -> Path:
        return await self._get(f"{int(map_id)}.Map.Gbx", f"mapgbx/{int(map_id)}")

    async def replay(self, replay_id: int) -> Path:
        return await self._get(f"{int(replay_id)}.Replay.Gbx", f"recordgbx/{int(replay_id)}")
