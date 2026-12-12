"""Restricted worker for the isolated Render Testing Node 1.

It reports heartbeats and accepts one fixed connectivity-smoke job. It never
runs shell text, arbitrary code, inference or training payloads.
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
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener


TAILSCALE = "/usr/local/bin/tailscale"
ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
TOKEN_PATTERN = re.compile(r"^[a-f0-9]{64}$")
JOB_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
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


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


_HTTPS = build_opener(_NoRedirect, HTTPSHandler(context=ssl.create_default_context()))


def open_https(request, *, timeout):
    return _HTTPS.open(request, timeout=timeout)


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
    return config["manager_url"] + "/api/nodes/" + config["node_id"] + "/heartbeat"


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


def request_json(url, config, *, method="GET", payload=None, opener=open_https):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else None
    request = Request(url, data=body, method=method,
                      headers={"Content-Type": "application/json",
                               "X-Node-Token": config["token"]})
    try:
        with opener(request, timeout=8) as response:
            if response.status != 200:
                return None
            raw = response.read(8193)
            if len(raw) > 8192:
                return None
            value = json.loads(raw)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def heartbeat(config, *, opener=open_https):
    payload = request_json(heartbeat_url(config), config, method="POST",
                           payload={"apps": APP_INVENTORY}, opener=opener)
    return (payload is not None and payload.get("accepted") is True
            and payload.get("node_id") == config["node_id"]
            and payload.get("dispatch_enabled") is False)


def execute_test_job(job, *, peer_ok, heartbeat_ok):
    """Report live peer and authenticated HTTPS checks for the fixed job."""
    if (not isinstance(job, dict) or set(job) != {"job_id", "job_type", "challenge"}
            or not isinstance(job["job_id"], str) or not JOB_ID_PATTERN.fullmatch(job["job_id"])
            or job["job_type"] != "connectivity-smoke"
            or not isinstance(job["challenge"], str)
            or not JOB_ID_PATTERN.fullmatch(job["challenge"])):
        return None
    return {"challenge": job["challenge"],
            "passed": bool(peer_ok and heartbeat_ok)}


def process_next_test_job(config, *, peer_ok, heartbeat_ok, opener=open_https):
    base = config["manager_url"] + "/api/nodes/" + config["node_id"] + "/jobs"
    envelope = request_json(base + "/next", config, opener=opener)
    if envelope is None or envelope.get("test_job_dispatch_enabled") is not True:
        return "unavailable"
    job = envelope.get("job")
    if job is None:
        return "idle"
    result = execute_test_job(job, peer_ok=peer_ok, heartbeat_ok=heartbeat_ok)
    if result is None:
        return "rejected"
    receipt = request_json(base + "/" + job["job_id"] + "/result", config,
                           method="POST", payload=result, opener=opener)
    if (receipt is None or receipt.get("job_id") != job["job_id"]
            or receipt.get("status") not in {"succeeded", "failed"}):
        return "unavailable"
    return receipt["status"]


def tick(config, *, runner=subprocess.run, opener=open_https):
    peer_ok = ping_peer(config, runner=runner)
    heartbeat_ok = heartbeat(config, opener=opener)
    job_status = process_next_test_job(config, peer_ok=peer_ok,
                                       heartbeat_ok=heartbeat_ok,
                                       opener=opener) if heartbeat_ok else "blocked"
    print(json.dumps({
        "node_id": config["node_id"],
        "tailnet_peer": "ok" if peer_ok else "unreachable",
        "heartbeat": "ok" if heartbeat_ok else "unavailable",
        "test_job": job_status,
        "arbitrary_dispatch_enabled": False,
        "training_dispatch_enabled": False,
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
    assert execute_test_job({"job_id": "a" * 32, "job_type": "connectivity-smoke",
                             "challenge": "b" * 32}, peer_ok=True,
                            heartbeat_ok=True) == {"challenge": "b" * 32, "passed": True}
    assert execute_test_job({"job_id": "a" * 32, "job_type": "connectivity-smoke",
                             "challenge": "b" * 32}, peer_ok=False,
                            heartbeat_ok=True) == {"challenge": "b" * 32, "passed": False}
    assert execute_test_job({"job_id": "a" * 32, "job_type": "shell.exec",
                             "challenge": "b" * 32}, peer_ok=True,
                            heartbeat_ok=True) is None
    print('{"self_test":"passed","arbitrary_dispatch_enabled":false}')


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
