# SPDX-License-Identifier: Apache-2.0
"""The integration in a real Home Assistant core, against a mocked server: setup, and refreshes on events."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.netplane.const import DEFAULT_SCAN_INTERVAL, DOMAIN, STREAM_RETRY_INTERVAL
from netplane_client import NetplaneAuthError

URL = "http://netplane.test:8099"
STANDALONE = f"{URL}/api/v1"
APPLIANCE = f"{URL}/api/v1/fleet"
STATE = {"devices": [{"id": "andaru:local", "name": "fw", "online": True}], "clients": [], "gateways": [], "links": []}
UPDATED = {"type": "topology.updated"}
COOLDOWN = 10  # Home Assistant's, between two requested refreshes


@pytest.fixture(autouse=True)
def _custom_integration(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture(autouse=True)
def events():
    """What the server's event stream yields, in place of a connection; an exception put here ends the stream."""
    queue: asyncio.Queue[dict | Exception] = asyncio.Queue()

    async def _listen(_self: object) -> AsyncIterator[dict]:
        while True:
            event = await queue.get()
            if isinstance(event, Exception):
                raise event
            yield event

    with patch("netplane_client.NetplaneClient.listen", _listen):
        yield queue


def _reads(aioclient_mock: AiohttpClientMocker) -> int:
    return sum(call[1].path.endswith("/state") for call in aioclient_mock.mock_calls)


async def _pass(hass: HomeAssistant, freezer, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=False)


async def _settle(hass: HomeAssistant) -> None:
    """Let the background listener take what is in its queue."""
    for _ in range(5):
        await asyncio.sleep(0)
    await hass.async_block_till_done()


async def _set_up(hass: HomeAssistant, **data: str) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={"url": URL, "api_token": "t", **data}, unique_id=URL)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def _add(hass: HomeAssistant) -> dict:
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(flow["flow_id"], {"url": URL, "api_token": "t"})


@pytest.mark.parametrize(("api", "prefix"), [(STANDALONE, "/api/v1"), (APPLIANCE, "/api/v1/fleet")])
async def test_setup_finds_the_api(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, api: str, prefix: str
) -> None:
    aioclient_mock.get(f"{api}/devices", json={"items": []})
    aioclient_mock.get(f"{api}/state", json=STATE)
    aioclient_mock.get(f"{STANDALONE}/devices", status=404)  # matched only when not registered above
    result = await _add(hass)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"url": URL, "api_token": "t", "api_prefix": prefix}
    assert _reads(aioclient_mock) == 1


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ({"status": 401}, "invalid_auth"),
        ({"status": 403}, "invalid_auth"),
        ({"status": 404}, "cannot_connect"),
        ({"status": 503}, "cannot_connect"),
        ({"exc": aiohttp.ClientConnectorCertificateError(Mock(), Exception("self-signed"))}, "untrusted_certificate"),
        ({"exc": TimeoutError()}, "cannot_connect"),
    ],
)
async def test_setup_errors_on_an_appliance(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, answer: dict, error: str
) -> None:
    aioclient_mock.get(f"{STANDALONE}/devices", status=404)
    aioclient_mock.get(f"{APPLIANCE}/devices", **answer)
    result = await _add(hass)
    assert result["errors"] == {"base": error}


async def test_entry_without_a_prefix_keeps_working(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(f"{STANDALONE}/state", json=STATE)
    await _set_up(hass)
    assert hass.states.get("binary_sensor.fw_online").state == "on"


async def test_events_refresh_at_most_once_per_cooldown(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, events: asyncio.Queue, freezer
) -> None:
    aioclient_mock.get(f"{STANDALONE}/state", json=STATE)
    await _set_up(hass)
    assert _reads(aioclient_mock) == 1

    events.put_nowait({"type": "client.joined"})
    await _settle(hass)
    assert _reads(aioclient_mock) == 1  # the topology.updated that follows it brings the news

    for _ in range(20):
        events.put_nowait(UPDATED)
    await _settle(hass)
    assert _reads(aioclient_mock) == 2  # at once
    await _pass(hass, freezer, COOLDOWN + 1)
    assert _reads(aioclient_mock) == 3  # the other 19, together


async def test_refresh_that_causes_an_event_does_not_run_away(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, events: asyncio.Queue, freezer
) -> None:
    """The worst server: it reads its devices, and says so, each time it is read."""

    async def _state(method, url, _data) -> AiohttpClientMockResponse:
        events.put_nowait(UPDATED)
        return AiohttpClientMockResponse(method, url, json=STATE)

    aioclient_mock.get(f"{STANDALONE}/state", side_effect=_state)
    await _set_up(hass)
    await _settle(hass)
    before = _reads(aioclient_mock)
    for _ in range(60):  # a minute
        await _pass(hass, freezer, 1)
        await _settle(hass)
    assert _reads(aioclient_mock) - before <= 60 / COOLDOWN


async def test_timer_goes_on_without_the_stream(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, events: asyncio.Queue, freezer
) -> None:
    aioclient_mock.get(f"{STANDALONE}/state", json=STATE)
    entry = await _set_up(hass)
    events.put_nowait(NetplaneAuthError("refused"))  # the one error that ends listen()
    await _settle(hass)
    assert _reads(aioclient_mock) == 2  # at once, to learn whether the state is refused too
    reads = _reads(aioclient_mock)
    for n in range(1, 4):
        await _pass(hass, freezer, DEFAULT_SCAN_INTERVAL + 1)
        assert _reads(aioclient_mock) == reads + n
    assert not hass.config_entries.flow.async_progress()  # the state was not refused: nothing to ask for
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("state", [{"json": STATE}, {"status": 503}])
async def test_stream_refused_alone_is_tried_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, events: asyncio.Queue, state: dict
) -> None:
    aioclient_mock.get(f"{STANDALONE}/state", json=STATE)
    await _set_up(hass)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{STANDALONE}/state", **state)
    waited, retry = [], asyncio.Event()

    async def _sleep(seconds: float) -> None:
        waited.append(seconds)
        await retry.wait()

    with patch("custom_components.netplane.coordinator.asyncio", Mock(sleep=_sleep)):
        events.put_nowait(NetplaneAuthError("refused"))
        events.put_nowait(UPDATED)
        await _settle(hass)
        assert waited == [STREAM_RETRY_INTERVAL]
        assert events.qsize() == 1  # not listening yet
        retry.set()
        await _settle(hass)
    assert events.empty()
    assert not hass.config_entries.flow.async_progress()


