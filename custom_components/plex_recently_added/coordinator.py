# Modified for the tjuuljensen fork of Plex Recently Added, version 0.6.3.
"""Restore a private entry snapshot and refresh it outside HA startup."""

import hashlib
import json
import logging
from datetime import timedelta
from time import perf_counter

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN, POLL_INTERVAL_MINUTES
from .plex_api import FailedToLogin, PlexApi

_LOGGER = logging.getLogger(__name__)


def cache_store(hass, entry):
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True, atomic_writes=True)


class PlexDataCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass, entry, client: PlexApi):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=POLL_INTERVAL_MINUTES),
        )
        self._client = client
        self._store = cache_store(hass, entry)
        # Invalidate on server, credential, filter or presentation changes.
        # The stored fingerprint never contains the actual configuration.
        config = json.dumps(dict(entry.data), sort_keys=True, default=sorted)
        self._fingerprint = hashlib.sha256(config.encode()).hexdigest()
        self._initial = True
        self._dirty = False

    async def restore(self):
        started = perf_counter()
        client = self._client
        try:
            cached = await self._store.async_load()
            if cached and cached.get("fingerprint") == self._fingerprint:
                client.snapshot = cached["snapshot"]
                client.tmdb.restore(cached["metadata"])
                if not isinstance(client.snapshot.get("libraries"), list):
                    raise ValueError("Invalid Plex library cache")
            self.data = client.render()
        except (
            HomeAssistantError,
            OSError,
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            OverflowError,
        ):
            _LOGGER.warning("Plex cache unavailable, starting without saved results")
            client.snapshot = {}
            client.tmdb.cache = {}
            self.data = client.render()
        _LOGGER.debug(
            "Cache restore %.3f s, snapshot=%s metadata=%d",
            perf_counter() - started,
            bool(client.snapshot),
            len(client.tmdb.cache),
        )

    async def _async_update_data(self):
        started = perf_counter()
        label = "Initial" if self._initial else "Scheduled or requested"
        self._initial = False
        client = self._client
        previous = client.snapshot, client.tmdb.cache
        try:
            result = await client.update()
        except (FailedToLogin, ValueError, KeyError, TypeError, OverflowError, OSError):
            client.snapshot, client.tmdb.cache = previous
            _LOGGER.debug(
                "%s refresh offline after %.3f s, retaining previous results",
                label,
                perf_counter() - started,
            )
            return client.render()

        if self._dirty or previous != (client.snapshot, client.tmdb.cache):
            try:
                await self._store.async_save(
                    {
                        "fingerprint": self._fingerprint,
                        "snapshot": client.snapshot,
                        "metadata": client.tmdb.cache,
                    }
                )
                self._dirty = False
            except (HomeAssistantError, OSError):
                self._dirty = True
                _LOGGER.warning("Could not save Plex cache, will retry after refresh")
        _LOGGER.debug("%s refresh completed in %.3f s", label, perf_counter() - started)
        return result
