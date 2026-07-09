"""AgentStore core - agent-scoped persistent storage on SQLite.

Pure stdlib. The MCP layer (server.py) is a thin wrapper around this class,
so the storage engine is testable and reusable without any MCP dependency.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

TTL_TIERS: dict[str, int | None] = {
    "ephemeral": 60 * 60,          # 1 hour
    "session": 24 * 60 * 60,       # 24 hours
    "working": 7 * 24 * 60 * 60,   # 7 days
    "durable": None,               # never expires
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    namespace   TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    tier        TEXT NOT NULL DEFAULT 'working',
    agent_id    TEXT NOT NULL,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    expires_at  REAL,
    PRIMARY KEY (namespace, key)
);
CREATE INDEX IF NOT EXISTS idx_entries_expiry ON entries (expires_at);

CREATE TABLE IF NOT EXISTS audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,
    agent_id   TEXT NOT NULL,
    namespace  TEXT NOT NULL,
    op         TEXT NOT NULL,
    key        TEXT,
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ns ON audit (namespace, ts);
"""


class NamespaceError(PermissionError):
    """Raised when an agent touches a namespace it is not bound to."""


class AgentStore:
    """SQLite-backed key-value store with namespaces, TTL tiers and audit log.

    Namespace isolation: an ``allowed_namespaces`` list (optional) binds the
    agent to specific namespaces. If provided, any operation outside the list
    raises ``NamespaceError`` and the attempt itself is audited.
    """

    def __init__(
        self,
        db_path: str | Path = "agentstore.db",
        agent_id: str = "default-agent",
        allowed_namespaces: list[str] | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.allowed_namespaces = allowed_namespaces
        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # -- internals ---------------------------------------------------------

    def _now(self) -> float:
        return time.time()

    def _check_namespace(self, namespace: str, op: str) -> None:
        if self.allowed_namespaces is not None and namespace not in self.allowed_namespaces:
            self._audit(namespace, "denied:" + op, None, "namespace not bound to agent")
            raise NamespaceError(
                f"agent '{self.agent_id}' is not bound to namespace '{namespace}'"
            )

    def _audit(self, namespace: str, op: str, key: str | None, detail: str | None = None) -> None:
        self._conn.execute(
            "INSERT INTO audit (ts, agent_id, namespace, op, key, detail) VALUES (?,?,?,?,?,?)",
            (self._now(), self.agent_id, namespace, op, key, detail),
        )
        self._conn.commit()

    def _purge_expired(self) -> int:
        cur = self._conn.execute(
            "DELETE FROM entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
            (self._now(),),
        )
        self._conn.commit()
        return cur.rowcount

    # -- public API (mirrors the seven MCP tools) --------------------------

    def set(self, namespace: str, key: str, value: Any, tier: str = "working") -> dict:
        if tier not in TTL_TIERS:
            raise ValueError(f"unknown tier '{tier}'; valid tiers: {sorted(TTL_TIERS)}")
        self._check_namespace(namespace, "set")
        self._purge_expired()
        now = self._now()
        ttl = TTL_TIERS[tier]
        expires_at = now + ttl if ttl is not None else None
        payload = json.dumps(value)
        self._conn.execute(
            """INSERT INTO entries (namespace, key, value, tier, agent_id, created_at, updated_at, expires_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(namespace, key) DO UPDATE SET
                 value=excluded.value, tier=excluded.tier, agent_id=excluded.agent_id,
                 updated_at=excluded.updated_at, expires_at=excluded.expires_at""",
            (namespace, key, payload, tier, self.agent_id, now, now, expires_at),
        )
        self._conn.commit()
        self._audit(namespace, "set", key, f"tier={tier}")
        return {"namespace": namespace, "key": key, "tier": tier, "expires_at": expires_at}

    def get(self, namespace: str, key: str) -> Any | None:
        self._check_namespace(namespace, "get")
        self._purge_expired()
        row = self._conn.execute(
            "SELECT value FROM entries WHERE namespace=? AND key=?", (namespace, key)
        ).fetchone()
        self._audit(namespace, "get", key, "hit" if row else "miss")
        return json.loads(row["value"]) if row else None

    def delete(self, namespace: str, key: str) -> bool:
        self._check_namespace(namespace, "delete")
        cur = self._conn.execute(
            "DELETE FROM entries WHERE namespace=? AND key=?", (namespace, key)
        )
        self._conn.commit()
        deleted = cur.rowcount > 0
        self._audit(namespace, "delete", key, "deleted" if deleted else "absent")
        return deleted

    def list_keys(self, namespace: str, prefix: str = "") -> list[dict]:
        self._check_namespace(namespace, "list")
        self._purge_expired()
        rows = self._conn.execute(
            """SELECT key, tier, updated_at, expires_at FROM entries
               WHERE namespace=? AND key LIKE ? ORDER BY key""",
            (namespace, prefix + "%"),
        ).fetchall()
        self._audit(namespace, "list", None, f"prefix='{prefix}' n={len(rows)}")
        return [dict(r) for r in rows]

    def query(self, namespace: str, contains: str, limit: int = 50) -> list[dict]:
        self._check_namespace(namespace, "query")
        self._purge_expired()
        rows = self._conn.execute(
            """SELECT key, value, tier FROM entries
               WHERE namespace=? AND value LIKE ? ORDER BY updated_at DESC LIMIT ?""",
            (namespace, f"%{contains}%", limit),
        ).fetchall()
        self._audit(namespace, "query", None, f"contains='{contains}' n={len(rows)}")
        return [
            {"key": r["key"], "value": json.loads(r["value"]), "tier": r["tier"]} for r in rows
        ]

    def stats(self, namespace: str) -> dict:
        self._check_namespace(namespace, "stats")
        self._purge_expired()
        row = self._conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(value)),0) AS bytes
               FROM entries WHERE namespace=?""",
            (namespace,),
        ).fetchone()
        by_tier = {
            r["tier"]: r["n"]
            for r in self._conn.execute(
                "SELECT tier, COUNT(*) AS n FROM entries WHERE namespace=? GROUP BY tier",
                (namespace,),
            )
        }
        self._audit(namespace, "stats", None)
        return {"namespace": namespace, "entries": row["n"], "bytes": row["bytes"], "by_tier": by_tier}

    def audit_read(
        self, namespace: str | None = None, limit: int = 100, op: str | None = None
    ) -> list[dict]:
        clauses, params = [], []
        if namespace is not None:
            self._check_namespace(namespace, "audit_read")
            clauses.append("namespace=?")
            params.append(namespace)
        elif self.allowed_namespaces is not None:
            clauses.append("agent_id=?")
            params.append(self.agent_id)
        if op is not None:
            clauses.append("op=?")
            params.append(op)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT ts, agent_id, namespace, op, key, detail FROM audit {where} ORDER BY ts DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self._conn.close()
