import unittest

from reign.testing_node import (
    APP_INVENTORY,
    ConfigurationError,
    config_from_env,
    execute_test_job,
    heartbeat_url,
    ping_peer,
    process_next_test_job,
)
import json


def valid_env():
    return {
        "REIGN_NODE_ID": "testing-node-1",
        "REIGN_NODE_TOKEN": "a" * 64,
        "REIGN_NODE_MANAGER_URL": "https://manager.example.test",
        "REIGN_NODE_PEER": "render-reign-core",
        "REIGN_TAILSCALE_SOCKET": "/tmp/tailscale.sock",
        "REIGN_NODE_HEARTBEAT_SECONDS": "30",
    }


class TestingNodeConfigTests(unittest.TestCase):
    def test_accepts_scoped_test_node_configuration(self):
        config = config_from_env(valid_env())
        self.assertEqual(config["node_id"], "testing-node-1")
        self.assertEqual(config["peer"], "render-reign-core")
        self.assertEqual(config["heartbeat_seconds"], 30)
        self.assertTrue(heartbeat_url(config).endswith(
            "/api/nodes/testing-node-1/heartbeat"))

    def test_rejects_non_tls_manager_url(self):
        env = valid_env()
        env["REIGN_NODE_MANAGER_URL"] = "http://manager.example.test"
        with self.assertRaises(ConfigurationError):
            config_from_env(env)

    def test_rejects_invalid_token_without_echoing_it(self):
        env = valid_env()
        env["REIGN_NODE_TOKEN"] = "not-a-token"
        with self.assertRaisesRegex(ConfigurationError, "Invalid node configuration"):
            config_from_env(env)

    def test_rejects_peer_shell_metacharacters(self):
        env = valid_env()
        env["REIGN_NODE_PEER"] = "core;curl.example"
        with self.assertRaises(ConfigurationError):
            config_from_env(env)

    def test_inventory_is_connectivity_only(self):
        self.assertEqual(len(APP_INVENTORY), 1)
        self.assertEqual(APP_INVENTORY[0]["model"], "none")
        self.assertEqual(APP_INVENTORY[0]["runtime"], "tailscale")

    def test_worker_executes_only_the_fixed_connectivity_smoke(self):
        self.assertEqual(execute_test_job({"job_id": "a" * 32,
                                           "job_type": "connectivity-smoke",
                                           "challenge": "b" * 32},
                         peer_ok=True, heartbeat_ok=True),
                         {"challenge": "b" * 32, "passed": True})
        self.assertEqual(execute_test_job({"job_id": "a" * 32,
                                           "job_type": "connectivity-smoke",
                                           "challenge": "b" * 32},
                         peer_ok=False, heartbeat_ok=True),
                         {"challenge": "b" * 32, "passed": False})
        self.assertIsNone(execute_test_job({"job_id": "a" * 32,
                                            "job_type": "shell.exec",
                                            "challenge": "b" * 32, "command": "id"},
                          peer_ok=True, heartbeat_ok=True))

    def test_worker_claims_and_completes_test_job_with_node_token(self):
        config = config_from_env(valid_env())
        seen = []

        class Response:
            status = 200

            def __init__(self, body):
                self.body = body

            def read(self, _limit):
                return json.dumps(self.body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def opener(request, *, timeout):
            self.assertEqual(timeout, 8)
            self.assertEqual(request.headers["X-node-token"], config["token"])
            seen.append((request.method, request.full_url))
            if request.method == "GET":
                return Response({"test_job_dispatch_enabled": True,
                                 "job": {"job_id": "a" * 32,
                                         "job_type": "connectivity-smoke",
                                         "challenge": "b" * 32}})
            return Response({"job_id": "a" * 32, "status": "succeeded"})

        self.assertEqual(process_next_test_job(config, peer_ok=True,
                                               heartbeat_ok=True, opener=opener), "succeeded")
        self.assertEqual([method for method, _ in seen], ["GET", "POST"])
        self.assertTrue(seen[0][1].endswith("/api/nodes/testing-node-1/jobs/next"))
        self.assertTrue(seen[1][1].endswith("/jobs/" + "a" * 32 + "/result"))

    def test_failed_live_connectivity_is_recorded_as_failed_not_awarded(self):
        config = config_from_env(valid_env())

        class Response:
            status = 200

            def __init__(self, body):
                self.body = body

            def read(self, _limit):
                return json.dumps(self.body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def opener(request, *, timeout):
            if request.method == "GET":
                return Response({"test_job_dispatch_enabled": True,
                                 "job": {"job_id": "a" * 32,
                                         "job_type": "connectivity-smoke",
                                         "challenge": "b" * 32}})
            self.assertEqual(json.loads(request.data),
                             {"challenge": "b" * 32, "passed": False})
            return Response({"job_id": "a" * 32, "status": "failed"})

        self.assertEqual(process_next_test_job(config, peer_ok=False,
                                               heartbeat_ok=True, opener=opener), "failed")

    def test_ping_uses_argument_array_and_bounded_timeout(self):
        seen = {}

        class Result:
            returncode = 0

        def runner(args, **kwargs):
            seen["args"] = args
            seen["kwargs"] = kwargs
            return Result()

        config = config_from_env(valid_env())
        self.assertTrue(ping_peer(config, runner=runner))
        self.assertIn("render-reign-core", seen["args"])
        self.assertEqual(seen["kwargs"]["timeout"], 8)
        self.assertEqual(seen["kwargs"]["shell"] if "shell" in seen["kwargs"] else False, False)


if __name__ == "__main__":
    unittest.main()
