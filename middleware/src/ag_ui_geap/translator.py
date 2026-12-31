"""Stateful translator from GEAP / ADK events to AG-UI protocol events."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from ag_ui.core import (
    BaseEvent,
    EventType,
    ReasoningEndEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    ReasoningStartEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

logger = logging.getLogger(__name__)

_REDACTED_KEYS = frozenset(
    {
        "client_secret",
        "clientSecret",
        "access_token",
        "accessToken",
        "refresh_token",
        "refreshToken",
        "id_token",
        "idToken",
        "api_key",
        "apiKey",
    }
)


def _redact_secrets(value: Any) -> Any:
    """Recursively remove sensitive credential fields before emitting events to a browser."""
    if isinstance(value, dict):
        return {k: _redact_secrets(v) for k, v in value.items() if str(k) not in _REDACTED_KEYS}
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


def _extract_auth_request(call_id: str, call_args: Any) -> dict[str, Any]:
    """Normalize an ADK `adk_request_credential` payload into a browser-safe consent object."""
    args = call_args if isinstance(call_args, dict) else {}
    auth_config = args.get("auth_config") or args.get("authConfig") or {}
    if not isinstance(auth_config, dict):
        auth_config = {}
    auth_scheme = auth_config.get("auth_scheme") or auth_config.get("authScheme") or {}
    if not isinstance(auth_scheme, dict):
        auth_scheme = {}

    raw_flows = auth_scheme.get("flows")
    flows: dict[str, Any] = raw_flows if isinstance(raw_flows, dict) else {}
    auth_code = (
        flows.get("authorizationCode")
        or flows.get("authorization_code")
        or flows.get("implicit")
        or {}
    )
    if not isinstance(auth_code, dict):
        auth_code = {}

    exchanged = (
        auth_config.get("exchanged_auth_credential")
        or auth_config.get("exchangedAuthCredential")
        or {}
    )
    exchanged_oauth = exchanged.get("oauth2") if isinstance(exchanged, dict) else {}
    if not isinstance(exchanged_oauth, dict):
        exchanged_oauth = {}

    auth_uri = (
        exchanged_oauth.get("auth_uri")
        or exchanged_oauth.get("authUri")
        or auth_code.get("authorizationUrl")
        or auth_code.get("authorization_url")
        or args.get("authorization_uri")
        or ""
    )
    raw_scopes = auth_code.get("scopes") or args.get("scopes") or []
    if isinstance(raw_scopes, dict):
        scopes = [str(k) for k in raw_scopes]
    elif isinstance(raw_scopes, list):
        scopes = [str(s) for s in raw_scopes]
    else:
        scopes = []

    provider = str(
        auth_scheme.get("provider")
        or auth_scheme.get("description")
        or args.get("provider")
        or "External Service"
    )
    return {
        "call_id": str(args.get("function_call_id") or call_id),
        "provider": provider,
        "authorization_uri": str(auth_uri),
        "scopes": scopes,
        "status": "pending",
    }


def _escape_json_pointer(key: str) -> str:
    """Escape a key for RFC 6901 JSON Pointer paths."""
    return key.replace("~", "~0").replace("/", "~1")


def _extract_error(event: dict[str, Any]) -> tuple[str, str | None] | None:
    """Detect both GEAP terminal runtime error frames and ADK event errors.

    - Terminal runtime error frame (camelCase): `errorCode` / `errorMessage`
      (and optionally `code` / `message`) with no ADK metadata.
    - ADK event error (snake_case): `error_code` / `error_message` inside an ADK event.
    """
    if "errorCode" in event or "errorMessage" in event:
        code = str(event.get("errorCode") or event.get("code") or "RUNTIME_ERROR")
        message = str(event.get("errorMessage") or event.get("message") or "Upstream runtime error")
        return message, code

    if event.get("error_code") or event.get("error_message"):
        code = str(event.get("error_code") or "ADK_ERROR")
        message = str(event.get("error_message") or "ADK agent error")
        return message, code

    return None


async def translate_adk_stream(
    adk_events: AsyncIterator[dict[str, Any]],
    thread_id: str,
    run_id: str,
    *,
    expose_error_details: bool = False,
) -> AsyncIterator[BaseEvent]:
    """Translate a stream of raw GEAP/ADK event dicts into AG-UI protocol events."""
    yield RunStartedEvent(
        type=EventType.RUN_STARTED,
        thread_id=thread_id,
        run_id=run_id,
    )

    open_message_id: str | None = None
    streamed_partial_text = False
    open_reasoning_id: str | None = None
    streamed_partial_reasoning = False
    emitted_partial_reasoning_in_turn = False
    emitted_partial_text_in_turn = False
    emitted_tool_call_ids: set[str] = set()
    active_tool_steps: dict[str, str] = {}

    def _close_open_message() -> TextMessageEndEvent | None:
        nonlocal open_message_id, streamed_partial_text
        if open_message_id is None:
            return None
        end_event = TextMessageEndEvent(
            type=EventType.TEXT_MESSAGE_END,
            message_id=open_message_id,
        )
        open_message_id = None
        streamed_partial_text = False
        return end_event

    def _close_open_reasoning() -> list[BaseEvent]:
        nonlocal open_reasoning_id, streamed_partial_reasoning
        if open_reasoning_id is None:
            return []
        rid = open_reasoning_id
        open_reasoning_id = None
        streamed_partial_reasoning = False
        return [
            ReasoningMessageEndEvent(
                type=EventType.REASONING_MESSAGE_END,
                message_id=rid,
            ),
            ReasoningEndEvent(
                type=EventType.REASONING_END,
                message_id=rid,
            ),
        ]

    try:
        async for event in adk_events:
            err = _extract_error(event)
            if err is not None:
                for evt in _close_open_reasoning():
                    yield evt
                if (end_evt := _close_open_message()) is not None:
                    yield end_evt
                message, code = err
                yield RunErrorEvent(
                    type=EventType.RUN_ERROR,
                    message=message,
                    code=code,
                )
                return

            is_partial = bool(event.get("partial", False))
            content = event.get("content") or {}
            parts = content.get("parts") or [] if isinstance(content, dict) else []

            for part in parts:
                if not isinstance(part, dict):
                    continue

                if part.get("thought") is True:
                    thought_text = part.get("text")
                    if not (isinstance(thought_text, str) and thought_text):
                        continue
                    if (end_evt := _close_open_message()) is not None:
                        yield end_evt
                    if is_partial:
                        if open_reasoning_id is None:
                            open_reasoning_id = f"reason-{uuid.uuid4().hex[:12]}"
                            yield ReasoningStartEvent(
                                type=EventType.REASONING_START,
                                message_id=open_reasoning_id,
                            )
                            yield ReasoningMessageStartEvent(
                                type=EventType.REASONING_MESSAGE_START,
                                message_id=open_reasoning_id,
                                role="reasoning",
                            )
                        yield ReasoningMessageContentEvent(
                            type=EventType.REASONING_MESSAGE_CONTENT,
                            message_id=open_reasoning_id,
                            delta=thought_text,
                        )
                        streamed_partial_reasoning = True
                        emitted_partial_reasoning_in_turn = True
                    else:
                        if streamed_partial_reasoning or emitted_partial_reasoning_in_turn:
                            # ADK emits a final aggregated thought event after partial chunks;
                            # close any active reasoning block without duplicating content.
                            for evt in _close_open_reasoning():
                                yield evt
                        else:
                            if open_reasoning_id is None:
                                open_reasoning_id = f"reason-{uuid.uuid4().hex[:12]}"
                                yield ReasoningStartEvent(
                                    type=EventType.REASONING_START,
                                    message_id=open_reasoning_id,
                                )
                                yield ReasoningMessageStartEvent(
                                    type=EventType.REASONING_MESSAGE_START,
                                    message_id=open_reasoning_id,
                                    role="reasoning",
                                )
                            yield ReasoningMessageContentEvent(
                                type=EventType.REASONING_MESSAGE_CONTENT,
                                message_id=open_reasoning_id,
                                delta=thought_text,
                            )
                            for evt in _close_open_reasoning():
                                yield evt
                    continue

                text = part.get("text")
                if isinstance(text, str) and text:
                    for evt in _close_open_reasoning():
                        yield evt
                    if is_partial:
                        if open_message_id is None:
                            open_message_id = f"msg-{uuid.uuid4().hex[:12]}"
                            yield TextMessageStartEvent(
                                type=EventType.TEXT_MESSAGE_START,
                                message_id=open_message_id,
                                role="assistant",
                            )
                        yield TextMessageContentEvent(
                            type=EventType.TEXT_MESSAGE_CONTENT,
                            message_id=open_message_id,
                            delta=text,
                        )
                        streamed_partial_text = True
                        emitted_partial_text_in_turn = True
                    else:
                        if streamed_partial_text or emitted_partial_text_in_turn:
                            # ADK emits a final aggregated text event after partial chunks;
                            # close the active message without duplicating already-streamed text.
                            if (end_evt := _close_open_message()) is not None:
                                yield end_evt
                        else:
                            if open_message_id is None:
                                open_message_id = f"msg-{uuid.uuid4().hex[:12]}"
                                yield TextMessageStartEvent(
                                    type=EventType.TEXT_MESSAGE_START,
                                    message_id=open_message_id,
                                    role="assistant",
                                )
                            yield TextMessageContentEvent(
                                type=EventType.TEXT_MESSAGE_CONTENT,
                                message_id=open_message_id,
                                delta=text,
                            )
                            if (end_evt := _close_open_message()) is not None:
                                yield end_evt

                func_call = part.get("function_call") or part.get("functionCall")
                if isinstance(func_call, dict):
                    # In ADK StreamingMode.SSE, function_call can appear in both a
                    # partial event and the final aggregated event; emit once on final.
                    if is_partial:
                        continue
                    for evt in _close_open_reasoning():
                        yield evt
                    if (end_evt := _close_open_message()) is not None:
                        yield end_evt
                    call_id = str(func_call.get("id") or f"call-{uuid.uuid4().hex[:12]}")
                    if call_id in emitted_tool_call_ids:
                        continue
                    emitted_tool_call_ids.add(call_id)
                    call_name = str(func_call.get("name") or "unknown_tool")
                    call_args = func_call.get("args") or {}
                    safe_args = (
                        _redact_secrets(call_args)
                        if call_name == "adk_request_credential"
                        else call_args
                    )
                    step_name = f"tool:{call_name}"
                    active_tool_steps[call_id] = step_name

                    yield StepStartedEvent(
                        type=EventType.STEP_STARTED,
                        step_name=step_name,
                    )
                    yield ToolCallStartEvent(
                        type=EventType.TOOL_CALL_START,
                        tool_call_id=call_id,
                        tool_call_name=call_name,
                    )
                    yield ToolCallArgsEvent(
                        type=EventType.TOOL_CALL_ARGS,
                        tool_call_id=call_id,
                        delta=json.dumps(safe_args, ensure_ascii=False),
                    )
                    yield ToolCallEndEvent(
                        type=EventType.TOOL_CALL_END,
                        tool_call_id=call_id,
                    )
                    if call_name == "adk_request_credential":
                        auth_delta: list[Any] = [
                            {
                                "op": "add",
                                "path": "/_auth_request",
                                "value": _extract_auth_request(call_id, call_args),
                            }
                        ]
                        yield StateDeltaEvent(
                            type=EventType.STATE_DELTA,
                            delta=auth_delta,
                        )

                func_resp = part.get("function_response") or part.get("functionResponse")
                if isinstance(func_resp, dict):
                    for evt in _close_open_reasoning():
                        yield evt
                    if (end_evt := _close_open_message()) is not None:
                        yield end_evt
                    call_id = str(func_resp.get("id") or f"call-{uuid.uuid4().hex[:12]}")
                    resp_name = str(func_resp.get("name") or "")
                    resp_payload = func_resp.get("response")
                    if resp_name == "adk_request_credential":
                        resp_payload = _redact_secrets(resp_payload)
                    serialized = (
                        resp_payload
                        if isinstance(resp_payload, str)
                        else json.dumps(
                            resp_payload if resp_payload is not None else {},
                            ensure_ascii=False,
                        )
                    )
                    yield ToolCallResultEvent(
                        type=EventType.TOOL_CALL_RESULT,
                        message_id=f"tool-{uuid.uuid4().hex[:12]}",
                        tool_call_id=call_id,
                        content=serialized,
                        role="tool",
                    )
                    finished_step = active_tool_steps.pop(call_id, None)
                    if finished_step:
                        yield StepFinishedEvent(
                            type=EventType.STEP_FINISHED,
                            step_name=finished_step,
                        )
                    if resp_name == "adk_request_credential":
                        clear_auth_delta: list[Any] = [
                            {
                                "op": "add",
                                "path": "/_auth_request",
                                "value": None,
                            }
                        ]
                        yield StateDeltaEvent(
                            type=EventType.STATE_DELTA,
                            delta=clear_auth_delta,
                        )

            if not is_partial:
                # End of an ADK turn/step: reset per-turn partial dedup flags for the next turn.
                emitted_partial_reasoning_in_turn = False
                emitted_partial_text_in_turn = False

            actions = event.get("actions") or {}
            state_delta = (
                actions.get("state_delta") or actions.get("stateDelta")
                if isinstance(actions, dict)
                else None
            )
            if isinstance(state_delta, dict) and state_delta:
                patch_ops: list[Any] = [
                    {
                        "op": "add",
                        "path": f"/{_escape_json_pointer(str(k))}",
                        "value": v,
                    }
                    for k, v in state_delta.items()
                    if not str(k).startswith("temp:")
                ]
                if patch_ops:
                    yield StateDeltaEvent(
                        type=EventType.STATE_DELTA,
                        delta=patch_ops,
                    )

        for evt in _close_open_reasoning():
            yield evt
        if (end_evt := _close_open_message()) is not None:
            yield end_evt

        yield RunFinishedEvent(
            type=EventType.RUN_FINISHED,
            thread_id=thread_id,
            run_id=run_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unhandled error while translating ADK stream")
        for evt in _close_open_reasoning():
            yield evt
        if (end_evt := _close_open_message()) is not None:
            yield end_evt
        status_code = getattr(exc, "status_code", None)
        if expose_error_details:
            client_message = str(exc)
        elif isinstance(status_code, int):
            client_message = (
                f"Upstream Agent Runtime error (HTTP {status_code}). "
                "Check middleware logs for details."
            )
        else:
            client_message = "Agent execution failed. Check middleware logs for details."
        yield RunErrorEvent(
            type=EventType.RUN_ERROR,
            message=client_message,
            code=type(exc).__name__,
        )
