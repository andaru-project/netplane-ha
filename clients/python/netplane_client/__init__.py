# SPDX-License-Identifier: Apache-2.0
"""Async Python client for the netplane HTTP/SSE API."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
import json
import logging
from typing import Any
from urllib.parse import quote

import aiohttp

_LOGGER = logging.getLogger(__name__)

# Where a standalone Netplane server or the Home Assistant add-on serves the API.
API_PREFIX = "/api/v1"
# Where the Netplane built into an Andaru appliance serves it.
APPLIANCE_API_PREFIX = "/api/v1/fleet"

# The server writes to an idle stream every 25 seconds, so one silent for this long is dead.
_STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=60)
_RECONNECT_MIN = 1.0
_RECONNECT_MAX = 60.0


class NetplaneError(Exception):
    """Base error raised by NetplaneClient."""


class NetplaneAuthError(NetplaneError):
    """Raised when the netplane server rejects authentication (HTTP 401/403)."""


class NetplaneNotFoundError(NetplaneError):
    """Raised when the server has nothing at the requested path (HTTP 404)."""


class NetplaneClient:
    """Thin async client talking strictly to netplane's documented HTTP API."""

    def __init__(
        self,
        base_url: str,
        session: aiohttp.ClientSession,
        api_token: str | None = None,
        api_prefix: str = API_PREFIX,
    ) -> None:
        self._api_url = base_url.rstrip("/") + api_prefix
        self._session = session
        self._api_token = api_token

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_token:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    async def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self._api_url}{path}"
        async with self._session.request(method, url, headers=self._headers(), json=payload) as resp:
            self._check(resp, method, path)
            return await resp.json()

    @staticmethod
    def _check(resp: aiohttp.ClientResponse, method: str, path: str) -> None:
        if resp.status in (401, 403):
            raise NetplaneAuthError(f"Authentication failed (HTTP {resp.status})")
        if resp.status >= 400:
            error = NetplaneNotFoundError if resp.status == 404 else NetplaneError
            raise error(f"{method} {path} failed with HTTP {resp.status}")

    async def get_health(self) -> dict[str, Any]:
        """Return the server's health. An Andaru appliance has no such path."""
        return await self._request("GET", "/health")

    async def get_state(self) -> dict[str, Any]:
        return await self._request("GET", "/state")

    async def list_devices(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/devices")
        return list(data.get("items", []))

    async def get_device(self, device_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/devices/{quote(device_id, safe='')}")

    async def get_topology(self) -> dict[str, Any]:
        return await self._request("GET", "/topology")

    async def list_clients(self, online_only: bool = False) -> list[dict[str, Any]]:
        qs = "?online=true" if online_only else ""
        data = await self._request("GET", f"/clients{qs}")
        return list(data.get("items", []))

    async def run_diagnostic(
        self,
        kind: str,
        target: str,
        device_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a diagnostic. An Andaru appliance accepts it only from a token with configuration.write."""
        payload: dict[str, Any] = {"kind": kind, "target": target}
        if device_id:
            payload["device_id"] = device_id
        return await self._request("POST", "/diagnostics", payload)

    async def _stream_events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield the server's events from one connection, until it ends."""
        path = "/events/stream"
        headers = {**self._headers(), "Accept": "text/event-stream"}
        async with self._session.get(f"{self._api_url}{path}", headers=headers, timeout=_STREAM_TIMEOUT) as resp:
            self._check(resp, "GET", path)
            data: list[str] = []
            async for raw in resp.content:
                line = raw.decode().rstrip("\r\n")
                if line.startswith("data:"):
                    data.append(line[5:])
                elif not line and data:  # a blank line ends an event, whose type is in its data too
                    yield json.loads("\n".join(data))
                    data = []

    async def listen(self) -> AsyncIterator[dict[str, Any]]:
        """Yield the server's events, reconnecting whenever the stream ends or fails.

        Events sent while disconnected are lost. Raises NetplaneAuthError when the server refuses the token.
        """
        delay = _RECONNECT_MIN
        while True:
            try:
                async with aclosing(self._stream_events()) as events:
                    async for event in events:
                        delay = _RECONNECT_MIN
                        yield event
            except NetplaneAuthError:
                raise
            except (NetplaneError, aiohttp.ClientError, TimeoutError, ValueError) as err:
                _LOGGER.debug("Event stream failed: %s", err)
            await asyncio.sleep(delay)
            delay = min(delay * 2, _RECONNECT_MAX)
