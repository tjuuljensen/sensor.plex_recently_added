"""Simulated Plex and TMDB responses. No external servers are contacted."""

import asyncio
from collections import Counter

import pytest
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.plex_recently_added import plex_api, tmdb_api
from custom_components.plex_recently_added.const import DOMAIN

pytest_plugins = "pytest_homeassistant_custom_component"

CONFIG = {
    "name": "Home Plex",
    "api_key": "test-token",
    "host": "plex.example",
    "port": 32400,
    "ssl": False,
    "verify_ssl": False,
    "section_types": ["show", "movie"],
    "max": 5,
    "on_deck": False,
}
BASE = "sensor.home_plex_plex_recently_added"


class Response:
    def __init__(self, value, status=200):
        self.value = value
        self.status = status
        self.content_type = "application/xml"

    async def read(self):
        return self.value.encode()

    async def json(self):
        return self.value


class Request:
    def __init__(self, session, url, kwargs):
        self.server = session
        self.url = url
        self.kwargs = kwargs

    async def __aenter__(self):
        return await self.server.respond(self.url, self.kwargs)

    async def __aexit__(self, *exc):
        pass


class Server:
    """Five movie libraries, two show libraries, three unique series."""

    def __init__(self):
        self.count = Counter()
        self.block_plex = asyncio.Event()
        self.block_plex.set()
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.failed = set()
        self.tmdb_error = None
        self.no_match = False
        self.active = self.peak = 0
        self.sizes = [10, 9, 10, 2, 0, 10, 10]
        self.types = ["movie"] * 4 + ["show", "show", "movie"]
        self.revision = 0
        self.queries = []
        self.on_deck = False

    def get(self, url, **kwargs):
        return Request(self, url, kwargs)

    async def respond(self, url, kwargs):
        assert kwargs["allow_redirects"] is False
        if url.startswith(tmdb_api.BASE):
            assert kwargs["timeout"] == 8
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                await asyncio.sleep(0)
                if "/search/" in url:
                    self.count["search"] += 1
                    self.queries.append(kwargs["params"]["query"])
                    if self.tmdb_error == "search":
                        raise TimeoutError
                    return Response({"results": [] if self.no_match else [{"id": 25}]})
                self.count["details"] += 1
                if self.tmdb_error == "details":
                    return Response({}, 503)
                return Response(
                    {
                        "genres": [{"name": "Drama"}],
                        "vote_average": 7.89,
                        "videos": {
                            "results": [{"site": "YouTube", "type": "Trailer", "key": "video"}]
                        },
                    }
                )
            finally:
                self.active -= 1

        assert url.startswith("http://plex.example:32400/")
        assert kwargs["timeout"] == 10
        assert kwargs["headers"]["X-Plex-Token"] == CONFIG["api_key"]
        self.count["plex"] += 1
        if url.endswith("/"):
            self.started.set()
            try:
                await self.block_plex.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            if "server" in self.failed:
                raise TimeoutError
            return Response('<MediaContainer machineIdentifier="machine"/>')
        if url.endswith("/all"):
            sections = "".join(
                f'<Directory key="{i}" type="{kind}" title="Library {i}"/>'
                for i, kind in enumerate(self.types)
            )
            return Response(f"<MediaContainer>{sections}</MediaContainer>")

        assert url.endswith("/onDeck" if self.on_deck else "/recentlyAdded")
        key = int(url.split("/")[-2])
        if key in self.failed:
            return Response("", 500)
        rows = []
        for i in range(self.sizes[key]):
            ident = 100 * key + i
            added = 1700000000 + 10 * i + key + self.revision
            kind = self.types[key]
            if kind == "show":
                attrs = (
                    f'type="episode" grandparentTitle="Series {i % 3}" title="Episode {i}" '
                    f'parentIndex="1" index="{i}" grandparentThumb="/library/metadata/{ident}/thumb/12" '
                    f'grandparentArt="/library/metadata/{ident}/art/34"'
                )
            else:
                attrs = (
                    f'type="{kind}" title="Film {ident} (2024)" '
                    f'thumb="/library/metadata/{ident}/thumb/12" art="/library/metadata/{ident}/art/34"'
                )
            tag = {"artist": "Directory", "photo": "Photo"}.get(kind, "Video")
            rows.append(
                f'<{tag} {attrs} key="/library/metadata/{ident}" addedAt="{added}" '
                f'duration="600000" summary="Test summary"/>'
            )
        return Response("<MediaContainer>" + "".join(rows) + "</MediaContainer>")


@pytest.fixture(autouse=True)
def enable_plex(enable_custom_integrations):
    """Enable loading local integrations."""


@pytest.fixture
async def server(hass, monkeypatch):
    assert await async_setup_component(hass, "http", {})
    server = Server()
    for module in (plex_api, tmdb_api):
        monkeypatch.setattr(module, "async_get_clientsession", lambda hass: server)
    monkeypatch.setattr(tmdb_api, "TMDB_API_KEY", "fake-test-key")
    return server


@pytest.fixture
def entry(hass, server):
    config = MockConfigEntry(domain=DOMAIN, data=dict(CONFIG))
    config.add_to_hass(hass)
    return config
