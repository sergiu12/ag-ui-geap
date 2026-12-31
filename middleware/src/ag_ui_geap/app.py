"""FastAPI application exposing an AG-UI SSE endpoint backed by GEAP Agent Runtime."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from ag_ui.core import EventType, RunAgentInput, RunErrorEvent, StateDeltaEvent
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from ag_ui_geap._version import __version__
from ag_ui_geap.config import Settings
from ag_ui_geap.runtime_client import (
    AgentRuntimeClient,
    GeapRuntimeClient,
    MockRuntimeClient,
)
from ag_ui_geap.session_store import (
    FirestoreSessionStore,
    GcsSessionStore,
    InMemorySessionStore,
    RedisSessionStore,
    SessionStore,
    StatelessSessionStore,
)
from ag_ui_geap.translator import translate_adk_stream

logger = logging.getLogger(__name__)

ALLOWED_MODELS: frozenset[str] = frozenset(
    {
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-4-carbon",
    }
)


def _is_model_allowed(model: str, cfg: Settings) -> bool:
    """Return True if `model` is permitted by `cfg.allowed_models` (or wildcard `*`)."""
    allowed = cfg.allowed_models
    return "*" in allowed or model in allowed


def _resolve_model(input_data: RunAgentInput, cfg: Settings) -> str | None:
    """Resolve an optional allowlisted Gemini model from AG-UI state or forwarded_props."""
    state = input_data.state
    if isinstance(state, dict):
        selected = state.get("selected_model")
        if isinstance(selected, str) and selected.strip() and _is_model_allowed(selected, cfg):
            return selected

    props = input_data.forwarded_props
    if isinstance(props, dict):
        selected = props.get("model")
        if isinstance(selected, str) and selected.strip() and _is_model_allowed(selected, cfg):
            return selected

    return None


def _format_client_error(exc: Exception, *, expose_details: bool) -> str:
    """Format an unhandled exception safely for browser-visible `RUN_ERROR` events."""
    if expose_details:
        return str(exc)
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return (
            f"Upstream Agent Runtime error (HTTP {status_code}). Check middleware logs for details."
        )
    return "Agent execution failed. Check middleware logs for details."


def _extract_latest_user_message(input_data: RunAgentInput) -> str:
    """Extract the most recent user message text from AG-UI RunAgentInput."""
    for msg in reversed(input_data.messages):
        if getattr(msg, "role", None) != "user":
            continue
        content = getattr(msg, "content", None)
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            text_parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            joined = "\n".join(p for p in text_parts if p).strip()
            if joined:
                return joined
    return ""


def _extract_adk_message(input_data: RunAgentInput) -> str | dict[str, Any]:
    """Extract either an ADK OAuth2 credential response or the latest user message text."""
    props = input_data.forwarded_props
    if isinstance(props, dict) and isinstance(props.get("auth_response"), dict):
        auth_resp = props["auth_response"]
        call_id = str(auth_resp.get("call_id") or auth_resp.get("id") or "")
        if call_id:
            return {
                "role": "user",
                "parts": [
                    {
                        "function_response": {
                            "id": call_id,
                            "name": "adk_request_credential",
                            "response": auth_resp.get("response", auth_resp),
                        }
                    }
                ],
            }

    if input_data.messages:
        last_msg = input_data.messages[-1]
        if getattr(last_msg, "role", None) == "tool":
            tool_call_id = getattr(last_msg, "tool_call_id", None) or getattr(
                last_msg, "toolCallId", None
            )
            if tool_call_id:
                raw_content = getattr(last_msg, "content", "")
                parsed_resp: Any = raw_content
                if isinstance(raw_content, str):
                    try:
                        parsed_resp = json.loads(raw_content)
                    except json.JSONDecodeError:
                        parsed_resp = {"result": raw_content}
                return {
                    "role": "user",
                    "parts": [
                        {
                            "function_response": {
                                "id": str(tool_call_id),
                                "name": "adk_request_credential",
                                "response": parsed_resp,
                            }
                        }
                    ],
                }

    return _extract_latest_user_message(input_data)


def _resolve_user_id(input_data: RunAgentInput, request: Request, cfg: Settings) -> str:
    """Resolve verified end-user ID from trusted header, optional forwarded_props, or default."""
    if cfg.user_id_header:
        header_uid = request.headers.get(cfg.user_id_header, "").strip()
        if header_uid:
            return header_uid[:128]
    if cfg.require_user_id_header:
        raise HTTPException(
            status_code=401,
            detail=f"Missing required verified user identity header: {cfg.user_id_header}",
        )
    if cfg.trust_forwarded_user_id:
        props = input_data.forwarded_props
        if isinstance(props, dict) and isinstance(props.get("user_id"), str) and props["user_id"]:
            return props["user_id"][:128]
    return cfg.default_user_id[:128]


def _extract_user_state_delta(request: Request, cfg: Settings) -> dict[str, Any] | None:
    """Extract an optional ephemeral end-user OAuth2 token into ADK `temp:` state."""
    if not cfg.user_token_header:
        return None
    token = request.headers.get(cfg.user_token_header, "").strip()
    if not token:
        return None
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        return None
    return {cfg.user_token_state_key: token}


def _extract_stateless_token(input_data: RunAgentInput, state_key: str) -> Any:
    """Extract a stateless session token from AG-UI state or forwarded_props."""
    state = input_data.state
    if isinstance(state, dict) and state_key in state:
        return state.get(state_key)
    props = input_data.forwarded_props
    if isinstance(props, dict) and state_key in props:
        return props.get(state_key)
    return None


def _escape_json_pointer(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def _build_runtime_client(settings: Settings) -> AgentRuntimeClient:
    if settings.mode == "mock":
        return MockRuntimeClient()
    return GeapRuntimeClient(
        resource_name=settings.resolved_resource_name(),
        location=settings.resolved_location(),
        timeout_seconds=settings.request_timeout_seconds,
    )


def build_session_store(settings: Settings) -> SessionStore:
    """Construct the configured session mapping store from `Settings`."""
    backend = settings.session_store
    if backend == "memory":
        return InMemorySessionStore(ttl_seconds=settings.session_ttl_seconds)
    if backend == "firestore":
        return FirestoreSessionStore(
            collection=settings.session_firestore_collection,
            project=settings.session_firestore_project or settings.project or None,
            database=settings.session_firestore_database,
            ttl_seconds=settings.session_ttl_seconds,
        )
    if backend == "gcs":
        if not settings.session_gcs_bucket:
            raise ValueError("GCS session store requires AG_UI_GEAP_SESSION_GCS_BUCKET to be set.")
        return GcsSessionStore(
            bucket_name=settings.session_gcs_bucket,
            prefix=settings.session_gcs_prefix,
            ttl_seconds=settings.session_ttl_seconds,
        )
    if backend == "redis":
        if not settings.session_redis_url:
            raise ValueError("Redis session store requires AG_UI_GEAP_SESSION_REDIS_URL to be set.")
        return RedisSessionStore(
            url=settings.session_redis_url,
            prefix=settings.session_redis_prefix,
            ttl_seconds=settings.session_ttl_seconds,
        )
    if backend == "stateless":
        return StatelessSessionStore(
            state_key=settings.session_stateless_state_key,
            secret=settings.session_stateless_secret,
        )
    raise ValueError(f"Unsupported session_store backend: {backend!r}")


def create_app(
    settings: Settings | None = None,
    runtime_client: AgentRuntimeClient | None = None,
    session_store: SessionStore | None = None,
) -> FastAPI:
    """Create and configure the AG-UI <-> GEAP Agent Runtime FastAPI application."""
    cfg = settings or Settings()
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO))

    client = runtime_client or _build_runtime_client(cfg)
    sessions = session_store or build_session_store(cfg)

    app = FastAPI(
        title="AG-UI GEAP Middleware",
        version=__version__,
        description=(
            "Translates AG-UI protocol requests to Google Cloud Gemini Platform "
            "Agent Runtime AdkApp."
        ),
    )

    if cfg.cors_allow_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_allow_origins,
            allow_credentials="*" not in cfg.cors_allow_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "mode": cfg.mode, "session_store": cfg.session_store}

    @app.post("/agent")
    async def run_agent(input_data: RunAgentInput, request: Request) -> StreamingResponse:
        accept_header = request.headers.get("accept")
        encoder = EventEncoder(accept=accept_header) if accept_header else EventEncoder()
        user_id = _resolve_user_id(input_data, request, cfg)
        user_message = _extract_adk_message(input_data)
        selected_model = _resolve_model(input_data, cfg)
        user_state_delta = _extract_user_state_delta(request, cfg)

        async def event_stream() -> AsyncIterator[str]:
            try:
                stateless_delta: StateDeltaEvent | None = None
                if isinstance(sessions, StatelessSessionStore):
                    raw_token = _extract_stateless_token(input_data, sessions.codec.state_key)
                    session_id = sessions.codec.decode(
                        user_id=user_id,
                        thread_id=input_data.thread_id,
                        token=raw_token,
                    )
                    if session_id is None:
                        session_id = await client.create_session(user_id=user_id)
                        encoded_token = sessions.codec.encode(
                            user_id=user_id,
                            thread_id=input_data.thread_id,
                            session_id=session_id,
                        )
                        escaped_key = _escape_json_pointer(sessions.codec.state_key)
                        delta_ops: list[Any] = [
                            {
                                "op": "add",
                                "path": f"/{escaped_key}",
                                "value": encoded_token,
                            }
                        ]
                        stateless_delta = StateDeltaEvent(
                            type=EventType.STATE_DELTA,
                            delta=delta_ops,
                        )
                else:
                    session_id = await sessions.get(user_id, input_data.thread_id)
                    if session_id is None:
                        session_id = await client.create_session(user_id=user_id)
                        await sessions.set(user_id, input_data.thread_id, session_id)

                adk_stream = client.stream_query(
                    user_id=user_id,
                    session_id=session_id,
                    message=user_message,
                    model=selected_model,
                    state_delta=user_state_delta,
                )
                async for ag_ui_event in translate_adk_stream(
                    adk_events=adk_stream,
                    thread_id=input_data.thread_id,
                    run_id=input_data.run_id,
                    expose_error_details=cfg.expose_error_details,
                ):
                    yield encoder.encode(ag_ui_event)
                    if stateless_delta is not None and ag_ui_event.type == EventType.RUN_STARTED:
                        yield encoder.encode(stateless_delta)
                        stateless_delta = None
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unhandled error in /agent stream")
                yield encoder.encode(
                    RunErrorEvent(
                        type=EventType.RUN_ERROR,
                        message=_format_client_error(
                            exc,
                            expose_details=cfg.expose_error_details,
                        ),
                        code=type(exc).__name__,
                    )
                )

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return app
