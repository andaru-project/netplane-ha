# Andaru Netplane

Andaru Netplane is part of the [Andaru Project](https://github.com/andaru-project).

An open, driver-based **network configuration, information, and diagnostics plane** designed to manage heterogeneous networks (OpenWrt/DSA switches and routers, pfSense and OPNsense gateways, UniFi gear, and SNMP v2c/v3 managed switches) from a single fast UI—standalone or directly inside Home Assistant via Ingress.

## Architecture

`netplane` follows the **Frigate / Zigbee2MQTT / Music Assistant** pattern:

1. **Standalone Core + Embedded Web UI**, built in Andaru (Go + React/TypeScript SPA, single static binary/container, embedded SQLite in WAL mode):
   - Capability-based canonical data model (devices, ports, media/SFP DOM, EEE/Flow Control, VLANs, FDB, ARP, LLDP, wireless radios/SSIDs, clients, gateways, DHCP leases).
   - Native API drivers (**OpenWrt**, **pfSense**, **OPNsense**, **UniFi**, **Andaru**, and switches running **RTLPlayground**) plus a standards-based **SNMP v2c/v3** driver.
   - Cross-vendor L2/L3 topology solver (LLDP + FDB + ARP + wireless associations) and diagnostics: a cross-vendor FDB/MAC/IP lookup (`fdb_lookup`), ping and traceroute run on OpenWrt devices (the account needs LuCI's `luci-mod-network-diagnostics` ACL grant) and on Andaru firewalls (a remote one needs a token with `configuration.write`), and ping run on pfSense (REST API v2.7.0 or later, with the `api-v2-diagnostics-ping-post` privilege) and on OPNsense (the `page-diagnostics-ping` privilege). UniFi, SNMP and RTLPlayground devices run no diagnostics themselves.
2. **Home Assistant Add-on with Ingress:**
   - Embeds the full UI directly into the Home Assistant sidebar and Android/iOS Companion Apps with SSO and zero extra exposed ports.
3. **Thin Home Assistant Integration (`ha-integration/`):**
   - Connects to `netplane` over HTTP and exposes only automation-worthy entities (device/WAN health, CPU and PoE draw, SFP optical alarms, `device_tracker` presence) without entity explosion or Recorder DB bloat.

The server, its drivers, its web UI and its container images are built in
[andaru-project/andaru](https://github.com/andaru-project/andaru) (`cmd/netplane`, `internal/netplane`,
`packaging/netplane`), which publishes `ghcr.io/andaru-project/netplane` (standalone) and
`ghcr.io/andaru-project/netplane-ha` (this add-on's) with each release. Running it standalone is described in
[packaging/netplane/README.md](https://github.com/andaru-project/andaru/blob/main/packaging/netplane/README.md) there.
This repository holds the Home Assistant add-on manifest and the Apache-2.0 clients.

## Drivers

Targets are configured in `/config/netplane.yaml`; secrets it references as `${NAME}` are set in the add-on's
`secrets` option. Each driver's setup (credentials, privileges, device limits) is described in Andaru's
[packaging/netplane/README.md](https://github.com/andaru-project/andaru/blob/main/packaging/netplane/README.md#drivers).

## Home Assistant Add-on

To install the add-on, add `https://github.com/andaru-project/netplane-ha` under Settings → Add-ons → Add-on store →
Repositories, then install Andaru Netplane. Its UI opens through Ingress. Without an `api_token`, the API answers only
Home Assistant's ingress proxy; the integration and any other client need one. `/api/v1/health` answers any client
that reaches the port, with liveness only.

Once you write `/config/netplane.yaml`, it decides instead:

- **Ingress:** set `server.trust_ingress_proxy: true`, as the example config does, or Ingress requests are refused.
- **Token:** the example's `server.api_token_secret: "${NETPLANE_API_TOKEN}"` reads the add-on's `api_token`. Keep it
  with a token set, and remove it without one, or the server refuses to start for a missing secret.

Releasing: Supervisor pulls `ghcr.io/andaru-project/netplane-ha`, which each Andaru release builds and signs, at the
`version` in [ha-addon/config.yaml](ha-addon/config.yaml), and offers whatever the default branch holds. Once an Andaru
release is out, open a pull request that sets `version` to it.

Releasing the Python client: PyPI never accepts a version twice, so only a commit on `main` is published, and the integration asks for a version only once it is on PyPI:

1. Open a pull request that sets `version` in `clients/python/pyproject.toml`, and merge it.
2. Push the tag `client-v<version>` on the merge commit. The [PyPI](.github/workflows/pypi.yml) workflow checks that the tag matches the file and is on `main`, builds and tests the wheel, and publishes it through PyPI trusted publishing. The trusted publisher (workflow `pypi.yml`, environment `pypi`) must be registered on PyPI first.
3. Once the version is on PyPI, open a pull request that sets the `netplane-client==<version>` requirement in `ha-integration/custom_components/netplane/manifest.json`.

## Home Assistant integration

The add-on gives you Netplane's UI in the sidebar. The integration adds your network's devices and their readings to
Home Assistant as entities, for dashboards and automations. It is installed separately, and works with the add-on,
with a standalone Netplane server, and with the Netplane built into an [Andaru](https://github.com/andaru-project/andaru)
appliance.

To install it:

1. Download this repository and copy the folder
   [ha-integration/custom_components/netplane](ha-integration/custom_components/netplane) into the `custom_components`
   folder of your Home Assistant configuration (next to `configuration.yaml`; create it if it is missing).
2. Restart Home Assistant.
3. If you use the add-on, set an `api_token` of your choice in its options and restart it.
4. Go to Settings → Devices & services → Add integration, choose Andaru Netplane, and enter:
   - **Server URL:** for the add-on, `http://<hostname>:8099`, with the hostname shown on the add-on's page. The
     address filled in by default reaches the add-on only if you opened port 8099 in its network settings. For a
     standalone server, use its own address. For an Andaru appliance, see [below](#andaru-appliance).
   - **API token:** the add-on's `api_token`, the standalone server's token, or one you create on the appliance.

It creates these entities:

- **For each device:** whether it is online, its CPU usage, and an alarm for SFP modules with optical readings out of
  range. Devices that report a PoE budget also get their PoE power draw.
- **For each gateway:** whether it is online, and its round-trip time when the device reports one.
- **For each client on the network:** a device tracker that shows whether it is connected. Home Assistant
  usually adds these disabled; enable the ones you want in the entity's settings.
- **For the whole network:** the number of active clients.

They update shortly after Netplane reads a device, at most every 10 seconds, and every 15 seconds in any case.

After Netplane restarts, it has to read your devices again. Until it has, device trackers keep their last state and the
number of active clients is unknown. This works only with a Netplane server that reports that it is still
reading them (`awaiting_first_read` in its answer); with any other server, clients can show as away during that time.

### Andaru appliance

Give Home Assistant an API token that can only read the status:

1. On the appliance, open System → Users and create a user of the kind Service account with the role Read-only.
2. Open System → Tokens, choose that user as the token owner, and create a token with only `status.read` in its scope.
   When it expires, Home Assistant asks you for a new one.
3. In the integration, enter that token, and as the server URL the address you open the appliance's web interface at,
   such as `https://192.168.1.1:8443`.

The integration only reads. To run a ping or a traceroute, use the appliance's own web interface.

If you add more than one appliance, use Home Assistant 2026.8 or later: earlier versions show them as one device.

#### If Home Assistant does not trust the certificate

An appliance makes its own certificate when it is installed, and Home Assistant refuses it until you do one of these:

- **Use a certificate from a public authority.** On the appliance, get one from Let's Encrypt under System →
  Certificates and choose it as the HTTPS certificate of the management settings under Network → Interfaces. Then
  enter the name it was issued for in the server URL. Home Assistant needs no change.
- **Home Assistant Container or Core:** save the appliance's certificate as a PEM file (your browser can export it),
  add it to a copy of the list of authorities Home Assistant uses, and name that copy in the environment variable
  `REQUESTS_CA_BUNDLE`. For a container named `homeassistant`:

  ```sh
  docker exec homeassistant sh -c 'cat "$(python3 -m certifi)" /config/appliance.pem > /config/ca-bundle.pem'
  ```

  Then create the container again with `-e REQUESTS_CA_BUNDLE=/config/ca-bundle.pem`. The copy does not follow later
  updates of the original list, so run the command again after you update Home Assistant.
- **Home Assistant OS** has no setting for this. The community integration
  [Additional CA](https://github.com/Athozs/hass-additional-ca), which is not ours, adds certificates to the ones Home
  Assistant trusts.

The integration has no option to skip the check: anyone between Home Assistant and the appliance could then read the
token.

## Licensing

- **HA Add-on manifest:** [GNU Affero General Public License v3.0 or later](LICENSE) (`AGPL-3.0-or-later`), as is the
  server it runs, in Andaru.
- **Wire schemas (`schema/`), Python API client (`clients/python/`), and Home Assistant integration (`ha-integration/`):** [Apache License 2.0](ha-integration/LICENSE) (`Apache-2.0`), keeping the Home Assistant integration cleanly upstreamable to Home Assistant Core.
