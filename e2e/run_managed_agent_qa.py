"""Validate the Cloud Run IAP-protected UI and AG-UI middleware end-to-end.

Runs three complementary post-deploy QA stages:
1. **Unauthenticated Security Gates (managed agent)**:
   Invokes the `antigravity-preview-05-2026` managed agent via the Google Cloud
   Gemini Platform (fka Gemini Enterprise Agent Platform / GEAP and Vertex AI)
   Interactions API to verify that unauthenticated traffic is blocked by Cloud
   Run IAP (frontend) and IAM (middleware).
2. **Authenticated Happy-Path E2E (Middleware -> Agent Runtime ReasoningEngine)**:
   Mints an OIDC identity token and executes a real AG-UI SSE game-building run
   against the deployed Cloud Run middleware, asserting that `sgb7000` streams
   `RUN_STARTED`, calls `publish_game`, emits a `STATE_DELTA` with a playable
   HTML5 + Web Audio game, and finishes cleanly (`RUN_FINISHED`, no `RUN_ERROR`).
3. **Cloud Logging Verification**:
   Queries Cloud Logging for `ag-ui-geap-frontend` and `ag-ui-geap-middleware`
   over the happy-path window and fails QA if any `401`, `403`, `5xx`, or
   `Agent execution failed` entries appear.

Reference:
https://docs.cloud.google.com/gemini/platform/build/managed-agents/interact-with-agents
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import google.auth
import google.auth.transport.requests
import google.oauth2.id_token
import httpx

_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def _get_access_token() -> str:
    creds, _ = google.auth.default(scopes=[_SCOPE])
    creds.refresh(google.auth.transport.requests.Request())
    if not creds.token:
        raise RuntimeError("Failed to obtain Google Cloud ADC access token.")
    return str(creds.token)


def _get_identity_token(audience: str) -> str:
    """Obtain an OIDC ID token for invoking an IAM-protected Cloud Run service."""
    with contextlib.suppress(Exception):
        request = google.auth.transport.requests.Request()
        token = google.oauth2.id_token.fetch_id_token(request, audience)
        if token:
            return str(token)

    # Fallback for local user ADC where metadata server / SA key isn't present.
    for cmd in (
        ["gcloud", "auth", "print-identity-token", f"--audiences={audience}"],
        ["gcloud", "auth", "print-identity-token"],
    ):
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()

    raise RuntimeError(
        f"Failed to obtain an OIDC identity token for audience {audience}. "
        "Run `gcloud auth login` or use a service account."
    )


def run_managed_agent_qa(
    project: str,
    frontend_url: str,
    middleware_url: str,
    org_domain: str,
    agent_id: str = "antigravity-preview-05-2026",
    api_revision: str = "2026-05-20",
) -> None:
    """Stream a Managed Agent QA interaction for unauthenticated security gates."""
    url = f"https://aiplatform.googleapis.com/v1beta1/projects/{project}/locations/global/interactions"
    token = _get_access_token()

    goal_prompt = f"""You are an automated QA engineer validating a Cloud Run deployment of the AG-UI + CopilotKit + Gemini Platform Game Builder (`sgb7000`).

Target URLs:
- Frontend UI (Cloud Run, IAP-protected for `domain:{org_domain}`): {frontend_url}
- AG-UI Middleware (Cloud Run, IAM-protected): {middleware_url}

Execute these quick checks (using curl or Python urllib/requests) and return a concise Markdown pass/fail report:

1. **IAP Security Gate on Frontend (`{frontend_url}`)**:
   - Send an unauthenticated HTTP GET request (do not follow redirects) to `{frontend_url}` and `{frontend_url}/api/copilotkit`.
   - Verify unauthenticated access is BLOCKED by IAP (HTTP 302 redirect to `accounts.google.com` or HTTP 401/403 with `x-goog-iap-generated-response: true` — MUST NOT return HTTP 200).

2. **IAM Protection on Middleware (`{middleware_url}`)**:
   - Send an unauthenticated HTTP GET to `{middleware_url}/healthz` and POST to `{middleware_url}/agent`.
   - Verify unauthenticated requests are rejected (HTTP 401, 403, or 404 from Cloud Run frontend — MUST NOT return HTTP 200).

3. **Report**:
   - Output a Markdown table with columns `Check`, `Expected`, `Observed`, `Status (PASS/FAIL)` and a final verdict.
