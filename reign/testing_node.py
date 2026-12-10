"""Connectivity-only agent for the isolated Render Testing Node 1.

It validates the Tailscale peer path and reports the existing node-registry
heartbeat. It does not accept jobs, run models, or execute remote commands.
"""
from __future__ import annotations

import json
import os
import re
import signal
import ssl
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


TAILSCALE = "/usr/local/bin/tailscale"
ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
TOKEN_PATTERN = re.compile(r"^[a-f0-9]{64}$")
APP_INVENTORY = [{
    "app_id": "tailscale-connectivity",
    "name": "Testing Node 1 connectivity probe",
    "version": "1.0.0",
    "model": "none",
    "runtime": "tailscale",
}]
STOP = False


class ConfigurationError(ValueError):
    pass


def config_from_env(environ=None):
    env = os.environ if environ is None else environ
    node_id = env.get("REIGN_NODE_ID", "")
    token = env.get("REIGN_NODE_TOKEN", "")
    manager_url = env.get("REIGN_NODE_MANAGER_URL", "")
    peer = env.get("REIGN_NODE_PEER", "render-reign-core")
    socket = env.get("REIGN_TAILSCALE_SOCKET", "")
    interval = env.get("REIGN_NODE_HEARTBEAT_SECONDS", "30")

    if not ID_PATTERN.fullmatch(node_id):
        raise ConfigurationError("Invalid node configuration")
    if not TOKEN_PATTERN.fullmatch(token):
        raise ConfigurationError("Invalid node configuration")
    parsed = urlsplit(manager_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise ConfigurationError("Invalid node configuration")
    if not peer or len(peer) > 253 or not re.fullmatch(r"[A-Za-z0-9.-]+", peer):
        raise ConfigurationError("Invalid node configuration")
    if not socket.startswith("/") or "\x00" in socket:
        raise ConfigurationError("Invalid node configuration")
    try:
        seconds = int(interval)
    except (TypeError, ValueError):
        raise ConfigurationError("Invalid node configuration") from None
    if not 15 <= seconds <= 90:
        raise ConfigurationError("Invalid node configuration")
    return {
        "node_id": node_id,
        "token": token,
        "manager_url": manager_url.rstrip("/"),
        "peer": peer,
        "socket": socket,
        "heartbeat_seconds": seconds,
    }


def heartbeat_url(config):
    return (config["manager_url"] + "/api/nodes/" +
            config["node_id"] + "/heartbeat")


def ping_peer(config, *, runner=subprocess.run):
    result = runner(
        [TAILSCALE, "--socket=" + config["socket"], "ping",
         "--c=1", "--timeout=5s", config["peer"]],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=8,
        check=False,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"},
    )
    return result.returncode == 0


def heartbeat(config, *, opener=urlopen):
    body = json.dumps({"apps": APP_INVENTORY}, separators=(",", ":")).encode("utf-8")
    request = Request(
        heartbeat_url(config), data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Node-Token": config["token"]},
    )
    try:
        with opener(request, timeout=8, context=ssl.create_default_context()) as response:
            if response.status != 200:
                return False
            payload = json.loads(response.read(4097))
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return False
    return (isinstance(payload, dict) and payload.get("accepted") is True
            and payload.get("node_id") == config["node_id"]
            and payload.get("dispatch_enabled") is False)


def tick(config, *, runner=subprocess.run, opener=urlopen):
    peer_ok = ping_peer(config, runner=runner)
    heartbeat_ok = heartbeat(config, opener=opener)
    print(json.dumps({
        "node_id": config["node_id"],
        "tailnet_peer": "ok" if peer_ok else "unreachable",
        "heartbeat": "ok" if heartbeat_ok else "unavailable",
        "dispatch_enabled": False,
    }, separators=(",", ":")), flush=True)
    return peer_ok and heartbeat_ok


def _stop(_signum, _frame):
    global STOP
    STOP = True


def self_test():
    sample = {
        "REIGN_NODE_ID": "testing-node-1",
        "REIGN_NODE_TOKEN": "a" * 64,
        "REIGN_NODE_MANAGER_URL": "https://manager.example.test",
        "REIGN_NODE_PEER": "render-reign-core",
        "REIGN_TAILSCALE_SOCKET": "/tmp/tailscale.sock",
        "REIGN_NODE_HEARTBEAT_SECONDS": "30",
    }
    config = config_from_env(sample)
    assert heartbeat_url(config).endswith("/api/nodes/testing-node-1/heartbeat")
    assert APP_INVENTORY[0]["app_id"] == "tailscale-connectivity"
    assert APP_INVENTORY[0]["model"] == "none"
    print('{"self_test":"passed","dispatch_enabled":false}')


def main():
    if sys.argv[1:] == ["--self-test"]:
        self_test()
        return 0
    try:
        config = config_from_env()
    except ConfigurationError:
        print('{"error":"invalid node configuration"}', file=sys.stderr, flush=True)
        return 2

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    while not STOP:
        tick(config)
        deadline = time.monotonic() + config["heartbeat_seconds"]
        while not STOP and time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
