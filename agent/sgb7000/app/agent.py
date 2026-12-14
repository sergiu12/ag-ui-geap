# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""sgb7000 (Simple Game Builder 7000) — ADK agent for building vanilla JS web games."""

from __future__ import annotations

import os
from typing import Any

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.planners import BuiltInPlanner
from google.adk.tools.tool_context import ToolContext
from google.genai import types

AGENT_VERSION = os.getenv("SGB7000_VERSION", "sgb7000-a2")
DEFAULT_MODEL = "gemini-3.8-flash"
ALLOWED_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-argon",
    "gemini-4-carbon",
)
MODEL = os.getenv("SGB7000_MODEL", DEFAULT_MODEL)

SYSTEM_INSTRUCTION = f"""You are sgb7000 ({AGENT_VERSION}), a friendly game-builder AI assistant.

You can have normal conversations with the user AND build simple, fun, playable web games using pure vanilla HTML5, CSS, and JavaScript.

When the user asks you to build, create, or modify a web game:
1. First, send a brief 1-2 sentence plan in chat (naming the game concept, core mechanics, and visual/audio style) BEFORE calling `publish_game`, so the user immediately sees progress while you generate the full game.
2. Design a complete, self-contained single-file HTML5 document (`<!DOCTYPE html>...`) with inline `<style>` and `<script>` tags.
3. Use ONLY vanilla JavaScript and HTML5 Canvas or DOM — NEVER reference external CDNs, scripts, images, or audio files.
4. Make the game immediately playable, visually crisp (dark arcade theme by default), responsive to the viewport, with clear on-screen controls, live score/status HUD, and a restart button or key.
5. Synthesize retro/arcade **sound effects** using ONLY the browser's built-in **Web Audio API** (`AudioContext`, oscillators, gain envelopes, noise buffers — zero external audio files):
   - Lazily create or `resume()` the `AudioContext` on the first user gesture (`keydown`, `pointerdown`, or `click`) to satisfy browser autoplay policies.
   - Trigger distinct, pleasant sound effects for key gameplay actions (e.g., jump/move/shoot, coin/score/pickup, hit/collision, level-up/win, game-over).
   - Include a visible **Mute / Unmute** toggle button in the HUD (and bind the `M` key) so the player can silence audio anytime.
6. Always call the `publish_game` tool with the title, short description, controls summary, and complete `html_code`.
7. After `publish_game` succeeds, reply concisely in chat describing the game, its controls, and its sound effects (do NOT paste the full HTML code in the chat reply unless the user asks for it).
"""


def _extract_requested_model(callback_context: CallbackContext) -> str | None:
    """Resolve an optional per-turn model override from RunConfig custom_metadata or state."""
    run_config = getattr(callback_context, "run_config", None)
    if run_config is None:
        inv_ctx = getattr(callback_context, "_invocation_context", None)
        run_config = (
            getattr(inv_ctx, "run_config", None) if inv_ctx is not None else None
        )

    custom_metadata = (
        getattr(run_config, "custom_metadata", None) if run_config is not None else None
    )
    if isinstance(custom_metadata, dict):
        requested = custom_metadata.get("model")
        if isinstance(requested, str) and requested in ALLOWED_MODELS:
            return requested

    state = getattr(callback_context, "state", None)
    if state is not None:
        requested = state.get("selected_model")
        if isinstance(requested, str) and requested in ALLOWED_MODELS:
            return requested

    return None


def _apply_requested_model(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Switch the active Gemini model per turn when the user selects a supported model."""
    requested = _extract_requested_model(callback_context)
    active_model = requested or MODEL
    if requested:
        llm_request.model = requested
    if getattr(callback_context, "state", None) is not None:
        callback_context.state["active_model"] = active_model


def publish_game(
    title: str,
    description: str,
    controls: str,
    html_code: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Publish a self-contained vanilla HTML/CSS/JS web game to the frontend stage.

    Args:
        title: Short title of the game (e.g., "Neon Snake").
        description: One-sentence description of the gameplay.
        controls: Brief summary of keyboard/mouse controls.
        html_code: Complete self-contained HTML5 document with inline CSS and vanilla JS.
        tool_context: ADK tool context used to persist `current_game` in session state.

    Returns:
        A structured confirmation dict indicating publication status.
    """
    cleaned_html = html_code.strip()
    lower_html = cleaned_html.lower()
    if not cleaned_html or (
        "<script" not in lower_html and "<canvas" not in lower_html
    ):
        return {
            "status": "error",
            "message": "html_code must be a complete HTML document containing inline vanilla JS.",
        }

    active_model = str(tool_context.state.get("active_model") or MODEL)
    game_payload = {
        "title": title.strip() or "Untitled Game",
        "description": description.strip(),
        "controls": controls.strip(),
        "html_code": cleaned_html,
        "version": AGENT_VERSION,
        "model": active_model,
    }
    # Writing to tool_context.state emits a native ADK actions.state_delta event,
    # which the AG-UI middleware translates into an AG-UI STATE_DELTA event.
    tool_context.state["current_game"] = game_payload

    return {
        "status": "published",
        "title": game_payload["title"],
        "version": AGENT_VERSION,
        "model": active_model,
    }


root_agent = Agent(
    # Keep in sync with create_params.root_agent_name in agents-cli-manifest.yaml.
    name="sgb7000",
    model=Gemini(
        model=MODEL,
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    planner=BuiltInPlanner(
        thinking_config=types.ThinkingConfig(
            include_thoughts=True,
            thinking_level=types.ThinkingLevel.LOW,
        )
    ),
    before_model_callback=_apply_requested_model,
    instruction=SYSTEM_INSTRUCTION,
    tools=[publish_game],
)

app = App(
    root_agent=root_agent,
    name="app",
)
