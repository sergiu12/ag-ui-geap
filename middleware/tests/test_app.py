"""Integration tests for the FastAPI AG-UI SSE endpoint and session persistence modes."""

from __future__ import annotations

import json
from typing import Any

import httpx

from ag_ui_geap import __version__
from ag_ui_geap.app import create_app
from ag_ui_geap.config import Settings
from ag_ui_geap.runtime_client import MockRuntimeClient
from ag_ui_geap.session_store import (
    FirestoreSessionStore,
    GcsSessionStore,
    RedisSessionStore,
    StatelessSessionStore,
)
from tests.test_session_store import FakeFirestoreClient, FakeGcsBucket, FakeRedisClient


def _parse_sse_events(raw_body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in raw_body.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    events.append(json.loads(payload))
    return events


async def test_healthz() -> None:
    app = create_app(settings=Settings(mode="mock"))
    assert app.version == __version__
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "mode": "mock", "session_store": "memory"}


async def test_agent_endpoint_streams_ag_ui_sse_and_reuses_session() -> None:
    mock_runtime = MockRuntimeClient()
    app = create_app(settings=Settings(mode="mock"), runtime_client=mock_runtime)
    transport = httpx.ASGITransport(app=app)

    payload_1 = {
        "threadId": "thread-game-1",
        "runId": "run-1",
        "state": {"selected_model": "gemini-4-neon"},
        "messages": [{"id": "m1", "role": "user", "content": "Build a Pong game"}],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "tester-1"},
    }
    payload_2 = {
        "threadId": "thread-game-1",
        "runId": "run-2",
        "state": {},
        "messages": [
            {"id": "m1", "role": "user", "content": "Build a Pong game"},
            {"id": "m2", "role": "user", "content": "Hello again"},
        ],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "tester-1"},
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp1 = await client.post("/agent", json=payload_1)
        resp2 = await client.post("/agent", json=payload_2)

    assert resp1.status_code == 200
    assert "text/event-stream" in resp1.headers["content-type"]

    events1 = _parse_sse_events(resp1.text)
    event_types_1 = [e["type"] for e in events1]
    assert event_types_1[0] == "RUN_STARTED"
    assert "REASONING_START" in event_types_1
    assert "REASONING_MESSAGE_CONTENT" in event_types_1
    assert "REASONING_END" in event_types_1
    assert "STEP_STARTED" in event_types_1
    assert "TOOL_CALL_START" in event_types_1
    assert "STEP_FINISHED" in event_types_1
    assert "STATE_DELTA" in event_types_1
    assert "TEXT_MESSAGE_CONTENT" in event_types_1
    assert event_types_1[-1] == "RUN_FINISHED"

    state_deltas = [e for e in events1 if e["type"] == "STATE_DELTA"]
    assert state_deltas[0]["delta"][0]["path"] == "/current_game"
    game = state_deltas[0]["delta"][0]["value"]
    assert game["title"] == "Neon Paddle Pong"
    assert game["model"] == "gemini-4-neon"
    assert "AudioContext" in game["html_code"]
    assert mock_runtime.requested_models[0] == "gemini-4-neon"

    # Second turn on same thread_id must reuse the GEAP session instead of creating a new one.
    assert resp2.status_code == 200
    assert len(mock_runtime.created_sessions) == 1


async def test_multi_replica_session_reuse_with_gcs_json_store() -> None:
    shared_bucket = FakeGcsBucket()
    shared_runtime = MockRuntimeClient()

    app_replica_a = create_app(
        settings=Settings(mode="mock", session_store="gcs", session_gcs_bucket="demo-bucket"),
        runtime_client=shared_runtime,
        session_store=GcsSessionStore(bucket_name="demo-bucket", bucket=shared_bucket),
    )
    app_replica_b = create_app(
        settings=Settings(mode="mock", session_store="gcs", session_gcs_bucket="demo-bucket"),
        runtime_client=shared_runtime,
        session_store=GcsSessionStore(bucket_name="demo-bucket", bucket=shared_bucket),
    )

    payload = {
        "threadId": "thread-gcs-1",
        "runId": "run-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Hello"}],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "alice"},
    }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_replica_a), base_url="http://replica-a"
    ) as client_a:
        resp1 = await client_a.post("/agent", json=payload)
    assert resp1.status_code == 200
    assert len(shared_runtime.created_sessions) == 1
    assert len(shared_bucket.objects) == 1

    # Turn 2 hits a completely separate replica and reuses the session from the GCS JSON file.
    payload_2 = {**payload, "runId": "run-2"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_replica_b), base_url="http://replica-b"
    ) as client_b:
        resp2 = await client_b.post("/agent", json=payload_2)
    assert resp2.status_code == 200
    assert len(shared_runtime.created_sessions) == 1


