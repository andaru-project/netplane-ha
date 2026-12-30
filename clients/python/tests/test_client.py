# SPDX-License-Identifier: Apache-2.0
"""Unit tests for netplane_client using a local stdlib HTTP mock server."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from unittest import mock

import aiohttp
from aiohttp import web

import netplane_client
from netplane_client import (
    APPLIANCE_API_PREFIX,
    NetplaneAuthError,
    NetplaneClient,
    NetplaneError,
    NetplaneNotFoundError,
)


class _MockHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _check_auth(self) -> bool:
        if self.path == "/api/v1/health":
            return True
        if self.headers.get("Authorization") != "Bearer test-token":
            self.send_response(401)
            self.end_headers()
            return False
        return True

    def _send_json(self, obj: object) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if not self._check_auth():
            return
        if self.path == "/api/v1/health":
            self._send_json({"status": "ok"})
        elif self.path == "/api/v1/devices":
            self._send_json({"items": [{"id": "sw1", "name": "LG510S", "online": True}]})
        elif self.path == "/api/v1/fleet/devices":  # an appliance's; literal, so that a wrong constant fails
            self._send_json({"items": [{"id": "andaru:local"}]})
        elif self.path == "/api/v1/state":
            self._send_json({"devices": [{"id": "sw1"}], "clients": []})
        elif self.path.startswith("/api/v1/clients"):
            self._send_json({"items": [{"mac": "de:ad:be:ef:00:01", "online": True}]})
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        self._send_json({"id": "diag-1", "kind": body["kind"], "target": body["target"], "ok": True})


class TestNetplaneClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_client_endpoints_and_auth(self) -> None:
        async def _run() -> None:
            url = f"http://127.0.0.1:{self.port}"
            async with aiohttp.ClientSession() as session:
                bad = NetplaneClient(url, session, api_token="wrong")
                health = await bad.get_health()
                self.assertEqual(health["status"], "ok")
                with self.assertRaises(NetplaneAuthError):
                    await bad.list_devices()

                ok = NetplaneClient(url, session, api_token="test-token")
                devs = await ok.list_devices()
                self.assertEqual(len(devs), 1)
                self.assertEqual(devs[0]["name"], "LG510S")
                clients = await ok.list_clients(online_only=True)
                self.assertEqual(clients[0]["mac"], "de:ad:be:ef:00:01")
                diag = await ok.run_diagnostic("fdb_lookup", "de:ad:be:ef:00:01")
                self.assertTrue(diag["ok"])

        asyncio.run(_run())

    def test_appliance_prefix(self) -> None:
        async def _run() -> None:
            async with aiohttp.ClientSession() as session:
                appliance = NetplaneClient(
                    f"http://127.0.0.1:{self.port}/", session, api_token="test-token", api_prefix=APPLIANCE_API_PREFIX
                )
                self.assertEqual(await appliance.list_devices(), [{"id": "andaru:local"}])

        asyncio.run(_run())

    def test_not_found(self) -> None:
        async def _run() -> None:
            async with aiohttp.ClientSession() as session:
                client = NetplaneClient(f"http://127.0.0.1:{self.port}", session, api_token="test-token")
                with self.assertRaisesRegex(NetplaneNotFoundError, "/devices/none"):
                    await client.get_device("none")

        asyncio.run(_run())


def _event(n: int) -> bytes:
    """An event as the server frames it."""
    data = json.dumps({"id": f"evt-{n}", "type": "topology.updated", "severity": "info"})
    return f"id: evt-{n}\nevent: topology.updated\ndata: {data}\n\n".encode()


class TestEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # What each connection gets, in turn: a status that refuses it, or the chunks it is sent before it ends.
        self.connections: list[int | list[bytes]] = []
        self.requests: list[web.Request] = []
        self.hang = False  # leave each connection open and silent instead of ending it
        app = web.Application()
        app.router.add_get("/api/v1/fleet/events/stream", self._stream)
        runner = web.AppRunner(app, handler_cancellation=True)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        session = aiohttp.ClientSession()
        self.addAsyncCleanup(session.close)
        self.client = NetplaneClient(
            f"http://127.0.0.1:{runner.addresses[0][1]}",
            session,
            api_token="test-token",
            api_prefix=APPLIANCE_API_PREFIX,
        )

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        self.requests.append(request)
        script = self.connections.pop(0)
        if isinstance(script, int):
            return web.Response(status=script)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for chunk in script:
            await resp.write(chunk)
            await asyncio.sleep(0.01)  # so that the chunks arrive apart
        if self.hang:
            await asyncio.sleep(30)
        return resp

    async def test_parses_frames(self) -> None:
        split = _event(2)
        self.connections = [
            [
                b": connected\n\n",
                _event(1),
                b": keepalive\n\n",
                split[:20],
                split[20:],
                b'event: x\r\ndata: {"id":\r\ndata: "evt-3"}\r\n\r\n',
                b'data:{"id": "evt-4"}\n\n',
                _event(5)[:-1],  # cut off before its blank line: not an event
            ]
        ]
        got = [event["id"] async for event in self.client._stream_events()]
        self.assertEqual(got, ["evt-1", "evt-2", "evt-3", "evt-4"])
        self.assertEqual(self.requests[0].headers["Authorization"], "Bearer test-token")

    async def _listen(self, count: int) -> tuple[list[str], list[float]]:
        """Return the first count events of listen(), and how long it waited before each new connection."""
        waits: list[float] = []
        got: list[str] = []

        async def _sleep(delay: float) -> None:
            waits.append(delay)

        # Replaces only the client's asyncio.sleep: the server here sleeps too.
        with mock.patch.object(netplane_client, "asyncio", mock.Mock(sleep=_sleep)):
            async with asyncio.timeout(10):
                async for event in self.client.listen():
                    got.append(event["id"])
                    if len(got) == count:
                        break
        return got, waits

    async def test_listen_reconnects_with_backoff(self) -> None:
        self.connections = [
            [_event(1)], 503, [b": connected\n\n"], [b"data: not JSON\n\n"], [_event(2)], [_event(3)]
        ]
        got, waits = await self._listen(3)
        self.assertEqual(got, ["evt-1", "evt-2", "evt-3"])
        # Longer after each connection that brought no event, and short again after one that did.
        self.assertEqual(waits, [1, 2, 4, 8, 1])

    async def test_listen_wait_is_capped(self) -> None:
        self.connections = [*[502] * 8, [_event(1)]]
        _, waits = await self._listen(1)
        self.assertEqual(waits[-3:], [32, 60, 60])

    async def test_listen_leaves_a_silent_connection(self) -> None:
        self.hang = True
        self.connections = [[_event(1)], [_event(2)]]
        timeout = aiohttp.ClientTimeout(total=None, sock_read=0.1)
        with mock.patch.object(netplane_client, "_STREAM_TIMEOUT", timeout):
            self.assertEqual(await self._listen(2), (["evt-1", "evt-2"], [1]))

    async def test_listen_stops_when_the_token_is_refused(self) -> None:
        self.connections = [[_event(1)], 401]
        with self.assertRaises(NetplaneAuthError):
            await self._listen(2)

    async def test_stream_errors(self) -> None:
        for status, error in ((403, NetplaneAuthError), (404, NetplaneNotFoundError), (503, NetplaneError)):
            self.connections = [status]
            with self.assertRaises(error):
                async for _ in self.client._stream_events():
                    pass


if __name__ == "__main__":
    unittest.main()
