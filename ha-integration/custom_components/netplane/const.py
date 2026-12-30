# SPDX-License-Identifier: Apache-2.0
"""Constants for the netplane Home Assistant integration."""

DOMAIN = "netplane"
CONF_API_PREFIX = "api_prefix"
CONF_API_TOKEN = "api_token"
DEFAULT_SCAN_INTERVAL = 15
STREAM_RETRY_INTERVAL = 60  # seconds, after the server refused the event stream but not the state
