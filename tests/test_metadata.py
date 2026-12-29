"""Regression coverage for cache expiry, failure isolation and Plex fields."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.plex_recently_added import tmdb_api
from custom_components.plex_recently_added.coordinator import cache_store
from custom_components.plex_recently_added.parser import parse_data
from custom_components.plex_recently_added.plex_api import snapshot_row
from custom_components.plex_recently_added.redirect import ImagesRedirect
from custom_components.plex_recently_added.tmdb_api import TMDB, lookup_key

from .conftest import BASE, CONFIG, Response
from .test_integration import rows, setup


@pytest.fixture
def clock(monkeypatch):
    now = [1000000]
    monkeypatch.setattr(tmdb_api, "time", lambda: now[0])
    return now


async def test_lookup_lifetimes_and_transient_errors(hass, server, clock):
    client = TMDB(hass)
    key = "tv:Series"
    await client.refresh({key})
    initial = client.cache[key]["data"]
    assert server.count == {"search": 1, "details": 1}
    clock[0] += 86400 - 1
    await client.refresh({key})
    assert server.count == {"search": 1, "details": 1}
    clock[0] += 1
    server.tmdb_error = "details"
    await client.refresh({key})
    assert server.count == {"search": 1, "details": 2}
    assert client.cache[key]["data"] == initial
    clock[0] += 3599
    await client.refresh({key})
    assert server.count["details"] == 2
    server.tmdb_error = None
    clock[0] += 1
    await client.refresh({key})
    assert server.count == {"search": 1, "details": 3}
    clock[0] = 1000000 + 7 * 86400
    await client.refresh({key})
    assert server.count == {"search": 2, "details": 4}
    clock[0] += 7 * 86400
    await client.refresh(set())
    assert client.cache == {}


async def test_negative_search_cache(hass, server, clock):
    client = TMDB(hass)
    server.no_match = True
    await client.refresh({"movie:New"})
    assert server.count == {"search": 1}
    clock[0] += 3599
    server.no_match = False
    await client.refresh({"movie:New"})
    assert server.count == {"search": 1}
    clock[0] += 1
    await client.refresh({"movie:New"})
    assert server.count == {"search": 2, "details": 1}


async def test_request_limit_shared_and_cancellation(hass, monkeypatch, server):
    clients = [TMDB(hass), TMDB(hass)]
    assert clients[0].limit is clients[1].limit
    started = asyncio.Event()
    calls = []

    async def stalled(*args, **kwargs):
        calls.append(True)
        if len(calls) == 4:
            started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(server, "respond", stalled)
    tasks = [
        asyncio.create_task(client.refresh({f"tv:Show {i}" for i in range(10)}))
        for client in clients
    ]
    async with asyncio.timeout(2):
        await started.wait()
        assert len(calls) == 4
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(r, asyncio.CancelledError) for r in results)
        assert not clients[0].limit.locked()


@pytest.mark.parametrize("error", ["search", "details"])
async def test_tmdb_failure_keeps_plex_results(hass, server, entry, error):
    server.tmdb_error = error
    await setup(hass, entry)
    assert hass.states.get(BASE).state == "Online"
    assert len(rows(hass)) == 10
    assert all(not r["trailer"] and r["poster"] and r["deep_link"] for r in rows(hass))
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_section_failure_keeps_its_cache(hass, entry, server):
    coordinator = await setup(hass, entry)
    shows = rows(hass, "_show")
    movies = rows(hass, "_movie")
    server.failed.add(5)
    server.revision = 100
    await coordinator.async_refresh()
    assert rows(hass, "_show") == shows
    assert rows(hass, "_movie") != movies
    server.failed.update(range(7))
    await coordinator.async_refresh()
    assert hass.states.get(BASE).state == "Offline"
    assert len(rows(hass)) == 10
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_corrupt_store_recovers(hass, server, entry):
    await setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    store = cache_store(hass, entry)
    data = await store.async_load()
    data["snapshot"] = {"sections": "bad"}
    await store.async_save(data)
    await setup(hass, entry)
    assert len(rows(hass)) == 10
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_music_and_photos(hass, server, entry):
    server.types = ["artist", "photo"]
    server.sizes = [2, 1]
    hass.config_entries.async_update_entry(entry, data={**CONFIG, "section_types": server.types})
    await setup(hass, entry)
    assert server.count == {"plex": 4}
    assert len(rows(hass, "_artist")) == 2
    assert len(rows(hass, "_photo")) == 1
    assert len(rows(hass)) == 3
    assert await hass.config_entries.async_unload(entry.entry_id)


def test_distinct_lookup_types_and_titles():
    row = {"title": "Title (2020)"}
    assert lookup_key("movie", row) == "movie:Title"
    assert lookup_key("show", row) == "tv:Title"
    assert lookup_key("show", {**row, "grandparentTitle": "Series"}) == "tv:Series"
    assert lookup_key("photo", row) is None


async def test_plex_fields_override_tmdb(hass, server):
    row = snapshot_row(
        {
            "key": "/library/metadata/101?X-Plex-Token=secret",
            "title": "Plex",
            "type": "movie",
            "addedAt": "1700000000",
            "viewCount": "3",
            "rating": "8.9",
            "Genre": ["One", "Two", "Three", "Four"],
            "originallyAvailableAt": "2000-01-01",
            "studio": "Studio",
            "thumb": "/library/metadata/101/thumb/10?authSig=secret",
            "unused": "private",
        }
    )
    assert "secret" not in repr(row) and "unused" not in row
    row.update(tmdb_rating=2, tmdb_genres=["TMDB"])
    item = parse_data(hass, [row], 5, "http://plex.example", "", "abc", "movie", "/images")[0]
    assert item["rating"] == "\u2605 8.9"
    assert item["genres"] == "One, Two, Three"
    assert item["aired"] == "2000-01-01"
    assert item["flag"] is False
    assert item["studio"] == "Studio"
    assert item["deep_link"].endswith("metadata%2F101")


@pytest.mark.parametrize("status", [200, 304, 404])
async def test_poster_route_and_conditional_headers(hass, server, entry, status):
    view = ImagesRedirect(hass, entry)
    assert view.url == "/home plex_plex_recently_added"
    result = Response("image", status)
    result.headers = {"Content-Type": "image/jpeg", "ETag": "abc"}
    server.respond = AsyncMock(return_value=result)
    view._session = server
    request = SimpleNamespace(
        query={"metadata": "1", "thumb": "2"}, headers={"If-None-Match": "abc"}
    )
    response = await view.get(request)
    assert response.status == status
    url, options = server.respond.await_args.args
    assert url.endswith("/library/metadata/1/thumb/2")
    assert options["headers"]["X-Plex-Token"] == CONFIG["api_key"]
    assert options["headers"]["If-None-Match"] == "abc"
    if status == 200:
        assert response.headers["ETag"] == "abc"
        assert response.body == b"image"


async def test_bad_cache_expiry_does_not_break_refresh(hass, server, entry):
    await setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    store = cache_store(hass, entry)
    data = await store.async_load()
    first = next(iter(data["metadata"].values()))
    first["search_until"] = "broken"
    await store.async_save(data)
    await setup(hass, entry)
    assert len(rows(hass)) == 10
    assert server.count["search"] == 9
    assert server.count["details"] == 9
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cache_write_failure_and_retry(hass, server, entry, monkeypatch):
    coordinator = await setup(hass, entry)
    before = rows(hass)
    store = coordinator._store
    save = AsyncMock(side_effect=OSError("disk full"))
    monkeypatch.setattr(store, "async_save", save)
    server.revision += 1
    await coordinator.async_refresh()
    assert rows(hass) != before
    assert hass.states.get(BASE).state == "Online"
    save.side_effect = None
    await coordinator.async_refresh()
    assert save.await_count == 2
    await coordinator.async_refresh()
    assert save.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)
