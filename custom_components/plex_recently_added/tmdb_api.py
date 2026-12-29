# Modified for the tjuuljensen fork of Plex Recently Added, version 0.6.3.
"""Enrich selected Plex rows using bounded, cached TMDB requests."""

import asyncio
import logging
import re
from time import perf_counter, time

from aiohttp import ClientError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

TMDB_API_KEY = '1f7708bb9a218ab891a5d438b1b63992'
SEARCH_TTL = 7 * 86400
DETAILS_TTL = 86400
MISS_TTL = 3600
MAX_CONCURRENT = 4
BASE = "https://api.themoviedb.org/3"
EMPTY = {"trailer": None, "tmdb_rating": None, "tmdb_genres": None, "tmdb_id": None}


def lookup_key(kind, row):
    """Match the original title search including parenthesized suffix removal."""
    if kind not in ("movie", "show"):
        return None
    title = row.get("grandparentTitle", row.get("title", ""))
    title = re.sub(r"\s*\(.*?\)", "", title).strip()
    if not title:
        return None
    return ("tv" if kind == "show" else "movie") + ":" + title


class TMDB:
    """Share HA connections and a concurrency limit across config entries."""

    def __init__(self, hass):
        self.session = async_get_clientsession(hass)
        self.limit = hass.data.setdefault(DOMAIN + "_tmdb_limit", asyncio.Semaphore(MAX_CONCURRENT))
        self.cache = {}

    def restore(self, records):
        """Discard invalid records without breaking the next network refresh."""
        if not isinstance(records, dict):
            raise ValueError("Invalid metadata cache")
        self.cache = {}
        for key, record in records.items():
            if not isinstance(record, dict) or not isinstance(record.get("data"), dict):
                continue
            if not all(
                isinstance(record.get(field, 0), (float, int))
                for field in ("retry_at", "search_until", "details_until")
            ):
                continue
            if record.get("search_until") and not record["data"].get("tmdb_id"):
                continue
            self.cache[key] = record

    async def _get(self, path, stats, **params):
        stats["requests"] += 1
        async with self.session.get(
            BASE + path,
            params={"api_key": TMDB_API_KEY, **params},
            headers={"Accept-Encoding": "identity"},
            timeout=8,
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ValueError("TMDB request failed")
            payload = await response.json()
            if not isinstance(payload, dict):
                raise TypeError("Invalid TMDB response")
            return payload

    async def _lookup(self, key, now, stats):
        old = self.cache.get(key, {})
        if old.get("retry_at", 0) > now or (
            old.get("search_until", 0) > now and old.get("details_until", 0) > now
        ):
            stats["hits"] += 1
            return
        kind, title = key.split(":", 1)
        async with self.limit:
            try:
                search_until = old.get("search_until", 0)
                if search_until <= now:
                    result = await self._get(f"/search/{kind}", stats, query=title)
                    results = result["results"]
                    if results == []:
                        self.cache[key] = {"retry_at": now + MISS_TTL, "data": EMPTY}
                        return
                    identifier = int(results[0]["id"])
                    search_until = now + SEARCH_TTL
                else:
                    identifier = old["data"]["tmdb_id"]

                details = await self._get(
                    f"/{kind}/{identifier}", stats, append_to_response="videos"
                )
                videos = details.get("videos", {}).get("results", [])
                trailer = next(
                    (
                        "https://www.youtube.com/watch?v=" + video["key"]
                        for video in videos
                        if video.get("type") == "Trailer" and video.get("site") == "YouTube"
                    ),
                    None,
                )
                rating = details.get("vote_average") or 0
                float(rating)
                genres = [g["name"] for g in details.get("genres", [])]
                if not all(isinstance(g, str) for g in genres):
                    raise ValueError("Invalid genre")
                self.cache[key] = {
                    "search_until": search_until,
                    "details_until": now + DETAILS_TTL,
                    "data": {
                        "tmdb_id": identifier,
                        "tmdb_rating": rating,
                        "tmdb_genres": genres,
                        "trailer": trailer,
                    },
                }
            except (
                ClientError,
                OSError,
                ValueError,
                TypeError,
                KeyError,
                IndexError,
                AttributeError,
            ):
                # Never log the exception URL (it may contain the query and API key).
                stats["failed"] += 1
                self.cache[key] = {
                    **old,
                    "retry_at": now + MISS_TTL,
                    "data": old.get("data", EMPTY),
                }

    async def refresh(self, keys):
        started = perf_counter()
        now = time()
        stats = {"requests": 0, "hits": 0, "failed": 0}
        self.cache = {
            k: v
            for k, v in self.cache.items()
            if k in keys or max(v.get("search_until", 0), v.get("retry_at", 0)) > now
        }
        try:
            async with asyncio.timeout(25):
                await asyncio.gather(*(self._lookup(k, now, stats) for k in keys))
        except TimeoutError:
            _LOGGER.debug("TMDB batch deadline reached, retaining available metadata")
        _LOGGER.debug(
            "TMDB %.3f s, unique=%d hits=%d misses=%d requests=%d failures=%d",
            perf_counter() - started,
            len(keys),
            stats["hits"],
            len(keys) - stats["hits"],
            stats["requests"],
            stats["failed"],
        )

    def metadata(self, kind, row):
        return self.cache.get(lookup_key(kind, row), {}).get("data", EMPTY)
