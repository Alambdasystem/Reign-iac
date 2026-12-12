"""Restricted node inventory, fixed smoke jobs and non-cash test credits.

Registered nodes are not live agents, provider adapters, shell endpoints or
capability-dispatch authorities. The only job is a bounded connectivity nonce
check; no cloud provisioning, model or training work is performed here.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path

MOUNT = "/var/data/reign-vault"
FILENAME = "reign-nodes.sqlite3"
ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
KINDS = frozenset({"render", "aws", "azure", "onprem", "edge"})
CAPABILITIES = frozenset({
    "browser.observe", "browser.action", "model.inference",
    "knowledge.retrieve", "workflow.execute",
})
MAX_NODES = 40
HEARTBEAT_TTL_SECONDS = 90


class NodeDenied(PermissionError):
    """Uniform rejection without disclosing enrollment state or secrets."""


def _id(value: str) -> str:
    if type(value) is not str or not ID_PATTERN.fullmatch(value):
        raise ValueError("Invalid node ID")
    return value


def _capabilities(values) -> tuple[str, ...]:
    if type(values) is not list or len(values) > 12 or any(
            type(x) is not str or x not in CAPABILITIES for x in values):
        raise ValueError("Unsupported node capabilities")
    if len(set(values)) != len(values):
        raise ValueError("Duplicate node capabilities")
    return tuple(sorted(values))


def app_inventory(values):
    fields = {"app_id": 128, "name": 80, "version": 32, "model": 120, "runtime": 80}
    if not isinstance(values, list) or len(values) > 12:
        raise ValueError("Invalid app inventory")
    ids = set()
    for item in values:
        if not isinstance(item, dict) or set(item) != set(fields):
            raise ValueError("Invalid app inventory")
        for key, limit in fields.items():
            value = item[key]
            if not isinstance(value, str) or not 1 <= len(value) <= limit or not value.isprintable() or not value.strip():
                raise ValueError("Invalid app metadata")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", item["app_id"]) or item["app_id"] in ids:
            raise ValueError("Invalid app identity")
        ids.add(item["app_id"])
    return json.dumps(values, separators=(",", ":"))


async def heartbeat_body(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise ValueError("Oversized heartbeat")
        body.extend(chunk)
    if not body:
        return None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Invalid heartbeat") from None
    if not isinstance(payload, dict) or set(payload) != {"apps"}:
        raise ValueError("Invalid heartbeat")
    app_inventory(payload["apps"])
    return payload["apps"]


async def test_result_body(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024:
            raise ValueError("Oversized node test result")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Invalid node test result") from None
    if (not isinstance(payload, dict) or set(payload) != {"challenge", "passed"}
            or type(payload["challenge"]) is not str
            or not re.fullmatch(r"[a-f0-9]{32}", payload["challenge"])
            or type(payload["passed"]) is not bool):
        raise ValueError("Invalid node test result")
    return payload


class NodeRegistry:
    def __init__(self, path: str, *, clock=None):
        self.path = path
        self.clock = clock or time.time
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS nodes (
                node_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                label TEXT NOT NULL,
                capabilities TEXT NOT NULL,
                token_hash BLOB NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_seen INTEGER,
                created_at INTEGER NOT NULL
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS node_apps (
                node_id TEXT PRIMARY KEY, inventory TEXT NOT NULL, reported_at INTEGER NOT NULL
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS node_jobs (
                job_id TEXT PRIMARY KEY,
                node_id TEXT NOT NULL REFERENCES nodes(node_id),
                job_type TEXT NOT NULL CHECK(job_type = 'connectivity-smoke'),
                status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed')),
                challenge TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                lease_until INTEGER,
                completed_at INTEGER,
                passed INTEGER
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS node_jobs_dispatch
                ON node_jobs(node_id,status,created_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS node_reward_ledger (
                entry_id TEXT PRIMARY KEY,
                node_id TEXT NOT NULL REFERENCES nodes(node_id),
                job_id TEXT NOT NULL UNIQUE REFERENCES node_jobs(job_id),
                credits INTEGER NOT NULL CHECK(credits > 0),
                created_at INTEGER NOT NULL
            )""")

    @classmethod
    def from_env(cls):
        if os.getenv("REIGN_NODES_MODE") != "inventory":
            raise RuntimeError("Node inventory is not enabled")
        if (os.getenv("REIGN_VAULT_DIR") != MOUNT or
                os.path.realpath(MOUNT) != MOUNT or not os.path.ismount(MOUNT)):
            raise RuntimeError("Verified private Core disk required")
        st = os.stat(MOUNT)
        if not stat.S_ISDIR(st.st_mode) or (st.st_mode & 0o077) or not os.access(MOUNT, os.W_OK):
            raise RuntimeError("Private Core disk not writable")
        return cls(str(Path(MOUNT) / FILENAME))

    def _connect(self):
        if not Path(self.path).parent.is_dir():
            raise RuntimeError("Node storage unavailable")
        if os.path.lexists(self.path):
            st = os.stat(self.path, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_nlink != 1:
                raise RuntimeError("Unsafe node registry file")
        else:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(self.path, flags, 0o600)
                os.close(fd)
            except FileExistsError:
                raise RuntimeError("Concurrent registry initialization") from None
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _now(self) -> int:
        now = self.clock()
        if not isinstance(now, (int, float)) or not 0 <= now < 253402300799:
            raise RuntimeError("Invalid clock")
        return int(now)

    @staticmethod
    def _digest(token: str) -> bytes:
        if type(token) is not str or len(token) != 64 or any(
                c not in "0123456789abcdef" for c in token):
            raise NodeDenied("Node authentication denied")
        return hashlib.sha256(bytes.fromhex(token)).digest()

    def enroll(self, node_id: str, kind: str, label: str, capabilities: list[str]) -> dict:
        _id(node_id)
        if type(kind) is not str or kind not in KINDS:
            raise ValueError("Unsupported node kind")
        if type(label) is not str or not (1 <= len(label.strip()) <= 120):
            raise ValueError("Invalid node label")
        scopes = _capabilities(capabilities)
        token = secrets.token_hex(32)
        digest = self._digest(token)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] >= MAX_NODES:
                raise NodeDenied("Node registry capacity reached")
            try:
                db.execute("INSERT INTO nodes "
                           "(node_id,kind,label,capabilities,token_hash,created_at)"
                           " VALUES (?,?,?,?,?,?)",
                           (node_id, kind, label.strip(), json.dumps(scopes), digest, self._now()))
            except sqlite3.IntegrityError:
                raise NodeDenied("Node enrollment denied") from None
        # Issued once. Only the trusted admin API may return this token.
        return {"node_id": node_id, "enrollment_token": token,
                "status": "awaiting_heartbeat", "dispatch_enabled": False}

    def heartbeat(self, node_id: str, token: str, apps=None) -> dict:
        node_id = _id(node_id)
        digest = self._digest(token)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT token_hash, enabled FROM nodes WHERE node_id=?", (node_id,)
            ).fetchone()
            if row is None or not row[1] or not secrets.compare_digest(digest, row[0]):
                raise NodeDenied("Node authentication denied")
            seen = self._now()
            if apps is not None:
                inventory = app_inventory(apps)
                db.execute("INSERT INTO node_apps VALUES (?,?,?) ON CONFLICT(node_id) DO UPDATE SET "
                           "inventory=excluded.inventory, reported_at=excluded.reported_at",
                           (node_id, inventory, seen))
            db.execute("UPDATE nodes SET last_seen=? WHERE node_id=?", (seen, node_id))
        return {"node_id": node_id, "accepted": True, "inventory_updated": apps is not None, "dispatch_enabled": False}

    def rotate_token(self, node_id: str) -> dict:
        """Replace a node credential and reveal the replacement only once."""
        node_id = _id(node_id)
        token = secrets.token_hex(32)
        digest = self._digest(token)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE nodes SET token_hash=?,last_seen=NULL WHERE node_id=? AND enabled=1",
                (digest, node_id),
            )
            if not updated.rowcount:
                raise NodeDenied("Node credential rotation denied")
            db.execute("DELETE FROM node_apps WHERE node_id=?", (node_id,))
        return {"node_id": node_id, "enrollment_token": token,
                "status": "awaiting_heartbeat", "dispatch_enabled": False}

    def list_nodes(self) -> list[dict]:
        now = self._now()
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT n.node_id,kind,label,capabilities,enabled,last_seen,a.inventory,a.reported_at "
                "FROM nodes n LEFT JOIN node_apps a ON n.node_id=a.node_id ORDER BY n.node_id LIMIT ?", (MAX_NODES,)
            ).fetchall()
        result = []
        for node_id, kind, label, values, enabled, seen, inventory, reported in rows:
            online = bool(enabled and seen is not None and 0 <= now - seen <= HEARTBEAT_TTL_SECONDS)
            result.append({
                "node_id": node_id, "kind": kind, "label": label,
                "capabilities": json.loads(values),
                "status": "disabled" if not enabled else "online" if online else "offline",
                "last_seen": seen, "dispatch_enabled": False,
                "apps": json.loads(inventory) if inventory is not None else [], "apps_reported_at": reported,
            })
        return result

    def route_preview(self, capability: str) -> dict:
        if type(capability) is not str or capability not in CAPABILITIES:
            raise ValueError("Unsupported route capability")
        nodes = [n for n in self.list_nodes()
                 if n["status"] == "online" and capability in n["capabilities"]]
        return {
            "capability": capability,
            "candidate_nodes": [n["node_id"] for n in nodes],
            "eligible_count": len(nodes),
            "dispatch_enabled": False,
            "reason": "routing_preview_only_no_execution",
        }

    def disable(self, node_id: str) -> dict:
        node_id = _id(node_id)
        with closing(self._connect()) as db, db:
            changed = db.execute("UPDATE nodes SET enabled=0 WHERE node_id=?", (node_id,))
            if not changed.rowcount:
                raise NodeDenied("Node not found")
        return {"node_id": node_id, "status": "disabled", "dispatch_enabled": False}

    def create_connectivity_job(self, node_id: str) -> dict:
        """Queue one fixed, non-executing probe for a currently healthy node."""
        node_id = _id(node_id)
        now = self._now()
        job_id, challenge = secrets.token_hex(16), secrets.token_hex(16)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            node = db.execute("SELECT enabled,last_seen FROM nodes WHERE node_id=?", (node_id,)).fetchone()
            if node is None or not node[0] or node[1] is None or not 0 <= now - node[1] <= HEARTBEAT_TTL_SECONDS:
                raise NodeDenied("Node is not healthy")
            pending = db.execute(
                "SELECT 1 FROM node_jobs WHERE node_id=? AND status IN ('queued','running') LIMIT 1",
                (node_id,),
            ).fetchone()
            if pending:
                raise NodeDenied("A node test is already pending")
            db.execute("INSERT INTO node_jobs VALUES (?,?, 'connectivity-smoke','queued',?,?,NULL,NULL,NULL)",
                       (job_id, node_id, challenge, now))
        return {"job_id": job_id, "node_id": node_id, "job_type": "connectivity-smoke",
                "status": "queued", "credits_on_success": 1, "reward_unit": "node-credit"}

    def _authorized_node(self, db, node_id: str, token: str):
        digest = self._digest(token)
        row = db.execute("SELECT token_hash,enabled FROM nodes WHERE node_id=?", (node_id,)).fetchone()
        if row is None or not row[1] or not secrets.compare_digest(digest, row[0]):
            raise NodeDenied("Node authentication denied")

    def claim_next_job(self, node_id: str, token: str):
        node_id = _id(node_id)
        now = self._now()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._authorized_node(db, node_id, token)
            db.execute("UPDATE node_jobs SET status='queued',lease_until=NULL WHERE node_id=? AND status='running' AND lease_until<=?",
                       (node_id, now))
            row = db.execute(
                "SELECT job_id,job_type,challenge FROM node_jobs WHERE node_id=? AND status='queued' ORDER BY created_at LIMIT 1",
                (node_id,),
            ).fetchone()
            if row is None:
                return {"job": None, "test_job_dispatch_enabled": True}
            lease_until = now + 120
            db.execute("UPDATE node_jobs SET status='running',lease_until=? WHERE job_id=? AND status='queued'",
                       (lease_until, row[0]))
        return {"job": {"job_id": row[0], "job_type": row[1], "challenge": row[2]},
                "test_job_dispatch_enabled": True}

    def complete_connectivity_job(self, node_id: str, token: str, job_id: str,
                                  challenge: str, passed: bool) -> dict:
        node_id = _id(node_id)
        if (type(job_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", job_id)
                or type(challenge) is not str or not re.fullmatch(r"[a-f0-9]{32}", challenge)
                or type(passed) is not bool):
            raise ValueError("Invalid test result")
        now = self._now()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._authorized_node(db, node_id, token)
            row = db.execute(
                "SELECT status,challenge,passed FROM node_jobs WHERE job_id=? AND node_id=?",
                (job_id, node_id),
            ).fetchone()
            if row is None or not secrets.compare_digest(challenge, row[1]):
                raise NodeDenied("Job result rejected")
            if row[0] in {"succeeded", "failed"}:
                if row[2] != int(passed):
                    raise NodeDenied("Conflicting job result")
                credits = db.execute("SELECT credits FROM node_reward_ledger WHERE job_id=?", (job_id,)).fetchone()
                return {"job_id": job_id, "status": row[0], "credits_awarded": credits[0] if credits else 0,
                        "reward_unit": "node-credit"}
            if row[0] != "running":
                raise NodeDenied("Job result rejected")
            status = "succeeded" if passed else "failed"
            db.execute("UPDATE node_jobs SET status=?,completed_at=?,passed=?,lease_until=NULL WHERE job_id=?",
                       (status, now, int(passed), job_id))
            credits = 1 if passed else 0
            if credits:
                db.execute("INSERT INTO node_reward_ledger VALUES (?,?,?,?,?)",
                           (secrets.token_hex(16), node_id, job_id, credits, now))
        return {"job_id": job_id, "status": status, "credits_awarded": credits,
                "reward_unit": "node-credit"}

    def list_jobs(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT j.job_id,j.node_id,j.job_type,j.status,j.created_at,j.completed_at,r.credits "
                "FROM node_jobs j LEFT JOIN node_reward_ledger r ON r.job_id=j.job_id "
                "ORDER BY j.created_at DESC LIMIT 100"
            ).fetchall()
        return [{"job_id": row[0], "node_id": row[1], "job_type": row[2], "status": row[3],
                 "created_at": row[4], "completed_at": row[5], "credits_awarded": row[6] or 0,
                 "reward_unit": "node-credit"} for row in rows]

    def list_rewards(self) -> dict:
        with closing(self._connect()) as db:
            balances = db.execute(
                "SELECT n.node_id,n.label,COALESCE(SUM(r.credits),0) FROM nodes n "
                "LEFT JOIN node_reward_ledger r ON r.node_id=n.node_id GROUP BY n.node_id,n.label ORDER BY n.node_id"
            ).fetchall()
            entries = db.execute(
                "SELECT entry_id,node_id,job_id,credits,created_at FROM node_reward_ledger "
                "ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
        return {"unit": "node-credit", "cash_value": None, "payouts_enabled": False,
                "balances": [{"node_id": row[0], "label": row[1], "credits": row[2]} for row in balances],
                "entries": [{"entry_id": row[0], "node_id": row[1], "job_id": row[2],
                             "credits": row[3], "created_at": row[4]} for row in entries]}
