"""AX node console authentication and no secret exposure."""
import os
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fastapi.testclient import TestClient
from reign.ax import app
from reign import ax_auth

SETTINGS = {
    "CORE_TOKEN": "c" * 40,
    "AX_SESSION_KEY": "s" * 40,
    "AX_ADMIN_PASSWORD": "p" * 40,
    "AX_PUBLIC_ORIGIN": "https://ax.example.com",
}


class NodeAXTests(unittest.TestCase):
    def test_node_manager_page_login_and_csrf(self):
        with patch.dict(os.environ, SETTINGS):
            with TestClient(app, base_url="https://ax.example.com") as client:
                result = client.get("/nodes", follow_redirects=False)
                self.assertEqual(result.status_code, 303)
                self.assertEqual(result.headers["location"], "/?next=%2Fnodes")
                self.assertEqual(client.get("/api/nodes").status_code, 401)
                self.assertEqual(client.post("/api/nodes/enroll", json={}).status_code, 401)
                self.assertEqual(client.post("/login", json={"password": "p" * 40}).status_code, 200)
                page = client.get("/nodes")
                self.assertEqual(page.status_code, 200)
                self.assertIn("Distributed Node Manager", page.text)
                self.assertIn("dispatch disabled", page.text.lower())
                self.assertNotIn(SETTINGS["CORE_TOKEN"], page.text)
                self.assertEqual(client.post("/api/nodes/enroll", json={}).status_code, 403)
                self.assertEqual(client.post("/api/nodes/enroll", json={},
                    headers={"Origin": "https://evil.example",
                             "X-CSRF-Token": client.cookies.get("ax_csrf")}).status_code, 403)

    def test_training_and_rewards_deep_links_redirect_to_login(self):
        with patch.dict(os.environ, SETTINGS):
            with TestClient(app, base_url="https://ax.example.com") as client:
                for path in ("/training", "/rewards"):
                    result = client.get(path, follow_redirects=False)
                    self.assertEqual(result.status_code, 303)
                    self.assertEqual(result.headers["location"], f"/?next=%2F{path.lstrip('/')}")

    def test_authenticated_node_receives_only_fixed_test_job_routes(self):
        verifier = ax_auth.hash_password("synthetic-node-manager-password")
        node_user = json.dumps({"node-tester": {
            "display_name": "Node Tester", "password_hash": verifier}})
        with patch.dict(os.environ, {**SETTINGS, "AX_NODE_MANAGER_USERS_JSON": node_user}):
            with TestClient(app, base_url="https://ax.example.com") as client:
                self.assertEqual(client.post("/login", json={"username": "node-tester",
                                                               "password": "synthetic-node-manager-password"}).status_code, 200)

                async def fake_core(method, path, data=None):
                    if path == "/api/nodes":
                        return httpx.Response(200, json={"nodes": [
                            {"node_id": "testing-node-1", "status": "online"}]})
                    if path == "/api/node-jobs":
                        return httpx.Response(200, json={"jobs": []})
                    raise AssertionError(f"unexpected Core path {path}")

                with patch("reign.ax.core", new=AsyncMock(side_effect=fake_core)):
                    inventory = client.get("/api/nodes")
                    self.assertEqual(inventory.status_code, 200, inventory.text)
                    self.assertEqual(inventory.json()["nodes"][0]["node_id"], "testing-node-1")
                    self.assertEqual(client.get("/api/node-jobs").status_code, 200)

                self.assertEqual(client.get("/training").status_code, 403)
                self.assertEqual(client.get("/rewards").status_code, 403)
                self.assertEqual(client.get("/api/node-rewards").status_code, 403)
                self.assertEqual(client.post("/api/nodes/testing-node-1/token/rotate").status_code, 403)

    def test_owner_can_rotate_node_token_with_csrf_and_token_is_returned_once(self):
        with patch.dict(os.environ, SETTINGS):
            with TestClient(app, base_url="https://ax.example.com") as client:
                self.assertEqual(client.post("/login", json={"password": "p" * 40}).status_code, 200)
                with patch("reign.ax.core", new=AsyncMock(return_value=httpx.Response(
                        200, json={"node_id": "testing-node-1", "enrollment_token": "a" * 64,
                                   "status": "awaiting_heartbeat", "dispatch_enabled": False}))):
                    result = client.post("/api/nodes/testing-node-1/token/rotate", json={},
                                         headers={"Origin": "https://ax.example.com",
                                                  "X-CSRF-Token": client.cookies.get("ax_csrf")})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["enrollment_token"], "a" * 64)

    def test_node_job_proxy_rejects_missing_token_and_forwards_scoped_token(self):
        with patch.dict(os.environ, SETTINGS):
            with TestClient(app, base_url="https://ax.example.com") as client:
                token = "a" * 64
                self.assertEqual(client.get("/api/nodes/testing-node-1/jobs/next").status_code, 401)
                with patch("reign.ax.core_origin", return_value="http://core.test"), \
                        patch.object(app.state.http, "get", new_callable=AsyncMock) as upstream_get, \
                        patch.object(app.state.http, "post", new_callable=AsyncMock) as upstream_post:
                    upstream_get.return_value = httpx.Response(200, json={"job": None,
                                                                         "test_job_dispatch_enabled": True})
                    response = client.get("/api/nodes/testing-node-1/jobs/next",
                                          headers={"X-Node-Token": token})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["job"], None)
                    self.assertEqual(upstream_get.await_args.kwargs["headers"], {"x-node-token": token})
                    upstream_post.return_value = httpx.Response(200, json={
                        "job_id": "a" * 32, "status": "succeeded", "credits_awarded": 1,
                        "reward_unit": "node-credit"})
                    result = client.post("/api/nodes/testing-node-1/jobs/" + "a" * 32 + "/result",
                                         headers={"X-Node-Token": token},
                                         json={"challenge": "b" * 32, "passed": True})
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(upstream_post.await_args.kwargs["json"],
                                     {"challenge": "b" * 32, "passed": True})
