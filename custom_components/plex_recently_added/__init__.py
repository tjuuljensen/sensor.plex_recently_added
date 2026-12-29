# Modified for the tjuuljensen fork of Plex Recently Added, version 0.6.3.
"""Plex Recently Added."""

import logging
from time import perf_counter

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    CONF_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant

from .const import (
    CONF_EXCLUDE_KEYWORDS,
    CONF_MAX,
    CONF_ON_DECK,
    CONF_SECTION_LIBRARIES,
    CONF_SECTION_TYPES,
    DOMAIN,
)
from .coordinator import PlexDataCoordinator, cache_store
from .plex_api import PlexApi
from .redirect import ImagesRedirect

PLATFORMS = [Platform.SENSOR]
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Load cached sensors before connecting to Plex or TMDB."""
    started = perf_counter()
    data = config_entry.data
    client = PlexApi(
        hass,
        data[CONF_NAME],
        data[CONF_SSL],
        data[CONF_API_KEY],
        data[CONF_MAX],
        data[CONF_ON_DECK],
        data[CONF_HOST],
        data[CONF_PORT],
        data.get(CONF_SECTION_TYPES, []),
        data.get(CONF_SECTION_LIBRARIES, []),
        data.get(CONF_EXCLUDE_KEYWORDS, []),
    )
    coordinator = PlexDataCoordinator(hass, config_entry, client)
    await coordinator.restore()
    entries = hass.data.setdefault(DOMAIN, {})
    entries[config_entry.entry_id] = coordinator

    def cleanup():
        entries.pop(config_entry.entry_id, None)

    config_entry.async_on_unload(cleanup)
    hass.http.register_view(ImagesRedirect(hass, config_entry))
    platform_start = perf_counter()
    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    ready = perf_counter()
    _LOGGER.debug(
        "Setup complete in %.3f s (platforms %.3f s), scheduling initial refresh",
        ready - started,
        ready - platform_start,
    )
    # A debounced request can schedule an additional foreground task.
    config_entry.async_create_background_task(
        hass, coordinator.async_refresh(), "Plex Recently Added initial refresh"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """The config entry owns the coordinator and the initial task."""
    return await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove private cached media only when the entry is deleted."""
    await cache_store(hass, entry).async_remove()
