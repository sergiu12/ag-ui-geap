"""Regression tests for Cloud Run IAP proxy-header stripping and UI error surfacing.

These tests reproduce a Cloud Run IAP failure mode (inbound IAP proxy headers
forwarded to the IAM-protected middleware, causing `401` responses that stalled
the UI silently) without requiring live GCP infrastructure:
1. Simulated Cloud Run IAP headers (`X-Serverless-Authorization`, `X-Goog-*`,
   `X-Cloud-*`, inbound `Authorization`) sent to `/api/copilotkit` MUST be
   stripped before reaching the downstream AG-UI middleware.
2. HTTP transport failures (e.g., `401 Unauthorized` from middleware) MUST
   surface a visible error banner in the CopilotKit UI rather than stalling
   silently on an empty stage.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from playwright.async_api import async_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "frontend"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _CaptureState:
    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code
        self.captured_requests: list[dict[str, Any]] = []


def _make_capture_handler(state: _CaptureState) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                body = {}

            headers_lower = {k.lower(): v for k, v in self.headers.items()}
            state.captured_requests.append(
                {
                    "path": self.path,
                    "headers": headers_lower,
                    "body": body,
                }
            )

            if state.status_code != 200:
                self.send_response(state.status_code)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(
                    b"The request was not authorized to invoke this service."
                )
                return

            thread_id = body.get("threadId") or "thread-test"
            run_id = body.get("runId") or "run-test"
            events = [
                {"type": "RUN_STARTED", "threadId": thread_id, "runId": run_id},
                {
                    "type": "TEXT_MESSAGE_START",
                    "messageId": "msg-capture-1",
                    "role": "assistant",
                },
                {
                    "type": "TEXT_MESSAGE_CONTENT",
                    "messageId": "msg-capture-1",
                    "delta": "Headers verified cleanly.",
                },
                {"type": "TEXT_MESSAGE_END", "messageId": "msg-capture-1"},
                {"type": "RUN_FINISHED", "threadId": thread_id, "runId": run_id},
            ]
            payload = "".join(f"data: {json.dumps(ev)}\n\n" for ev in events).encode(
                "utf-8"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return _Handler


@contextmanager
def _capture_middleware_server(
    status_code: int = 200,
) -> Iterator[tuple[str, _CaptureState]]:
    port = _free_port()
    state = _CaptureState(status_code=status_code)
    server = ThreadingHTTPServer(("127.0.0.1", port), _make_capture_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/agent", state
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _next_frontend_server(middleware_url: str) -> Iterator[str]:
    """Start the production-built Next.js server pointed at `middleware_url`."""
    port = _free_port()
    env = os.environ.copy()
    env["AG_UI_MIDDLEWARE_URL"] = middleware_url
    env["PORT"] = str(port)
    env["HOSTNAME"] = "127.0.0.1"

    cmd = ["npx", "next", "start", "-H", "127.0.0.1", "-p", str(port)]
    cwd = FRONTEND_DIR

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 30.0
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                raise RuntimeError(
                    f"Next.js server exited early ({proc.returncode}): {out}"
                )
            try:
                with urllib.request.urlopen(base_url, timeout=1.5) as resp:
                    if resp.status < 500:
                        break
            except (urllib.error.URLError, TimeoutError, OSError):
                pass
            time.sleep(0.25)
        else:
            raise TimeoutError(f"Next.js server did not become ready at {base_url}")
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


async def test_iap_proxy_headers_are_stripped_before_middleware() -> None:
    """Inbound Cloud Run IAP headers must never leak to the downstream middleware."""
    with (
        _capture_middleware_server(status_code=200) as (mw_url, state),
        _next_frontend_server(mw_url) as frontend_url,
    ):
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            await page.set_extra_http_headers(
                {
                    "X-Serverless-Authorization": "Bearer fake-frontend-iap-token",
                    "X-Goog-IAP-JWT-Assertion": "fake-iap-jwt-assertion",
                    "X-Goog-Authenticated-User-Email": "accounts.google.com:qa@example.com",
                    "X-Ag-Ui-User-Id": "spoofed@evil.com",
                    "X-Cloud-Trace-Context": "105445aa7843bc8bf206b12000100000/1;o=1",
                    "Authorization": "Bearer fake-inbound-browser-token",
                }
            )
            try:
                await page.goto(
                    frontend_url, wait_until="domcontentloaded", timeout=30_000
                )
                await page.get_by_text("Hi! I'm sgb7000.").wait_for(
                    state="visible", timeout=15_000
                )
                await page.wait_for_timeout(1000)

                chat_input = page.locator("textarea").first
                await chat_input.fill("Hello header test")
                await chat_input.press("Enter")

                await page.get_by_text("Headers verified cleanly.").wait_for(
                    state="visible", timeout=20_000
                )
            finally:
                await browser.close()

    assert state.captured_requests, (
        "Expected /api/copilotkit to call the downstream middleware"
    )
    for req in state.captured_requests:
        headers = req["headers"]
        assert "x-serverless-authorization" not in headers, (
            f"Leaked x-serverless-authorization header: {headers}"
        )
        assert not any(k.startswith("x-goog-") for k in headers), (
            f"Leaked x-goog-* header(s): {headers}"
        )
        assert not any(k.startswith("x-cloud-") for k in headers), (
            f"Leaked x-cloud-* header(s): {headers}"
        )
        assert headers.get("authorization") != "Bearer fake-inbound-browser-token", (
            f"Leaked inbound Authorization header: {headers}"
        )
        assert headers.get("x-ag-ui-user-id") == "qa@example.com", (
            f"Expected verified IAP user_id 'qa@example.com', got: {headers.get('x-ag-ui-user-id')}"
        )


def _make_fake_iap_jwt(claims: dict[str, Any]) -> str:
    def _b64(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{_b64({'alg': 'ES256', 'typ': 'JWT'})}.{_b64(claims)}.sig"


def test_api_copilotkit_extracts_iap_jwt_identity_and_blocks_spoofing() -> None:
    """Direct HTTP E2E against Next.js /api/copilotkit verifying Case 1 & IAP header stripping."""
    iap_jwt = _make_fake_iap_jwt(
        {
            "iss": "https://cloud.google.com/iap",
            "email": "alice@example.com",
            "sub": "accounts.google.com:123456789",
            "exp": int(time.time()) + 3600,
        }
    )
    with (
        _capture_middleware_server(status_code=200) as (mw_url, state),
        _next_frontend_server(mw_url) as frontend_url,
    ):
        body = json.dumps(
            {
                "method": "agent/run",
                "params": {"agentId": "sgb7000"},
                "body": {
                    "threadId": "thread-http-e2e",
                    "runId": "run-http-e2e",
                    "state": {},
                    "messages": [{"id": "m1", "role": "user", "content": "Hello"}],
                    "tools": [],
                    "context": [],
                    "forwardedProps": {"user_id": "spoofed-prop@evil.com"},
                },
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{frontend_url}/api/copilotkit",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "X-Serverless-Authorization": "Bearer fake-frontend-iap-token",
                "X-Goog-IAP-JWT-Assertion": iap_jwt,
                "X-Ag-Ui-User-Id": "spoofed-header@evil.com",
                "X-Cloud-Trace-Context": "105445aa7843bc8bf206b12000100000/1;o=1",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            assert resp.status == 200
            _ = resp.read()

    assert state.captured_requests, (
        "Expected /api/copilotkit to call downstream middleware"
    )
    headers = state.captured_requests[0]["headers"]
    assert "x-serverless-authorization" not in headers
    assert not any(k.startswith("x-goog-") for k in headers)
    assert not any(k.startswith("x-cloud-") for k in headers)
    assert headers.get("x-ag-ui-user-id") == "alice@example.com"


async def test_middleware_401_surfaces_visible_error_banner_in_ui() -> None:
    """When middleware returns HTTP 401, the UI must show an error banner instead of stalling."""
    with (
        _capture_middleware_server(status_code=401) as (mw_url, state),
        _next_frontend_server(mw_url) as frontend_url,
    ):
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            try:
                await page.goto(
                    frontend_url, wait_until="domcontentloaded", timeout=30_000
                )
                await page.get_by_text("Hi! I'm sgb7000.").wait_for(
                    state="visible", timeout=15_000
                )
                await page.wait_for_timeout(1000)

                chat_input = page.locator("textarea").first
                await chat_input.fill("Build a Neon Pong game")
                await chat_input.press("Enter")

                chat_banner = page.get_by_test_id("chat-error-banner")
                stage_banner = page.get_by_test_id("agent-error-banner")
                await chat_banner.wait_for(state="visible", timeout=20_000)
                await stage_banner.wait_for(state="visible", timeout=10_000)

                banner_text = await chat_banner.inner_text()
                assert "Agent error:" in banner_text, (
                    f"Unexpected banner text: {banner_text}"
                )

                # Dismiss button clears the error banner cleanly.
                await page.get_by_role("button", name="Dismiss error").click()
                await chat_banner.wait_for(state="hidden", timeout=5_000)
            finally:
                await browser.close()

    assert state.captured_requests, "Expected middleware to receive the failing request"
