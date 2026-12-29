"""Verify validation and options continue to work with deferred entry setup."""

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.plex_recently_added.const import DOMAIN

from .conftest import BASE, CONFIG
from .test_integration import rows, setup


async def test_validation_does_not_enrich(hass, server):
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    server.failed.add("server")
    submission = {k: v for k, v in CONFIG.items() if k != "verify_ssl"}
    failed = await hass.config_entries.flow.async_configure(flow["flow_id"], submission)
    assert failed["errors"] == {"base": "failed_to_login"}
    assert server.count == {"plex": 1}
    server.failed.clear()
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], submission)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    # One failed login, two validation requests, one full refresh.
    assert server.count == {"plex": 12, "search": 8, "details": 8}
    assert len(rows(hass)) == 10
    assert await hass.config_entries.async_unload(result["result"].entry_id)


async def test_options_change_keeps_connection_and_ids(hass, entry, server):
    await setup(hass, entry)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM
    server.on_deck = True
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={
            "max": 2,
            "section_types": ["movie", "show"],
            "section_libraries": ["Library 0", "Library 5"],
            "on_deck": True,
            "exclude_keywords": ["unused keyword"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    for key in ("host", "api_key", "port", "ssl", "verify_ssl", "name"):
        assert entry.data[key] == CONFIG[key]
    assert entry.data["exclude_keywords"] == ["unused keyword"]
    assert entry.data["max"] == 2
    assert server.count["plex"] == 9 + 4
    assert len(rows(hass)) == 4
    assert hass.states.get(BASE + "_movie").state == "Online"
    assert hass.states.get(BASE + "_show").state == "Online"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_only_validates_and_reloads_once(hass, server, entry):
    await setup(hass, entry)
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    assert flow["type"] is FlowResultType.FORM
    submission = {k: v for k, v in CONFIG.items() if k != "verify_ssl"}
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {**submission, "max": 3}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert server.count["plex"] == 9 + 2 + 9
    assert len(rows(hass)) == 6
    assert entry.data["verify_ssl"] is False
    assert await hass.config_entries.async_unload(entry.entry_id)