async def test_multi_replica_session_reuse_with_firestore_and_redis_stores() -> None:
    shared_fs = FakeFirestoreClient()
    shared_runtime_fs = MockRuntimeClient()
    app_fs_a = create_app(
        settings=Settings(mode="mock", session_store="firestore"),
        runtime_client=shared_runtime_fs,
        session_store=FirestoreSessionStore(client=shared_fs),
    )
    app_fs_b = create_app(
        settings=Settings(mode="mock", session_store="firestore"),
        runtime_client=shared_runtime_fs,
        session_store=FirestoreSessionStore(client=shared_fs),
    )

    payload = {
        "threadId": "thread-fs-1",
        "runId": "run-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Hello"}],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "bob"},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_fs_a), base_url="http://fs-a"
    ) as c_a:
        assert (await c_a.post("/agent", json=payload)).status_code == 200
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_fs_b), base_url="http://fs-b"
    ) as c_b:
        assert (await c_b.post("/agent", json={**payload, "runId": "run-2"})).status_code == 200
    assert len(shared_runtime_fs.created_sessions) == 1

    shared_redis = FakeRedisClient()
    shared_runtime_r = MockRuntimeClient()
    app_r_a = create_app(
        settings=Settings(mode="mock", session_store="redis", session_redis_url="redis://fake"),
        runtime_client=shared_runtime_r,
        session_store=RedisSessionStore(client=shared_redis),
    )
    app_r_b = create_app(
        settings=Settings(mode="mock", session_store="redis", session_redis_url="redis://fake"),
        runtime_client=shared_runtime_r,
        session_store=RedisSessionStore(client=shared_redis),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_r_a), base_url="http://r-a"
    ) as c_a:
        assert (await c_a.post("/agent", json=payload)).status_code == 200
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_r_b), base_url="http://r-b"
    ) as c_b:
        assert (await c_b.post("/agent", json={**payload, "runId": "run-2"})).status_code == 200
    assert len(shared_runtime_r.created_sessions) == 1


async def test_stateless_mode_emits_signed_state_delta_and_reuses_session_across_replicas() -> None:
    shared_runtime = MockRuntimeClient()
    secret = "test-hmac-secret-123"
    app_a = create_app(
        settings=Settings(
            mode="mock",
            session_store="stateless",
            session_stateless_secret=secret,
        ),
        runtime_client=shared_runtime,
        session_store=StatelessSessionStore(secret=secret),
    )
    app_b = create_app(
        settings=Settings(
            mode="mock",
            session_store="stateless",
            session_stateless_secret=secret,
        ),
        runtime_client=shared_runtime,
        session_store=StatelessSessionStore(secret=secret),
    )

    payload_1 = {
        "threadId": "thread-stateless-1",
        "runId": "run-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Hello"}],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "carol"},
    }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_a), base_url="http://stateless-a"
    ) as client_a:
        resp1 = await client_a.post("/agent", json=payload_1)
    assert resp1.status_code == 200

    events1 = _parse_sse_events(resp1.text)
    assert events1[0]["type"] == "RUN_STARTED"
    assert events1[1]["type"] == "STATE_DELTA"
    assert events1[1]["delta"][0]["path"] == "/_geap_session"
    # "add" (not "replace"): the key is absent from client state on the first turn, and
    # @ag-ui/client validates patches, so a "replace" there would drop the whole delta.
    assert events1[1]["delta"][0]["op"] == "add"
    assert events1[-1]["type"] == "RUN_FINISHED"
    token = events1[1]["delta"][0]["value"]
    assert "." in token
    assert len(shared_runtime.created_sessions) == 1

    # Turn 2 echoes AG-UI state back to a separate replica -> reuses session, no new STATE_DELTA.
    payload_2 = {**payload_1, "runId": "run-2", "state": {"_geap_session": token}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_b), base_url="http://stateless-b"
    ) as client_b:
        resp2 = await client_b.post("/agent", json=payload_2)
    assert resp2.status_code == 200
    assert len(shared_runtime.created_sessions) == 1

    # Tampered token is rejected and safely allocates a fresh session instead of reusing.
    payload_tampered = {**payload_1, "runId": "run-3", "state": {"_geap_session": "fake.bad"}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_b), base_url="http://stateless-b"
    ) as client_b:
        resp3 = await client_b.post("/agent", json=payload_tampered)
    assert resp3.status_code == 200
    assert len(shared_runtime.created_sessions) == 2
