# SPDX-License-Identifier: Apache-2.0
"""DataUpdateCoordinator for netplane."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from netplane_client import NetplaneAuthError, NetplaneClient, NetplaneError

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, STREAM_RETRY_INTERVAL

_LOGGER = logging.getLogger(__name__)


class NetplaneCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches the state from a netplane server, periodically and when the server says it changed."""

    def __init__(self, hass: HomeAssistant, client: NetplaneClient, entry_id: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.client = client
        # Prefix for entity unique IDs, so two netplane servers never collide.
        self.entry_id = entry_id

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            state = await self.client.get_state()
        except NetplaneAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except NetplaneError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        if state.get("awaiting_first_read"):
            # The server started a moment ago and has not read every device yet, so a client that is missing or
            # offline may be connected to one of the others: keep what was known of it, if anything.
            online = [c for c in state["clients"] if c.get("online")]
            macs = {c.get("mac") for c in online}
            before = (self.data or {}).get("clients", [])
            state["clients"] = online + [c for c in before if c.get("mac") not in macs]
        return state

    async def async_listen(self) -> None:
        """Refresh each time the server has read a device; the periodic refresh goes on regardless.

        async_request_refresh limits these refreshes to one every 10 seconds, however many events come.
        """
        while True:
            try:
                async for event in self.client.listen():
                    if event.get("type") == "topology.updated":
                        await self.async_request_refresh()
            except NetplaneAuthError as err:
                _LOGGER.debug("Event stream refused: %s", err)
            await self.async_refresh()  # asks the user for a new token if the state is refused too
            if isinstance(self.last_exception, ConfigEntryAuthFailed) and not self.last_update_success:
                return  # the new token reloads the entry, which listens again
            await asyncio.sleep(STREAM_RETRY_INTERVAL)


@callback
def async_add_discovered(
    entry: ConfigEntry,
    coordinator: NetplaneCoordinator,
    async_add_entities: AddEntitiesCallback,
    build: Callable[[dict[str, Any]], Iterable[Entity]],
) -> None:
    """Add the entities build() derives from coordinator data, now and after every update.

    Entities whose unique ID was already added are skipped, so devices, clients and
    optional readings that first appear after setup still get entities.
    """
    known: set[str | None] = set()

    @callback
    def _discover() -> None:
        new = [e for e in build(coordinator.data or {}) if e.unique_id not in known]
        known.update(e.unique_id for e in new)
        if new:
            async_add_entities(new)

    _discover()
    entry.async_on_unload(coordinator.async_add_listener(_discover))