async def test_refused_stream_asks_for_a_new_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, events: asyncio.Queue
) -> None:
    aioclient_mock.get(f"{APPLIANCE}/state", json=STATE)
    entry = await _set_up(hass, api_prefix="/api/v1/fleet")
    events.put_nowait(UPDATED)
    await _settle(hass)  # the cooldown has begun: it must not delay the read that finds the refusal
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{APPLIANCE}/state", status=401)
    with patch("custom_components.netplane.coordinator.asyncio", Mock(sleep=AsyncMock())) as patched:
        events.put_nowait(NetplaneAuthError("refused"))
        await _settle(hass)
    patched.sleep.assert_not_called()  # the listener ended
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{STANDALONE}/devices", status=404)
    aioclient_mock.get(f"{APPLIANCE}/devices", json={"items": []})
    aioclient_mock.get(f"{APPLIANCE}/state", json=STATE)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"api_token": "new"})
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data == {"url": URL, "api_token": "new", "api_prefix": "/api/v1/fleet"}
    events.put_nowait(UPDATED)
    await _settle(hass)
    assert events.empty()  # the reloaded entry listens


async def test_unload_ends_the_listener(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, events: asyncio.Queue
) -> None:
    aioclient_mock.get(f"{STANDALONE}/state", json=STATE)
    entry = await _set_up(hass)
    await hass.config_entries.async_unload(entry.entry_id)
    events.put_nowait(UPDATED)
    await _settle(hass)
    assert _reads(aioclient_mock) == 1
    assert events.qsize() == 1  # nobody takes it


def _client(n: int, online: bool = True) -> dict:
    return {"mac": f"aa:00:00:00:00:0{n}", "hostname": f"host{n}", "ips": [f"192.0.2.{n}"], "online": online}


@pytest.fixture
def trackers():
    """Enable the trackers, which Home Assistant adds disabled."""
    with patch(
        "custom_components.netplane.device_tracker.NetplaneClientTracker.entity_registry_enabled_default", True
    ):
        yield


async def _answer(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer, **state) -> list[str | None]:
    """Let the next read answer with state; return the clients' trackers and count, None when there is no entity."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{STANDALONE}/state", json={"devices": [], "clients": [], "gateways": [], "links": [], **state})
    await _pass(hass, freezer, DEFAULT_SCAN_INTERVAL + 1)
    return _shown(hass)


def _shown(hass: HomeAssistant) -> list[str | None]:
    ids = [f"device_tracker.host{n}" for n in (1, 2, 3)] + ["sensor.netplane_active_clients"]
    return [state.state if (state := hass.states.get(i)) else None for i in ids]


async def test_server_restart_moves_nobody(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer, trackers: None
) -> None:
    """A restarted server knows nothing, then one device after the other."""
    everyone = [_client(1), _client(2), _client(3, online=False)]
    aioclient_mock.get(f"{STANDALONE}/state", json={**STATE, "clients": everyone})
    entry = await _set_up(hass)
    assert _shown(hass) == ["home", "home", "not_home", "2"]

    # Nothing was read yet.
    assert await _answer(hass, aioclient_mock, freezer, awaiting_first_read=True) == [
        "home", "home", "not_home", "unknown",
    ]
    assert hass.states.get("device_tracker.host1").attributes["ip"] == "192.0.2.1"
    # The firewall was: it knows host2 from a lease, but not that the access point has it. host3 has come home.
    partly = [_client(2, online=False), _client(3)]
    assert await _answer(hass, aioclient_mock, freezer, clients=partly, awaiting_first_read=True) == [
        "home", "home", "home", "unknown",
    ]
    assert len(hass.data[DOMAIN][entry.entry_id].data["clients"]) == 3  # each once, however often it is read
    # All were: host1 really left.
    done = [_client(2), _client(3)]
    assert await _answer(hass, aioclient_mock, freezer, clients=done, awaiting_first_read=False) == [
        "not_home", "home", "home", "2",
    ]
    # A server from before the field says nothing of it.
    assert await _answer(hass, aioclient_mock, freezer, clients=[_client(3)]) == ["not_home", "not_home", "home", "1"]


async def test_setup_while_the_server_starts(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer, trackers: None
) -> None:
    """Both started together, such as after a power cut: nothing is known of a client that is not online yet."""
    aioclient_mock.get(
        f"{STANDALONE}/state", json={**STATE, "clients": [_client(1), _client(2, False)], "awaiting_first_read": True}
    )
    await _set_up(hass)
    assert _shown(hass) == ["home", None, None, "unknown"]
    done = [_client(1), _client(2), _client(3, online=False)]
    assert await _answer(hass, aioclient_mock, freezer, clients=done, awaiting_first_read=False) == [
        "home", "home", "not_home", "2",
    ]
