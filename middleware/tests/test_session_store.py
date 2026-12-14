"""Unit and contract tests for all AG-UI <-> GEAP session mapping backends."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ag_ui_geap.app import build_session_store
from ag_ui_geap.config import Settings
from ag_ui_geap.session_store import (
    FirestoreSessionStore,
    GcsSessionStore,
    InMemorySessionStore,
    RedisSessionStore,
    StatelessSessionCodec,
    StatelessSessionStore,
    build_session_key,
)


class _NotFound(Exception):
    """Fake GCS NotFound exception matching google.api_core.exceptions.NotFound."""

    code = 404


class FakeGcsBlob:
    def __init__(self, store: dict[str, str], name: str) -> None:
        self._store = store
        self.name = name
        self.last_content_type: str | None = None

    def download_as_text(self, encoding: str = "utf-8") -> str:
        if self.name not in self._store:
            raise _NotFound(f"No such object: {self.name}")
        return self._store[self.name]

    def upload_from_string(self, data: str, content_type: str = "application/json") -> None:
        self.last_content_type = content_type
        self._store[self.name] = data


class FakeGcsBucket:
    def __init__(self) -> None:
        self.objects: dict[str, str] = {}

    def blob(self, name: str) -> FakeGcsBlob:
        return FakeGcsBlob(self.objects, name)


class _FakeFirestoreSnapshot:
    def __init__(self, data: dict[str, Any] | None) -> None:
        self._data = data
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _FakeFirestoreDocRef:
    def __init__(self, store: dict[str, dict[str, Any]], doc_id: str) -> None:
        self._store = store
        self._doc_id = doc_id

    async def get(self) -> _FakeFirestoreSnapshot:
        return _FakeFirestoreSnapshot(self._store.get(self._doc_id))

    async def set(self, payload: dict[str, Any]) -> None:
        self._store[self._doc_id] = dict(payload)


class _FakeFirestoreCollection:
    def __init__(self, store: dict[str, dict[str, Any]]) -> None:
        self._store = store

    def document(self, doc_id: str) -> _FakeFirestoreDocRef:
        return _FakeFirestoreDocRef(self._store, doc_id)


class FakeFirestoreClient:
    def __init__(self) -> None:
        self.collections: dict[str, dict[str, dict[str, Any]]] = {}

    def collection(self, name: str) -> _FakeFirestoreCollection:
        return _FakeFirestoreCollection(self.collections.setdefault(name, {}))


class FakeRedisClient:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key: str) -> Any:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value
        self.ttls[key] = ex


def test_build_session_key_is_deterministic_safe_and_collision_resistant() -> None:
    k1 = build_session_key("alice@example.com", "thread-1")
    k2 = build_session_key("alice@example.com", "thread-1")
    assert k1 == k2
    assert "/" not in k1
    assert ".." not in k1

    # Different raw inputs that sanitize to the same prefix must still produce distinct keys.
    k_slash = build_session_key("a/b", "t1")
    k_under = build_session_key("a_b", "t1")
    assert k_slash != k_under

    # Path traversal characters are stripped out safely.
    k_trav = build_session_key("../../etc/passwd", "../thread")
    assert "/" not in k_trav
    assert ".." not in k_trav


async def test_in_memory_session_store_get_set_and_ttl() -> None:
    store = InMemorySessionStore(ttl_seconds=60)
    assert await store.get("u1", "t1") is None
    await store.set("u1", "t1", "geap-1")
    assert await store.get("u1", "t1") == "geap-1"
    assert await store.get("u2", "t1") is None

    # Force expiration and confirm miss.
    store._sessions[("u1", "t1")] = ("geap-1", datetime.now(UTC) - timedelta(seconds=1))
    assert await store.get("u1", "t1") is None


async def test_gcs_session_store_uses_filename_as_key_and_stores_json() -> None:
    bucket = FakeGcsBucket()
    store = GcsSessionStore(
        bucket_name="my-sessions-bucket",
        prefix="ag-ui-sessions",
        ttl_seconds=3600,
        bucket=bucket,
    )

    assert await store.get("user-1", "thread-42") is None

    await store.set("user-1", "thread-42", "geap-sess-999")
    expected_blob = store.blob_name("user-1", "thread-42")
    assert expected_blob.startswith("ag-ui-sessions/user-1__thread-42__")
    assert expected_blob.endswith(".json")
    assert expected_blob in bucket.objects

    stored = json.loads(bucket.objects[expected_blob])
    assert stored["user_id"] == "user-1"
    assert stored["thread_id"] == "thread-42"
    assert stored["session_id"] == "geap-sess-999"
    assert "updated_at" in stored
    assert "expires_at" in stored

    assert await store.get("user-1", "thread-42") == "geap-sess-999"

    # Expired JSON payload returns None.
    stored["expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    bucket.objects[expected_blob] = json.dumps(stored)
    assert await store.get("user-1", "thread-42") is None

    # Corrupt JSON payload is ignored gracefully.
    bucket.objects[expected_blob] = "{not-valid-json"
    assert await store.get("user-1", "thread-42") is None


async def test_gcs_session_store_supports_empty_prefix() -> None:
    bucket = FakeGcsBucket()
    store = GcsSessionStore(bucket_name="b", prefix="", bucket=bucket)
    await store.set("u", "t", "s-1")
    key = store.blob_name("u", "t")
    assert "/" not in key
    assert key.endswith(".json")
    assert await store.get("u", "t") == "s-1"


async def test_firestore_session_store_get_set_and_ttl() -> None:
    client = FakeFirestoreClient()
    store = FirestoreSessionStore(
        collection="ag_ui_sessions",
        ttl_seconds=3600,
        client=client,
    )

    assert await store.get("u1", "t1") is None
    await store.set("u1", "t1", "geap-fs-1")
    assert await store.get("u1", "t1") == "geap-fs-1"

    doc_id = store.doc_id("u1", "t1")
    doc = client.collections["ag_ui_sessions"][doc_id]
    assert doc["session_id"] == "geap-fs-1"
    assert isinstance(doc["expires_at"], datetime)

    # Expired doc returns None.
    doc["expires_at"] = datetime.now(UTC) - timedelta(seconds=5)
    assert await store.get("u1", "t1") is None


async def test_redis_session_store_get_set_and_bytes_decode() -> None:
    client = FakeRedisClient()
    store = RedisSessionStore(
        url="redis://localhost:6379/0",
        prefix="agui",
        ttl_seconds=1800,
        client=client,
    )

    assert await store.get("u1", "t1") is None
    await store.set("u1", "t1", "geap-redis-1")
    rkey = store.redis_key("u1", "t1")
    assert rkey.startswith("agui:u1__t1__")
    assert client.ttls[rkey] == 1800
    assert await store.get("u1", "t1") == "geap-redis-1"

    # Also handles raw bytes returned by non-decoding Redis clients.
    client.data[rkey] = b"geap-redis-bytes"
    assert await store.get("u1", "t1") == "geap-redis-bytes"


def test_stateless_session_codec_unsigned_and_hmac_signed() -> None:
    plain = StatelessSessionCodec(state_key="_geap_session", secret="")
    tok = plain.encode("u1", "t1", "sess-123")
    assert tok == "sess-123"
    assert plain.decode("u1", "t1", tok) == "sess-123"
    assert plain.decode("u1", "t1", None) is None

    signed = StatelessSessionCodec(state_key="_geap_session", secret="super-secret-key")
    signed_tok = signed.encode("u1", "t1", "sess-123")
    assert signed_tok.startswith("sess-123.")
    assert signed.decode("u1", "t1", signed_tok) == "sess-123"

    # Rejects unsigned token, tampered signature, and cross-user/thread replay.
    assert signed.decode("u1", "t1", "sess-123") is None
    assert signed.decode("u1", "t1", "sess-123.deadbeef") is None
    assert signed.decode("u2", "t1", signed_tok) is None
    assert signed.decode("u1", "t2", signed_tok) is None


def test_build_session_store_factory_and_validation() -> None:
    assert isinstance(build_session_store(Settings(session_store="memory")), InMemorySessionStore)
    assert isinstance(
        build_session_store(Settings(session_store="firestore")), FirestoreSessionStore
    )
    assert isinstance(
        build_session_store(Settings(session_store="gcs", session_gcs_bucket="my-bucket")),
        GcsSessionStore,
    )
    assert isinstance(
        build_session_store(
            Settings(session_store="redis", session_redis_url="redis://127.0.0.1:6379/0")
        ),
        RedisSessionStore,
    )
    assert isinstance(
        build_session_store(Settings(session_store="stateless", session_stateless_secret="s")),
        StatelessSessionStore,
    )

    with pytest.raises(ValueError, match="AG_UI_GEAP_SESSION_GCS_BUCKET"):
        build_session_store(Settings(session_store="gcs"))

    with pytest.raises(ValueError, match="AG_UI_GEAP_SESSION_REDIS_URL"):
        build_session_store(Settings(session_store="redis"))
