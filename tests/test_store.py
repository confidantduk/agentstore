import time

import pytest

from agentstore.store import AgentStore, NamespaceError, TTL_TIERS


@pytest.fixture()
def store(tmp_path):
    s = AgentStore(tmp_path / "test.db", agent_id="test-agent")
    yield s
    s.close()


def test_set_get_roundtrip(store):
    store.set("ns1", "config", {"a": 1, "b": [2, 3]})
    assert store.get("ns1", "config") == {"a": 1, "b": [2, 3]}


def test_get_miss_returns_none(store):
    assert store.get("ns1", "absent") is None


def test_overwrite_updates_value(store):
    store.set("ns1", "k", "v1")
    store.set("ns1", "k", "v2")
    assert store.get("ns1", "k") == "v2"


def test_namespace_separation(store):
    store.set("ns1", "k", "one")
    store.set("ns2", "k", "two")
    assert store.get("ns1", "k") == "one"
    assert store.get("ns2", "k") == "two"


def test_ttl_expiry(store, monkeypatch):
    store.set("ns1", "temp", "gone soon", tier="ephemeral")
    assert store.get("ns1", "temp") == "gone soon"
    real_time = time.time()
    monkeypatch.setattr(store, "_now", lambda: real_time + TTL_TIERS["ephemeral"] + 1)
    assert store.get("ns1", "temp") is None


def test_durable_never_expires(store, monkeypatch):
    store.set("ns1", "keep", "forever", tier="durable")
    real_time = time.time()
    monkeypatch.setattr(store, "_now", lambda: real_time + 10 * 365 * 24 * 3600)
    assert store.get("ns1", "keep") == "forever"


def test_invalid_tier_rejected(store):
    with pytest.raises(ValueError):
        store.set("ns1", "k", "v", tier="immortal")


def test_delete(store):
    store.set("ns1", "k", "v")
    assert store.delete("ns1", "k") is True
    assert store.delete("ns1", "k") is False
    assert store.get("ns1", "k") is None


def test_list_keys_with_prefix(store):
    store.set("ns1", "task:1", "a")
    store.set("ns1", "task:2", "b")
    store.set("ns1", "other", "c")
    keys = [r["key"] for r in store.list_keys("ns1", prefix="task:")]
    assert keys == ["task:1", "task:2"]


def test_query_values(store):
    store.set("ns1", "note1", {"text": "escalation pending"})
    store.set("ns1", "note2", {"text": "all clear"})
    hits = store.query("ns1", "escalation")
    assert len(hits) == 1
    assert hits[0]["key"] == "note1"


def test_stats(store):
    store.set("ns1", "a", "x", tier="durable")
    store.set("ns1", "b", "y", tier="working")
    s = store.stats("ns1")
    assert s["entries"] == 2
    assert s["by_tier"] == {"durable": 1, "working": 1}
    assert s["bytes"] > 0


def test_namespace_isolation_enforced(tmp_path):
    s = AgentStore(tmp_path / "iso.db", agent_id="bound-agent", allowed_namespaces=["mine"])
    s.set("mine", "k", "v")
    with pytest.raises(NamespaceError):
        s.set("theirs", "k", "v")
    with pytest.raises(NamespaceError):
        s.get("theirs", "k")
    denied = [a for a in s.audit_read(limit=50) if a["op"].startswith("denied:")]
    assert len(denied) == 2
    s.close()


def test_audit_trail_written(store):
    store.set("ns1", "k", "v")
    store.get("ns1", "k")
    store.delete("ns1", "k")
    ops = [a["op"] for a in store.audit_read(namespace="ns1", limit=10)]
    assert ops[:3] == ["delete", "get", "set"]
    assert all(a["agent_id"] == "test-agent" for a in store.audit_read(limit=10))


def test_audit_filter_by_op(store):
    store.set("ns1", "k", "v")
    store.get("ns1", "k")
    only_gets = store.audit_read(namespace="ns1", op="get")
    assert len(only_gets) == 1
    assert only_gets[0]["op"] == "get"
