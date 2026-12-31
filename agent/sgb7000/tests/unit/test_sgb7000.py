"""Unit tests for the sgb7000 ADK agent and publish_game tool."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent import (
    AGENT_VERSION,
    ALLOWED_MODELS,
    _apply_requested_model,
    publish_game,
    root_agent,
)


@dataclass
class _FakeToolContext:
    state: dict[str, Any] = field(default_factory=dict)


@dataclass
class _FakeRunConfig:
    custom_metadata: dict[str, Any] | None = None


@dataclass
class _FakeCallbackContext:
    state: dict[str, Any] = field(default_factory=dict)
    run_config: _FakeRunConfig | None = None


@dataclass
class _FakeLlmRequest:
    model: str = "gemini-3.8-flash"


def test_root_agent_identity_and_thinking() -> None:
    assert root_agent.name == "sgb7000"
    assert AGENT_VERSION.startswith("sgb7000")
    assert root_agent.planner is not None
    assert "gemini-3.8-flash" in ALLOWED_MODELS
    assert "gemini-4-neon" in ALLOWED_MODELS
    assert "gemini-4-carbon" in ALLOWED_MODELS
    assert "gemini-4-hydrogen" in ALLOWED_MODELS
    assert "gemini-4-argon" not in ALLOWED_MODELS


def test_apply_requested_model_overrides_valid_model_and_ignores_invalid() -> None:
    ctx = _FakeCallbackContext(
        run_config=_FakeRunConfig(custom_metadata={"model": "gemini-4-neon"})
    )
    req = _FakeLlmRequest()
    _apply_requested_model(ctx, req)  # type: ignore[arg-type]
    assert req.model == "gemini-4-neon"
    assert ctx.state["active_model"] == "gemini-4-neon"

    bad_ctx = _FakeCallbackContext(
        run_config=_FakeRunConfig(custom_metadata={"model": "unknown-model"})
    )
    bad_req = _FakeLlmRequest(model="gemini-3.8-flash")
    _apply_requested_model(bad_ctx, bad_req)  # type: ignore[arg-type]
    assert bad_req.model == "gemini-3.8-flash"


def test_publish_game_updates_session_state() -> None:
    ctx = _FakeToolContext()
    html = "<!DOCTYPE html><html><body><canvas id='g'></canvas><script>console.log(1)</script></body></html>"

    result = publish_game(
        title="Arcade Pong",
        description="Classic paddle game",
        controls="Arrow Up / Down",
        html_code=html,
        tool_context=ctx,  # type: ignore[arg-type]
    )

    assert result["status"] == "published"
    assert result["title"] == "Arcade Pong"
    assert ctx.state["current_game"]["title"] == "Arcade Pong"
    assert ctx.state["current_game"]["html_code"] == html
    assert ctx.state["current_game"]["version"] == AGENT_VERSION


def test_publish_game_rejects_empty_or_non_js_html() -> None:
    ctx = _FakeToolContext()
    result = publish_game(
        title="Broken",
        description="No JS",
        controls="None",
        html_code="<div>just text</div>",
        tool_context=ctx,  # type: ignore[arg-type]
    )

    assert result["status"] == "error"
    assert "current_game" not in ctx.state
