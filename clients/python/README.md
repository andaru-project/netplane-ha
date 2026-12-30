<!-- SPDX-License-Identifier: Apache-2.0 -->
# netplane-client

Async Python client for the [Andaru Netplane](https://github.com/andaru-project/netplane-ha) HTTP API, used by its Home Assistant integration.

```python
import aiohttp
from netplane_client import NetplaneClient

async with aiohttp.ClientSession() as session:
    client = NetplaneClient("http://netplane.local:8099", session, api_token="...")
    devices = await client.list_devices()
```

It raises `NetplaneAuthError` when the server rejects the token, `NetplaneNotFoundError` when the server has nothing at the requested path, and `NetplaneError` for any other failed request.

## Andaru appliances

An Andaru appliance has Netplane built in, under another path. Give the client that path and an API token of the appliance with the `status.read` permission:

```python
from netplane_client import APPLIANCE_API_PREFIX

client = NetplaneClient("https://192.168.1.1:8443", session, api_token="...", api_prefix=APPLIANCE_API_PREFIX)
```

An appliance does not answer `get_health`, and `run_diagnostic` needs a token with `configuration.write` there.

## Events

`listen()` yields what the server reports as it happens, such as `device.offline`, or `topology.updated` each time it has read a device. It reconnects by itself when the connection drops:

```python
async for event in client.listen():
    if event["type"] == "topology.updated":
        state = await client.get_state()
```

Events sent while it is disconnected are lost, so also call `get_state()` from time to time. `listen()` raises `NetplaneAuthError` when the server rejects the token.

Licensed under Apache-2.0.
