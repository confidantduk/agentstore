"""AgentStore MCP server - seven tools over the SQLite store.

Run:  python -m agentstore.server
Env:  AGENTSTORE_DB   path to SQLite file (default ./agentstore.db)
      AGENTSTORE_AGENT_ID     identity recorded in the audit log
      AGENTSTORE_NAMESPACES   comma-separated allowlist (empty = unrestricted)
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from agentstore.store import AgentStore, TTL_TIERS

_namespaces = os.environ.get("AGENTSTORE_NAMESPACES", "").strip()

store = AgentStore(
    db_path=os.environ.get("AGENTSTORE_DB", "agentstore.db"),
    agent_id=os.environ.get("AGENTSTORE_AGENT_ID", "default-agent"),
    allowed_namespaces=[n.strip() for n in _namespaces.split(",") if n.strip()] or None,
)

mcp = FastMCP(
    "agentstore",
    instructions=(
        "Agent-scoped persistent storage. Namespaces isolate data between agents; "
        f"TTL tiers control retention ({', '.join(sorted(TTL_TIERS))}); every operation is audited."
    ),
)


@mcp.tool()
def store_set(namespace: str, key: str, value: Any, tier: str = "working") -> dict:
    """Store a JSON-serialisable value. Tiers: ephemeral 1h, session 24h, working 7d, durable forever."""
    return store.set(namespace, key, value, tier)


@mcp.tool()
def store_get(namespace: str, key: str) -> Any:
    """Fetch a value by namespace and key. Returns null on miss or expiry."""
    return store.get(namespace, key)


@mcp.tool()
def store_delete(namespace: str, key: str) -> dict:
    """Delete a key. Returns whether anything was removed."""
    return {"deleted": store.delete(namespace, key)}


@mcp.tool()
def store_list(namespace: str, prefix: str = "") -> list[dict]:
    """List keys in a namespace, optionally filtered by key prefix."""
    return store.list_keys(namespace, prefix)


@mcp.tool()
def store_query(namespace: str, contains: str, limit: int = 50) -> list[dict]:
    """Search stored values for a substring. Returns key, value and tier, newest first."""
    return store.query(namespace, contains, limit)


@mcp.tool()
def store_stats(namespace: str) -> dict:
    """Entry count, total bytes and per-tier breakdown for a namespace."""
    return store.stats(namespace)


@mcp.tool()
def audit_read(namespace: str | None = None, limit: int = 100, op: str | None = None) -> list[dict]:
    """Read the audit trail, newest first. Filter by namespace and/or operation name."""
    return store.audit_read(namespace, limit, op)


if __name__ == "__main__":
    mcp.run()
