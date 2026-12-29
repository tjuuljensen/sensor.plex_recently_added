# Modified for the tjuuljensen fork of Plex Recently Added, version 0.6.3.
"""Read local Plex data and enrich only the rows exposed by the sensors."""

import asyncio
import logging
from time import perf_counter
from xml.etree import ElementTree

from aiohttp import ClientError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import ACCEPTS, DEFAULT_PARSE_DICT, USER_AGENT
from .parser import parse_data, parse_library
from .tmdb_api import TMDB, lookup_key

_LOGGER = logging.getLogger(__name__)
# Persist only fields used to render sensors. Never store Plex request URLs,
# tokens, signed artwork URLs or full XML responses.
FIELDS = frozenset(
    [
        "type",
        "addedAt",
        "updatedAt",
        "originallyAvailableAt",
        "viewCount",
        "grandparentTitle",
        "parentTitle",
        "title",
        "parentIndex",
        "index",
        "duration",
        "studio",
        "Genre",
        "rating",
        "summary",
        "key",
        "thumb",
        "parentThumb",
        "grandparentThumb",
        "art",
        "grandparentArt",
    ]
)


class FailedToLogin(Exception):
    """The configured Plex server could not be queried."""


def select_rows(rows, limit):
    """Preserve Plex ordering on ties and never drop repeated episodes."""
    return sorted(rows, key=lambda row: row["addedAt"], reverse=True)[:limit]


def snapshot_row(row):
    result = {k: v for k, v in row.items() if k in FIELDS}
    for key in ("key", "thumb", "parentThumb", "grandparentThumb", "art", "grandparentArt"):
        if key in result:
            result[key] = result[key].partition("?")[0]
    return result


class PlexApi:
    def __init__(
        self,
        hass,
        name,
        ssl,
        token,
        max,
        on_deck,
        host,
        port,
        section_types,
        section_libraries,
        exclude_keywords,
    ):
        self._hass = hass
        self._session = async_get_clientsession(hass)
        self._base = f"http{'s' if ssl else ''}://{host}:{port}"
        self._token = token
        self._max = max
        self._endpoint = "onDeck" if on_deck else "recentlyAdded"
        self._types = section_types
        self._libraries = section_libraries
        self._exclude_keywords = exclude_keywords
        self._images = f"/{name.lower() + '_' if name else ''}plex_recently_added"
        self.tmdb = TMDB(hass)
        self.snapshot = {}

    async def _xml(self, path, **params):
        try:
            async with self._session.get(
                self._base + path,
                params=params,
                headers={"X-Plex-Token": self._token, "User-Agent": USER_AGENT, "Accept": ACCEPTS},
                timeout=10,
                allow_redirects=False,
            ) as response:
                if response.status != 200 or response.content_type not in (
                    "application/xml",
                    "text/xml",
                ):
                    raise FailedToLogin
                return ElementTree.fromstring(await response.read())
        except (ClientError, OSError, ValueError, ElementTree.ParseError):
            raise FailedToLogin from None

    async def discover(self):
        """Validate credentials and discover libraries without requesting TMDB data."""
        started = perf_counter()
        info = await self._xml("/")
        info_done = perf_counter()
        root = await self._xml("/library/sections/all")
        libraries = []
        sections = []
        for lib in root.findall("Directory"):
            title = lib.get("title")
            libraries.append(title)
            kind = lib.get("type")
            if kind in self._types and (not self._libraries or title in self._libraries):
                sections.append((lib.get("key"), kind))
        _LOGGER.debug(
            "Plex server info %.3f s, library discovery %.3f s, selected=%d",
            info_done - started,
            perf_counter() - info_done,
            len(sections),
        )
        return info.get("machineIdentifier"), libraries, sections

    async def _section(self, key, kind, previous, limit):
        async with limit:
            started = perf_counter()
            try:
                root = await self._xml(
                    f"/library/sections/{key}/{self._endpoint}",
                    **{"X-Plex-Container-Start": 0, "X-Plex-Container-Size": self._max * 2},
                )
                rows = parse_library(root)
                selected = select_rows([r for r in rows if r.get("addedAt")], self._max)
                _LOGGER.debug(
                    "Plex library %s (%s) %.3f s, fetched=%d",
                    key,
                    kind,
                    perf_counter() - started,
                    len(rows),
                )
                return {"kind": kind, "rows": [snapshot_row(r) for r in selected]}, True
            except FailedToLogin:
                _LOGGER.debug(
                    "Plex library %s (%s) failed in %.3f s, using previous rows",
                    key,
                    kind,
                    perf_counter() - started,
                )
                fallback = previous.get(key)
                if not fallback or fallback["kind"] != kind:
                    fallback = {"kind": kind, "rows": []}
                return fallback, False

    def selected(self):
        grouped = {}
        for section in self.snapshot.get("sections", {}).values():
            grouped.setdefault(section["kind"], []).extend(section["rows"])
        return {kind: select_rows(rows, self._max) for kind, rows in grouped.items()}

    def render(self, online=False):
        """Regenerate signed URLs from unsigned Plex fields on every restore."""
        grouped = self.selected()
        for kind, rows in grouped.items():
            grouped[kind] = [dict(row, **self.tmdb.metadata(kind, row)) for row in rows]

        output = {}
        for kind in ("all", *self._types):
            rows = grouped if kind == "all" else grouped.get(kind, [])
            parsed = parse_data(
                self._hass,
                rows,
                self._max,
                self._base,
                self._token,
                self.snapshot.get("identifier"),
                kind,
                self._images,
                kind == "all",
            )
            output[kind] = {"data": [DEFAULT_PARSE_DICT, *parsed]}
        return {
            "data": output,
            "online": online,
            "libraries": self.snapshot.get("libraries", list(self._libraries)),
        }

    async def update(self):
        identifier, libraries, sections = await self.discover()
        previous = {}
        if self.snapshot.get("identifier") == identifier:
            previous = self.snapshot.get("sections", {})
        limit = asyncio.Semaphore(4)
        results = await asyncio.gather(
            *(self._section(key, kind, previous, limit) for key, kind in sections)
        )
        if results and not any(success for _, success in results):
            raise FailedToLogin
        self.snapshot = {
            "identifier": identifier,
            "libraries": libraries,
            "sections": {
                key: result for (key, _), (result, _) in zip(sections, results, strict=True)
            },
        }
        started = perf_counter()
        selected = self.selected()
        keys = {
            key for kind, rows in selected.items() for row in rows if (key := lookup_key(kind, row))
        }
        _LOGGER.debug(
            "Selection and deduplication %.3f s, rows=%d unique searches=%d",
            perf_counter() - started,
            sum(map(len, selected.values())),
            len(keys),
        )
        await self.tmdb.refresh(keys)
        return self.render(online=True)
