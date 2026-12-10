import unittest

from reign.testing_node import (
    APP_INVENTORY,
    ConfigurationError,
    config_from_env,
    heartbeat_url,
    ping_peer,
)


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
