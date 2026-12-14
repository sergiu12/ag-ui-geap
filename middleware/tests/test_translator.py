"""Unit tests for the ADK -> AG-UI event stream translator."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from ag_ui.core import EventType

from ag_ui_geap.translator import translate_adk_stream


async def _aiter(items: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
    for item in items:
        yield item


async def test_translates_thoughts_into_reasoning_events_and_text() -> None:
    events = [
        {
            "id": "e1",
            "author": "sgb7000",
            "content": {
                "role": "model",
                "parts": [
                    {"text": "internal reasoning", "thought": True},
                    {"text": "Hello from sgb7000!"},
                ],
            },
        }
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-1")]
    types = [e.type for e in result]

    assert types == [
        EventType.RUN_STARTED,
        EventType.REASONING_START,
        EventType.REASONING_MESSAGE_START,
        EventType.REASONING_MESSAGE_CONTENT,
        EventType.REASONING_MESSAGE_END,
        EventType.REASONING_END,
        EventType.TEXT_MESSAGE_START,
        EventType.TEXT_MESSAGE_CONTENT,
        EventType.TEXT_MESSAGE_END,
        EventType.RUN_FINISHED,
    ]
    assert result[3].delta == "internal reasoning"
    assert result[7].delta == "Hello from sgb7000!"


async def test_deduplicates_partial_streaming_thoughts_and_final_event() -> None:
    events = [
        {"partial": True, "content": {"parts": [{"text": "Step 1. ", "thought": True}]}},
        {"partial": True, "content": {"parts": [{"text": "Step 2.", "thought": True}]}},
        {"partial": False, "content": {"parts": [{"text": "Step 1. Step 2.", "thought": True}]}},
        {"partial": True, "content": {"parts": [{"text": "Done!"}]}},
        {"partial": False, "content": {"parts": [{"text": "Done!"}]}},
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-1b")]
    reasoning_deltas = [e.delta for e in result if e.type == EventType.REASONING_MESSAGE_CONTENT]
    text_deltas = [e.delta for e in result if e.type == EventType.TEXT_MESSAGE_CONTENT]

    assert reasoning_deltas == ["Step 1. ", "Step 2."]
    assert text_deltas == ["Done!"]
    assert sum(1 for e in result if e.type == EventType.REASONING_START) == 1
    assert sum(1 for e in result if e.type == EventType.REASONING_END) == 1


async def test_deduplicates_combined_final_thought_text_and_partial_function_call() -> None:
    fc_part = {
        "function_call": {
            "id": "call-1",
            "name": "publish_game",
            "args": {"title": "X"},
        }
    }
    events = [
        {"partial": True, "content": {"parts": [{"text": "Thinking...", "thought": True}]}},
        {"partial": True, "content": {"parts": [{"text": "Plan!"}]}},
        {"partial": True, "content": {"parts": [fc_part]}},
        {
            "partial": False,
            "content": {
                "parts": [
                    {"text": "Thinking...", "thought": True},
                    {"text": "Plan!"},
                    fc_part,
                ]
            },
        },
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-1c")]
    reasoning_deltas = [e.delta for e in result if e.type == EventType.REASONING_MESSAGE_CONTENT]
    assert reasoning_deltas == ["Thinking..."]
    assert [e.delta for e in result if e.type == EventType.TEXT_MESSAGE_CONTENT] == ["Plan!"]
    assert sum(1 for e in result if e.type == EventType.TOOL_CALL_START) == 1
    assert sum(1 for e in result if e.type == EventType.STEP_STARTED) == 1


async def test_deduplicates_partial_streaming_chunks_and_final_event() -> None:
    events = [
        {"partial": True, "content": {"parts": [{"text": "Hello "}]}},
        {"partial": True, "content": {"parts": [{"text": "world!"}]}},
        {"partial": False, "content": {"parts": [{"text": "Hello world!"}]}},
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-2")]
    content_deltas = [e.delta for e in result if e.type == EventType.TEXT_MESSAGE_CONTENT]

    assert content_deltas == ["Hello ", "world!"]
    assert sum(1 for e in result if e.type == EventType.TEXT_MESSAGE_START) == 1
    assert sum(1 for e in result if e.type == EventType.TEXT_MESSAGE_END) == 1
    assert result[-1].type == EventType.RUN_FINISHED


async def test_translates_tool_call_tool_result_and_state_delta() -> None:
    events = [
        {
            "id": "c1",
            "author": "sgb7000",
            "content": {
                "role": "model",
                "parts": [
                    {
                        "function_call": {
                            "id": "adk-call-1",
                            "name": "publish_game",
                            "args": {"title": "Pong", "html_code": "<html></html>"},
                        }
                    }
                ],
            },
        },
        {
            "id": "r1",
            "author": "sgb7000",
            "content": {
                "role": "user",
                "parts": [
                    {
                        "function_response": {
                            "id": "adk-call-1",
                            "name": "publish_game",
                            "response": {"status": "published"},
                        }
                    }
                ],
            },
            "actions": {
                "state_delta": {"current_game": {"title": "Pong", "html_code": "<html></html>"}}
            },
        },
        {
            "id": "t1",
            "author": "sgb7000",
            "content": {"role": "model", "parts": [{"text": "Game ready!"}]},
        },
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-3")]
    types = [e.type for e in result]

    assert types == [
        EventType.RUN_STARTED,
        EventType.STEP_STARTED,
        EventType.TOOL_CALL_START,
        EventType.TOOL_CALL_ARGS,
        EventType.TOOL_CALL_END,
        EventType.TOOL_CALL_RESULT,
        EventType.STEP_FINISHED,
        EventType.STATE_DELTA,
        EventType.TEXT_MESSAGE_START,
        EventType.TEXT_MESSAGE_CONTENT,
        EventType.TEXT_MESSAGE_END,
        EventType.RUN_FINISHED,
    ]
    assert result[1].step_name == "tool:publish_game"
    assert result[2].tool_call_id == "adk-call-1"
    assert result[2].tool_call_name == "publish_game"
    assert json.loads(result[3].delta)["title"] == "Pong"
    assert json.loads(result[5].content) == {"status": "published"}
    assert result[6].step_name == "tool:publish_game"
    assert [op.model_dump() for op in result[7].delta] == [
        {
            "op": "add",
            "path": "/current_game",
            "value": {"title": "Pong", "html_code": "<html></html>"},
        }
    ]


async def test_handles_geap_terminal_runtime_error_frame() -> None:
    events = [
        {
            "code": 429,
            "message": "429 RESOURCE_EXHAUSTED",
            "errorCode": "429",
            "errorMessage": "429 RESOURCE_EXHAUSTED",
        }
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-4")]
    assert [e.type for e in result] == [EventType.RUN_STARTED, EventType.RUN_ERROR]
    assert result[1].code == "429"
    assert "RESOURCE_EXHAUSTED" in result[1].message


async def test_handles_adk_snake_case_error_event() -> None:
    events = [
        {
            "id": "err-1",
            "author": "sgb7000",
            "error_code": "SAFETY",
            "error_message": "Blocked by safety filter",
        }
    ]

    result = [e async for e in translate_adk_stream(_aiter(events), "thread-1", "run-5")]
    assert [e.type for e in result] == [EventType.RUN_STARTED, EventType.RUN_ERROR]
    assert result[1].code == "SAFETY"
    assert result[1].message == "Blocked by safety filter"
