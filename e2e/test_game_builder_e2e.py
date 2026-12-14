"""Automated Playwright E2E tests for the CopilotKit <-> AG-UI <-> Agent Runtime stack.

Can run against:
1. A local headless Chromium browser (default), or
2. A remote Computer Use sandbox on Google Cloud Gemini Platform (fka Gemini
   Enterprise Agent Platform / GEAP and Vertex AI) over CDP
   when `CDP_WS_URL` (and optional `CDP_WS_HEADERS_JSON`) are provided.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from playwright.async_api import Page, async_playwright

FRONTEND_URL = os.getenv("E2E_FRONTEND_URL", "http://127.0.0.1:3000")
SCREENSHOT_DIR = Path(os.getenv("E2E_SCREENSHOT_DIR", "screenshots"))


async def run_game_builder_assertions(page: Page, target_url: str) -> Path:
    """Drive the CopilotKit chat UI and assert that sgb7000 renders a playable game."""
    page_errors: list[str] = []
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))

    await page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)

    # Wait for initial empty game stage and CopilotKit greeting (hydrated & connected).
    await page.get_by_test_id("empty-game-stage").wait_for(
        state="visible", timeout=15_000
    )
    await page.get_by_text("Hi! I'm sgb7000.").wait_for(state="visible", timeout=15_000)

    # Wait briefly for CopilotKit runtime info handshake to settle before interacting.
    await page.wait_for_timeout(1500)

    # Select a Gemini 4 model via the Model Selector dropdown.
    model_select = page.get_by_test_id("model-selector")
    await model_select.wait_for(state="visible", timeout=10_000)
    await model_select.select_option("gemini-4-neon")

    # Locate the CopilotKit chat input and send a game-building request.
    chat_input = page.locator("textarea").first
    await chat_input.wait_for(state="visible", timeout=15_000)
    await chat_input.fill("Build a Neon Pong game with vanilla JS")
    await chat_input.press("Enter")

    # Wait for the published game iframe to mount via AG-UI STATE_DELTA -> useAgent.
    game_iframe = page.get_by_test_id("game-iframe")
    await game_iframe.wait_for(state="visible", timeout=45_000)

    # Assert title, model badge, reasoning block, and publish_game action card appeared.
    game_title = await page.get_by_test_id("game-title").inner_text()
    assert game_title.strip(), "Expected a non-empty game title"

    model_badge = await page.get_by_test_id("game-model-badge").inner_text()
    assert "gemini-4-neon" in model_badge, (
        f"Expected gemini-4-neon badge, got {model_badge}"
    )

    await page.get_by_test_id("publish-game-card").wait_for(
        state="visible", timeout=10_000
    )
    await page.get_by_text("Thought for").first.wait_for(
        state="visible", timeout=10_000
    )

    # Assert the sandboxed iframe rendered a playable <canvas>/<script> with Web Audio API SFX.
    srcdoc = await game_iframe.get_attribute("srcdoc")
    assert srcdoc and ("<canvas" in srcdoc.lower() or "<script" in srcdoc.lower())
    assert "audiocontext" in srcdoc.lower(), (
        "Expected Web Audio API sound effects in game HTML"
    )

    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    screenshot_path = SCREENSHOT_DIR / "game-builder-e2e.png"
    await page.screenshot(path=str(screenshot_path), full_page=True)

    assert not page_errors, f"Uncaught page errors during E2E run: {page_errors}"
    return screenshot_path


async def test_game_builder_end_to_end() -> None:
    """Run the full CopilotKit -> AG-UI middleware -> Game Stage E2E flow."""
    cdp_ws_url = os.getenv("CDP_WS_URL")
    cdp_headers_raw = os.getenv("CDP_WS_HEADERS_JSON")
    cdp_headers = json.loads(cdp_headers_raw) if cdp_headers_raw else None

    async with async_playwright() as p:
        if cdp_ws_url:
            browser = await p.chromium.connect_over_cdp(
                endpoint_url=cdp_ws_url,
                headers=cdp_headers,
            )
            context = (
                browser.contexts[0] if browser.contexts else await browser.new_context()
            )
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await run_game_builder_assertions(page, FRONTEND_URL)
            finally:
                await browser.close()
        else:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            try:
                await run_game_builder_assertions(page, FRONTEND_URL)
            finally:
                await browser.close()
