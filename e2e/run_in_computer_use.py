"""Run the Playwright E2E suite inside an Agent Runtime Computer Use sandbox over CDP.

Agent Runtime is part of Google Cloud Gemini Platform (fka Gemini Enterprise
Agent Platform / GEAP and Vertex AI).

Reference:
https://docs.cloud.google.com/gemini/platform/scale/sandbox/computer-use
"""

from __future__ import annotations

import argparse
import asyncio
import logging

import agentplatform
from playwright.async_api import async_playwright

from test_game_builder_e2e import run_game_builder_assertions

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def _run(
    project: str,
    location: str,
    agent_engine_name: str,
    service_account_email: str,
    target_url: str,
) -> None:
    client = agentplatform.Client(project=project, location=location)
    logger.info(
        "Creating Gemini Platform Computer Use sandbox in %s/%s...", project, location
    )
    operation = client.agent_engines.sandboxes.create(
        name=agent_engine_name,
        spec={"computer_use_environment": {}},
    )
    sandbox = operation.response
    logger.info("Sandbox ready: %s", sandbox.name)

    try:
        ws_url, ws_headers = client.agent_engines.sandboxes.generate_browser_ws_headers(
            sandbox_environment=sandbox,
            service_account_email=service_account_email,
        )
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(
                endpoint_url=ws_url,
                headers=ws_headers,
            )
            try:
                context = (
                    browser.contexts[0]
                    if browser.contexts
                    else await browser.new_context()
                )
                page = context.pages[0] if context.pages else await context.new_page()
                screenshot = await run_game_builder_assertions(page, target_url)
                logger.info(
                    "Computer Use E2E passed! Screenshot saved to %s", screenshot
                )
            finally:
                await browser.close()
    finally:
        logger.info("Cleaning up sandbox %s...", sandbox.name)
        client.agent_engines.sandboxes.delete(name=sandbox.name)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Playwright E2E tests inside a Gemini Platform Computer Use sandbox over CDP."
    )
    parser.add_argument(
        "--project", required=True, help="GCP project ID (e.g., your-gcp-project)"
    )
    parser.add_argument("--location", default="us-central1", help="GCP region")
    parser.add_argument(
        "--agent-engine-name",
        required=True,
        help="Full ReasoningEngine resource name hosting the sandbox",
    )
    parser.add_argument(
        "--service-account",
        required=True,
        help="Service account email used to sign browser CDP headers",
    )
    parser.add_argument(
        "--target-url",
        required=True,
        help="Public HTTPS URL of the deployed CopilotKit frontend",
    )
    args = parser.parse_args()
    asyncio.run(
        _run(
            project=args.project,
            location=args.location,
            agent_engine_name=args.agent_engine_name,
            service_account_email=args.service_account,
            target_url=args.target_url,
        )
    )


if __name__ == "__main__":
    main()
