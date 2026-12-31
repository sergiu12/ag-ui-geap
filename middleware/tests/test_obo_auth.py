"""Tests for Case 1 (verified end-user identity) and Case 2 (OBO 3LO & temp token pass-through)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from ag_ui_geap.app import create_app
from ag_ui_geap.config import Settings
from ag_ui_geap.runtime_client import GeapRuntimeClient, MockRuntimeClient
from ag_ui_geap.translator import translate_adk_stream


def _parse_sse(raw_body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in raw_body.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    events.append(json.loads(payload))
    return events


def test_security_defaults_are_safe_by_default() -> None:
    cfg = Settings()
    assert cfg.trust_forwarded_user_id is False
    assert cfg.cors_allow_origins == []
    assert cfg.model_config.get("env_file") is None


async def test_case1_verified_header_overrides_forwarded_user_id_and_isolates_sessions() -> None:
    runtime = MockRuntimeClient()
    app = create_app(
        settings=Settings(mode="mock"),
        runtime_client=runtime,
    )
    payload = {
        "threadId": "shared-thread-1",
        "runId": "run-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Hello"}],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "spoofed-attacker@evil.com"},
    }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r_alice = await client.post(
            "/agent", json=payload, headers={"X-Ag-Ui-User-Id": "alice@example.com"}
        )
        r_bob = await client.post(
            "/agent", json=payload, headers={"X-Ag-Ui-User-Id": "bob@example.com"}
        )
        r_no_hdr = await client.post("/agent", json=payload)

    assert r_alice.status_code == 200
    assert r_bob.status_code == 200
    assert r_no_hdr.status_code == 200
    assert runtime.received_user_ids == [
        "alice@example.com",
        "bob@example.com",
        "ag-ui-user",  # spoofed forwardedProps.user_id ignored!
    ]
    # All three distinct users on the same threadId received isolated GEAP sessions.
    assert len(runtime.created_sessions) == 3


async def test_case1_require_user_id_header_rejects_unverified_requests() -> None:
    app = create_app(settings=Settings(mode="mock", require_user_id_header=True))
    payload = {
        "threadId": "t-1",
        "runId": "r-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Hi"}],
        "tools": [],
        "context": [],
        "forwardedProps": {"user_id": "spoofed"},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/agent", json=payload)
    assert resp.status_code == 401


def test_case2_settings_rejects_non_temp_user_token_state_key() -> None:
    with pytest.raises(ValueError, match="temp:"):
        Settings(user_token_state_key="persisted_user_token")


async def test_case2_pattern_b_temp_oauth_token_passthrough_and_outbound_stripping() -> None:
    runtime = MockRuntimeClient()
    app = create_app(settings=Settings(mode="mock"), runtime_client=runtime)
    payload = {
        "threadId": "t-obo-1",
        "runId": "r-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "List my Drive files"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/agent",
            json=payload,
            headers={
                "X-Ag-Ui-User-Id": "alice@example.com",
                "X-Ag-Ui-User-Access-Token": "Bearer fake-oauth-user-token",
            },
        )
    assert resp.status_code == 200
    assert runtime.received_state_deltas == [{"temp:user_access_token": "fake-oauth-user-token"}]
    assert "fake-oauth-user-token" not in resp.text

    # Also verify translator strips any temp:* keys from outbound ADK state_delta.
    async def _adk_stream() -> Any:
        yield {
            "actions": {
                "state_delta": {
                    "temp:user_access_token": "fake-oauth-should-not-leak",
                    "public_key": "ok",
                }
            }
        }

    translated = [e async for e in translate_adk_stream(_adk_stream(), "t-1", "r-1")]
    deltas = [e for e in translated if e.type.value == "STATE_DELTA"]
    assert len(deltas) == 1
    assert len(deltas[0].delta) == 1
    assert deltas[0].delta[0].path == "/public_key"
    assert deltas[0].delta[0].value == "ok"


async def test_case2_pattern_b_geap_runtime_client_sends_state_delta_in_run_config() -> None:
    captured: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        sse = 'data: {"content":{"parts":[{"text":"Done"}]}}\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    client = GeapRuntimeClient(
        resource_name="projects/p/locations/us-central1/reasoningEngines/1",
        location="us-central1",
        http_client=http_client,
    )

    async def _fake_token() -> str:
        return "adc-token"

    client._get_access_token = _fake_token  # type: ignore[method-assign]
    events = [
        e
        async for e in client.stream_query(
            user_id="alice@example.com",
            session_id="sess-1",
            message="Check Drive",
            model="gemini-3.8-flash",
            state_delta={"temp:user_access_token": "fake-oauth-test-token"},
        )
    ]
    await http_client.aclose()

    assert len(events) == 1
    assert captured[0]["input"]["user_id"] == "alice@example.com"
    assert captured[0]["input"]["run_config"]["custom_metadata"] == {
        "model": "gemini-3.8-flash",
        "state_delta": {"temp:user_access_token": "fake-oauth-test-token"},
    }


async def test_case2_pattern_a_adk_request_credential_redacts_secret_and_resumes() -> None:
    runtime = MockRuntimeClient()
    app = create_app(settings=Settings(mode="mock"), runtime_client=runtime)

    # Turn 1: Agent requests 3LO OAuth2 consent via adk_request_credential.
    payload_1 = {
        "threadId": "t-3lo-1",
        "runId": "r-1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Connect Drive for me"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp1 = await client.post(
            "/agent", json=payload_1, headers={"X-Ag-Ui-User-Id": "alice@example.com"}
        )

    assert resp1.status_code == 200
    assert "do-not-leak-secret" not in resp1.text

    events1 = _parse_sse(resp1.text)
    auth_deltas = [
        e
        for e in events1
        if e["type"] == "STATE_DELTA" and e["delta"][0]["path"] == "/_auth_request"
    ]
    assert len(auth_deltas) == 1
    # "add" creates the key on first use; "replace" on a missing key fails client-side.
    assert auth_deltas[0]["delta"][0]["op"] == "add"
    auth_req = auth_deltas[0]["delta"][0]["value"]
    assert auth_req["provider"] == "Google Drive"
    assert auth_req["authorization_uri"] == "https://accounts.google.com/o/oauth2/v2/auth"
    assert auth_req["scopes"] == ["https://www.googleapis.com/auth/drive.readonly"]
    assert auth_req["status"] == "pending"
    call_id = auth_req["call_id"]

    # Turn 2: Frontend resumes with tool message answering adk_request_credential.
    payload_2 = {
        "threadId": "t-3lo-1",
        "runId": "r-2",
        "state": {},
        "messages": [
            {"id": "m1", "role": "user", "content": "Connect Drive for me"},
            {
                "id": "m2",
                "role": "tool",
                "toolCallId": call_id,
                "content": json.dumps({"status": "authorized"}),
            },
        ],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp2 = await client.post(
            "/agent", json=payload_2, headers={"X-Ag-Ui-User-Id": "alice@example.com"}
        )

    assert resp2.status_code == 200
    events2 = _parse_sse(resp2.text)
    clear_deltas = [
        e
        for e in events2
        if e["type"] == "STATE_DELTA" and e["delta"][0]["path"] == "/_auth_request"
    ]
    assert len(clear_deltas) == 1
    assert clear_deltas[0]["delta"][0]["op"] == "add"
    assert clear_deltas[0]["delta"][0]["value"] is None
    text_chunks = [e["delta"] for e in events2 if e["type"] == "TEXT_MESSAGE_CONTENT"]
    assert "Authorization completed for alice@example.com" in "".join(text_chunks)
    # Same GEAP session reused across consent & resume turns.
    assert len(runtime.created_sessions) == 1


async def test_case2_pattern_a_redacts_secrets_in_adk_request_credential_response() -> None:
    async def _adk_stream() -> Any:
        yield {
            "id": "evt-resp-secret",
            "author": "sgb7000",
            "content": {
                "role": "user",
                "parts": [
                    {
                        "function_response": {
                            "id": "call-auth-1",
                            "name": "adk_request_credential",
                            "response": {
                                "status": "authorized",
                                "access_token": "leak-access-token",
                                "refresh_token": "leak-refresh-token",
                                "id_token": "leak-id-token",
                                "apiKey": "leak-api-key",
                                "nested": {"client_secret": "leak-client-secret"},
                            },
                        }
                    }
                ],
            },
        }

    translated = [e async for e in translate_adk_stream(_adk_stream(), "t-1", "r-1")]
    results = [e for e in translated if e.type.value == "TOOL_CALL_RESULT"]
    assert len(results) == 1
    body = results[0].content
    for forbidden in (
        "leak-access-token",
        "leak-refresh-token",
        "leak-id-token",
        "leak-api-key",
        "leak-client-secret",
    ):
        assert forbidden not in body
    assert json.loads(body) == {"status": "authorized", "nested": {}}
