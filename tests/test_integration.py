"""Exercise config entry setup, HA sensors, cache and polling."""

import asyncio
import json
import logging
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.http.auth import async_sign_path
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.plex_recently_added.const import DEFAULT_PARSE_DICT, DOMAIN
from custom_components.plex_recently_added.coordinator import cache_store

from .conftest import BASE, CONFIG


def rows(hass, suffix=""):
    data = hass.states.get(BASE + suffix).attributes["data"]
    assert data[0] == DEFAULT_PARSE_DICT
    return data[1:]


async def setup(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return hass.data[DOMAIN][entry.entry_id]


async def test_setup_before_network_and_exact_outputs(hass, entry, server, caplog):
    server.block_plex.clear()
    caplog.set_level(logging.DEBUG, logger="custom_components.plex_recently_added")
    try:
        async with asyncio.timeout(5):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=False)
            await server.started.wait()
        assert rows(hass) == []
        assert hass.states.get(BASE).state == "Offline"
        assert server.count == {"plex": 1}
        registry = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        assert {e.entity_id: e.unique_id for e in registry} == {
            BASE + suffix: "test-token_Plex_Recently_Added" + suffix.title()
            for suffix in ("", "_movie", "_show")
        }
    finally:
        server.block_plex.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert server.count == {"plex": 9, "search": 8, "details": 8}
    assert server.peak == 4
    assert len(set(server.queries)) == 8
    assert all("(" not in name for name in server.queries)
    assert hass.states.get(BASE).state == "Online"
    movies = rows(hass, "_movie")
    shows = rows(hass, "_show")
    assert [r["title"] for r in movies] == [f"Film {i} (2024)" for i in (609, 209, 9, 608, 208)]
    assert [r["episode"] for r in shows] == [f"Episode {i}" for i in range(9, 4, -1)]
    assert rows(hass) == sorted(movies + shows, key=lambda x: x["airdate"], reverse=True)
    for row in rows(hass):
        assert row["tmdb_id"] == 25
        assert row["rating"] == "\u2605 7.9"
        assert row["trailer"].endswith("watch?v=video")
        assert row["genres"] == "Drama"
        assert row["runtime"] == 10
        assert row["flag"]
        assert row["deep_link"].startswith(
            "http://plex.example:32400/web/index.html#!/server/machine"
        )
        assert "plex_recently_added?metadata=" in row["poster"]
        assert "authSig=" in row["poster"] and "authSig=" in row["fanart"]
    assert shows[0]["number"] == "S01E09"
    assert shows[0]["season_num"] == "1"
    assert shows[0]["episode_num"] == "9"
    for label in (
        "Cache restore",
        "Setup complete",
        "library discovery",
        "Plex library",
        "Selection and deduplication",
        "requests=16",
        "Initial refresh completed",
    ):
        assert label in caplog.text
    for secret in ("test-token", "fake-test-key", "Film 609", "authSig="):
        assert secret not in "\n".join(
            r.getMessage() for r in caplog.records if r.name.startswith("custom_components.")
        )
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cache_restore_poll_and_recovery(hass, entry, server):
    coordinator = await setup(hass, entry)
    before = rows(hass)
    cache = await cache_store(hass, entry).async_load()
    for secret in ("test-token", "fake-test-key", "authSig=", "X-Plex-Token"):
        assert secret not in json.dumps(cache)
    assert len(cache["metadata"]) == 8
    # The next HA process will have a different signing secret. Verify that
    # restored rows request a fresh signature instead of storing old URLs.
    assert "authSig=" not in json.dumps(cache["snapshot"])
    assert coordinator.update_interval == timedelta(minutes=10)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=11))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert server.count == {"plex": 18, "search": 8, "details": 8}
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.data.pop("plex_recently_added_signed_paths", None)
    server.failed.add("server")
    server.block_plex.clear()
    try:
        with patch(
            "custom_components.plex_recently_added.parser.async_sign_path", wraps=async_sign_path
        ) as sign:
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=False)
            assert sign.call_count == 20
            restored = rows(hass)
            assert all(
                "authSig=" in row["poster"] and "authSig=" in row["fanart"] for row in restored
            )
            assert [
                {k: v for k, v in row.items() if k not in ("poster", "fanart")} for row in restored
            ] == [{k: v for k, v in row.items() if k not in ("poster", "fanart")} for row in before]
    finally:
        server.block_plex.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(BASE).state == "Offline"
    assert rows(hass) == restored
    server.failed.clear()
    server.revision = 10
    await hass.data[DOMAIN][entry.entry_id].async_refresh()
    assert hass.states.get(BASE).state == "Online"
    assert rows(hass)[0]["airdate"] > before[0]["airdate"]
    assert server.count["search"] == server.count["details"] == 8
    await hass.config_entries.async_remove(entry.entry_id)
    assert await cache_store(hass, entry).async_load() is None


async def test_unload_cancels_pending_refresh(hass, server, entry):
    server.block_plex.clear()
    async with asyncio.timeout(5):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await server.started.wait()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await server.cancelled.wait()
    assert entry.entry_id not in hass.data[DOMAIN]


async def test_changed_selection_does_not_restore_stale_media(hass, server, entry):
    await setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    server.on_deck = True
    hass.config_entries.async_update_entry(
        entry, data={**CONFIG, "section_libraries": ["Library 0"], "on_deck": True, "max": 2}
    )
    server.failed.add("server")
    coordinator = await setup(hass, entry)
    assert rows(hass) == []
    server.failed.clear()
    await coordinator.async_refresh()
    assert len(rows(hass)) == 2 and rows(hass, "_show") == []
    assert len(coordinator.data["libraries"]) == 7
    assert await hass.config_entries.async_unload(entry.entry_id)