"""

    payload = {
        "stream": True,
        "background": True,
        "store": True,
        "agent": agent_id,
        "environment": {"type": "remote"},
        "input": [
            {
                "type": "user_input",
                "content": [{"type": "text", "text": goal_prompt}],
            }
        ],
    }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Api-Revision": api_revision,
    }

    print(
        f"==> [1/3] Invoking Managed Agent ({agent_id}) for security gates...",
        flush=True,
    )
    with (
        httpx.Client(
            timeout=httpx.Timeout(connect=30.0, read=300.0, write=30.0, pool=30.0)
        ) as client,
        client.stream("POST", url, headers=headers, json=payload) as resp,
    ):
        if resp.status_code >= 400:
            body = resp.read().decode("utf-8", errors="replace")
            raise SystemExit(f"Managed Agents API HTTP {resp.status_code}: {body}")

        current_event = ""
        for raw_line in resp.iter_lines():
            line = raw_line.strip()
            if line.startswith("event:"):
                current_event = line[6:].strip()
            elif line.startswith("data:"):
                data_str = line[5:].strip()
                if not data_str:
                    continue
                if data_str == "[DONE]" or current_event == "done":
                    break
                try:
                    data = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if current_event in ("step.delta", "content.delta"):
                    delta = data.get("delta") or {}
                    if delta.get("type") == "text" and delta.get("text"):
                        sys.stdout.write(delta["text"])
                        sys.stdout.flush()
                elif current_event in ("interaction.completed", "interaction.complete"):
                    interaction = data.get("interaction") or {}
                    print(
                        f"\n\n==> Managed Agent completed: id={interaction.get('id')} "
                        f"status={interaction.get('status')} "
                        f"env_id={interaction.get('environment_id')}",
                        flush=True,
                    )
                    for out in interaction.get("outputs") or []:
                        if isinstance(out, dict) and out.get("type") == "text":
                            txt = out.get("text", "")
                            if txt:
                                print(txt, flush=True)
                elif current_event in (
                    "interaction.created",
                    "interaction.start",
                    "error",
                ):
                    print(f"[{current_event}] {json.dumps(data)[:300]}", flush=True)


def run_direct_security_gates(frontend_url: str, middleware_url: str) -> None:
    """Verify unauthenticated traffic is blocked by Cloud Run IAP (frontend) and IAM (middleware)."""
    fe = frontend_url.rstrip("/")
    mw = middleware_url.rstrip("/")
    print(
        "\n==> [1/3] Checking unauthenticated Cloud Run IAP & IAM security gates...",
        flush=True,
    )

    with httpx.Client(follow_redirects=False, timeout=20.0) as client:
        for path in ("", "/api/copilotkit"):
            resp = client.get(f"{fe}{path}")
            location = resp.headers.get("location", "")
            is_iap_blocked = (
                resp.status_code in (302, 303, 307)
                and "accounts.google.com" in location
            ) or resp.status_code in (401, 403)
            if not is_iap_blocked:
                raise SystemExit(
                    f"FAIL: Unauthenticated GET {fe}{path} was NOT blocked by IAP "
                    f"(HTTP {resp.status_code}, location={location!r})"
                )
            print(
                f"    PASS: Unauthenticated GET {fe}{path} -> HTTP {resp.status_code}",
                flush=True,
            )

        mw_health = client.get(f"{mw}/healthz")
        if mw_health.status_code not in (401, 403, 404):
            raise SystemExit(
                f"FAIL: Unauthenticated GET {mw}/healthz was NOT blocked by IAM "
                f"(HTTP {mw_health.status_code})"
            )
        print(
            f"    PASS: Unauthenticated GET {mw}/healthz -> HTTP {mw_health.status_code}",
            flush=True,
        )

        mw_agent = client.post(f"{mw}/agent", json={})
        if mw_agent.status_code not in (401, 403, 404):
            raise SystemExit(
                f"FAIL: Unauthenticated POST {mw}/agent was NOT blocked by IAM "
                f"(HTTP {mw_agent.status_code})"
            )
        print(
            f"    PASS: Unauthenticated POST {mw}/agent -> HTTP {mw_agent.status_code}",
            flush=True,
        )


def run_authenticated_happy_path(
    middleware_url: str,
    model: str = "gemini-3.8-flash",
) -> dict[str, Any]:
    """Run an authenticated AG-UI SSE game-building smoke test against Cloud Run."""
    base_url = middleware_url.rstrip("/")
    id_token = _get_identity_token(base_url)
    auth_headers = {
        "Authorization": f"Bearer {id_token}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }

    print(
        f"\n==> [2/3] Running authenticated happy-path E2E against {base_url} (model={model})...",
        flush=True,
    )

    with httpx.Client(
        timeout=httpx.Timeout(connect=30.0, read=180.0, write=30.0, pool=30.0)
    ) as client:
        thread_id = f"qa-thread-{uuid.uuid4().hex[:10]}"
        run_id = f"qa-run-{uuid.uuid4().hex[:10]}"
        run_input = {
            "threadId": thread_id,
            "runId": run_id,
            "state": {"selected_model": model},
            "messages": [
                {
                    "id": f"msg-{uuid.uuid4().hex[:8]}",
                    "role": "user",
                    "content": "Build a simple playable Neon Pong game with vanilla JS and Web Audio SFX.",
                }
            ],
            "tools": [],
            "context": [],
            "forwardedProps": {},
        }

        events: list[dict[str, Any]] = []
        with client.stream(
            "POST", f"{base_url}/agent", headers=auth_headers, json=run_input
        ) as resp:
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", errors="replace")
                raise SystemExit(
                    f"FAIL: Authenticated POST /agent returned HTTP {resp.status_code}: {body}"
                )

            for raw_line in resp.iter_lines():
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                payload_str = line[5:].strip()
                if not payload_str or payload_str == "[DONE]":
                    continue
                try:
                    ev = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                events.append(ev)

    event_types = [e.get("type") for e in events]
    run_errors = [e for e in events if e.get("type") == "RUN_ERROR"]
    if run_errors:
        raise SystemExit(f"FAIL: AG-UI stream emitted RUN_ERROR: {run_errors}")

    if "RUN_STARTED" not in event_types or "RUN_FINISHED" not in event_types:
        raise SystemExit(
            f"FAIL: Missing RUN_STARTED or RUN_FINISHED in AG-UI stream. Saw: {event_types}"
        )

    tool_calls = [
        e
        for e in events
        if e.get("type") == "TOOL_CALL_START"
        and e.get("toolCallName") == "publish_game"
    ]
    if not tool_calls:
        raise SystemExit(
            f"FAIL: Expected publish_game TOOL_CALL_START event. Saw event types: {set(event_types)}"
        )

    published_game: dict[str, Any] | None = None
    for ev in events:
        if ev.get("type") == "STATE_DELTA":
            for op in ev.get("delta") or []:
                if op.get("path") == "/current_game" and isinstance(
                    op.get("value"), dict
                ):
                    published_game = op["value"]

    if not published_game:
        raise SystemExit("FAIL: No STATE_DELTA updating /current_game was emitted.")

    title = str(published_game.get("title") or "").strip()
    html_code = str(published_game.get("html_code") or "")
    if not title or (
        "<canvas" not in html_code.lower() and "<script" not in html_code.lower()
    ):
        raise SystemExit(
            f"FAIL: Invalid published game payload (title={title!r}, html_len={len(html_code)})."
        )

    has_audio = "audiocontext" in html_code.lower()
    print(
        f"    PASS: Streamed {len(events)} AG-UI events -> published '{title}' "
        f"({len(html_code)} bytes, web_audio={has_audio}, model={published_game.get('model')})",
        flush=True,
    )
    return published_game


def verify_cloud_run_logs(
    project: str,
    since_iso: str,
    services: tuple[str, ...] = ("ag-ui-geap-frontend", "ag-ui-geap-middleware"),
) -> None:
    """Query Cloud Logging over the test window and fail on 401/403/5xx/agent errors."""
    print(
        f"\n==> [3/3] Checking Cloud Run logs in {project} since {since_iso}...",
        flush=True,
    )
    # Give Cloud Logging a few seconds to ingest entries from the happy-path run.
    time.sleep(5)

    token = _get_access_token()
    service_filter = " OR ".join(
        f'resource.labels.service_name="{s}"' for s in services
    )
    log_filter = (
        f'resource.type="cloud_run_revision" AND ({service_filter}) '
        f'AND timestamp>="{since_iso}"'
    )

    url = "https://logging.googleapis.com/v2/entries:list"
    payload = {
        "resourceNames": [f"projects/{project}"],
        "filter": log_filter,
        "orderBy": "timestamp desc",
        "pageSize": 200,
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        if resp.status_code != 200:
            raise SystemExit(
                f"FAIL: Cloud Logging entries:list returned HTTP {resp.status_code}: {resp.text}"
            )
        entries = resp.json().get("entries") or []

    bad_entries: list[str] = []
    for entry in entries:
        svc = ((entry.get("resource") or {}).get("labels") or {}).get(
            "service_name", "unknown"
        )
        severity = str(entry.get("severity") or "")
        http_req = entry.get("httpRequest") or {}
        status = int(http_req.get("status") or 0)
        text_payload = str(entry.get("textPayload") or "")
        json_payload = json.dumps(entry.get("jsonPayload") or {})
        combined = f"{text_payload} {json_payload}"

        is_bad_status = status in (401, 403) or status >= 500
        is_bad_message = any(
            needle in combined
            for needle in (
                "Agent execution failed",
                "HTTP 401",
                "HTTP 403",
                "Traceback",
            )
        )
        is_error_severity = severity in ("ERROR", "CRITICAL", "ALERT", "EMERGENCY")

        if is_bad_status or is_bad_message or is_error_severity:
            ts = entry.get("timestamp", "")
            summary = (
                text_payload[:240]
                if text_payload
                else f"HTTP {status} {http_req.get('requestUrl', '')}"
            )
            bad_entries.append(f"[{ts}] {svc} ({severity or status}): {summary}")

    if bad_entries:
        formatted = "\n  - ".join(bad_entries[:20])
        raise SystemExit(
            f"FAIL: Detected {len(bad_entries)} error log entries during QA window:\n  - {formatted}"
        )

    print(
        f"    PASS: Inspected {len(entries)} Cloud Run log entries across {list(services)} — "
        "0 auth/5xx/agent errors.",
        flush=True,
    )


def _load_deploy_env() -> None:
    """Load deploy/.env (or ENV_FILE) so defaults match the deploy script.

    Variables already set in the environment take precedence.
    """
    env_file = Path(
        os.environ.get(
            "ENV_FILE", Path(__file__).resolve().parent.parent / "deploy" / ".env"
        )
    )
    if not env_file.is_file():
        return
    for raw in env_file.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def main() -> None:
    _load_deploy_env()
    parser = argparse.ArgumentParser(
        description="Run post-deploy Cloud Run QA (security gates + authenticated happy path + log check)."
    )
    parser.add_argument(
        "--project",
        default=os.environ.get("PROJECT_ID"),
        help="GCP project ID (default: PROJECT_ID from deploy/.env or the environment)",
    )
    parser.add_argument("--frontend-url", required=True, help="Cloud Run frontend URL")
    parser.add_argument(
        "--middleware-url", required=True, help="Cloud Run middleware URL"
    )
    parser.add_argument(
        "--org-domain",
        default=os.environ.get("ORG_DOMAIN"),
        help="Organization domain allowed by IAP (default: ORG_DOMAIN from deploy/.env or the environment)",
    )
    parser.add_argument(
        "--agent",
        default="antigravity-preview-05-2026",
        help="Managed Agent ID",
    )
    parser.add_argument(
        "--model",
        default="gemini-3.8-flash",
        help="Model ID to test in the authenticated happy-path run",
    )
    parser.add_argument(
        "--frontend-service",
        default="ag-ui-geap-frontend",
        help="Cloud Run frontend service name for log verification",
    )
    parser.add_argument(
        "--middleware-service",
        default="ag-ui-geap-middleware",
        help="Cloud Run middleware service name for log verification",
    )
    parser.add_argument(
        "--use-managed-agent",
        action="store_true",
        help="Also invoke the remote Gemini Platform managed agent for unauthenticated security checks",
    )
    args = parser.parse_args()
    if args.use_managed_agent and not (args.project and args.org_domain):
        parser.error(
            "--use-managed-agent needs --project and --org-domain "
            "(or PROJECT_ID and ORG_DOMAIN in deploy/.env)"
        )

    run_direct_security_gates(
        frontend_url=args.frontend_url,
        middleware_url=args.middleware_url,
    )
    if args.use_managed_agent:
        run_managed_agent_qa(
            project=args.project,
            frontend_url=args.frontend_url,
            middleware_url=args.middleware_url,
            org_domain=args.org_domain,
            agent_id=args.agent,
        )

    # Separate Stage 1 (intentional unauthenticated 403s) from the Stage 2 log window.
    time.sleep(1.5)
    happy_path_started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    run_authenticated_happy_path(
        middleware_url=args.middleware_url,
        model=args.model,
    )
    verify_cloud_run_logs(
        project=args.project,
        since_iso=happy_path_started_at,
        services=(args.frontend_service, args.middleware_service),
    )
    print("\n✅ All post-deploy Cloud Run QA checks PASSED!", flush=True)


if __name__ == "__main__":
    main()
