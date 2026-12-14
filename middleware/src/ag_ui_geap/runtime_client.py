"""Upstream clients for Gemini Enterprise Agent Platform (GEAP) Agent Runtime."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any, Protocol

import google.auth
import google.auth.transport.requests
import httpx

logger = logging.getLogger(__name__)

_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class AgentRuntimeError(RuntimeError):
    """Raised when GEAP Agent Runtime returns a non-2xx HTTP error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AgentRuntimeClient(Protocol):
    """Minimal contract required by the AG-UI middleware to talk to an AdkApp runtime."""

    async def create_session(self, user_id: str) -> str:
        """Create a new managed ADK session and return its session_id."""
        ...

    def stream_query(
        self,
        user_id: str,
        session_id: str,
        message: str | dict[str, Any],
        model: str | None = None,
        state_delta: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream structured ADK event dicts from `async_stream_query`."""
        ...


class GeapRuntimeClient:
    """Async REST/SSE client for a standard AdkApp deployed on GEAP Agent Runtime."""

    def __init__(
        self,
        resource_name: str,
        location: str,
        timeout_seconds: float = 900.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._resource_name = resource_name.lstrip("/")
        self._location = location
        self._base_url = f"https://{location}-aiplatform.googleapis.com/v1/{self._resource_name}"
        self._timeout = httpx.Timeout(
            connect=30.0,
            read=timeout_seconds,
            write=30.0,
            pool=30.0,
        )
        self._http_client = http_client
        self._credentials: Any | None = None
        self._auth_lock = asyncio.Lock()

    async def _get_access_token(self) -> str:
        """Acquire or refresh a Google Cloud OAuth2 bearer token via ADC."""
        async with self._auth_lock:
            if self._credentials is None:
                self._credentials, _ = await asyncio.to_thread(
                    google.auth.default,
                    scopes=[_CLOUD_PLATFORM_SCOPE],
                )
            creds = self._credentials
            assert creds is not None
            if not creds.valid or creds.expired:
                auth_req = google.auth.transport.requests.Request()
                await asyncio.to_thread(creds.refresh, auth_req)
            token: str | None = creds.token
            if not token:
                raise AgentRuntimeError("Failed to obtain Google Cloud access token from ADC.")
            return token

    async def _headers(self) -> dict[str, str]:
        token = await self._get_access_token()
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        }

    async def create_session(self, user_id: str) -> str:
        """Call `:query` with `async_create_session` and return the ADK session ID."""
        payload = {
            "class_method": "async_create_session",
            "input": {"user_id": user_id},
        }
        url = f"{self._base_url}:query"
        headers = await self._headers()

        if self._http_client is not None:
            response = await self._http_client.post(url, headers=headers, json=payload)
        else:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(url, headers=headers, json=payload)

        if response.status_code >= 400:
            raise AgentRuntimeError(
                f"GEAP create_session failed ({response.status_code}): {response.text}",
                status_code=response.status_code,
            )

        data = response.json()
        output = data.get("output", data)
        session_id = output.get("id") if isinstance(output, dict) else None
        if not session_id:
            raise AgentRuntimeError(f"Unexpected create_session response: {data}")
        return str(session_id)

    async def stream_query(
        self,
        user_id: str,
        session_id: str,
        message: str | dict[str, Any],
        model: str | None = None,
        state_delta: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Call `:streamQuery?alt=sse` with `async_stream_query` and yield JSON event dicts."""
        run_config: dict[str, Any] = {"streaming_mode": "sse"}
        custom_metadata: dict[str, Any] = {}
        if model:
            custom_metadata["model"] = model
        if state_delta:
            custom_metadata["state_delta"] = state_delta
        if custom_metadata:
            run_config["custom_metadata"] = custom_metadata
        payload = {
            "class_method": "async_stream_query",
            "input": {
                "user_id": user_id,
                "session_id": session_id,
                "message": message,
                "run_config": run_config,
            },
        }
        url = f"{self._base_url}:streamQuery?alt=sse"
        headers = await self._headers()

        if self._http_client is not None:
            async with self._http_client.stream("POST", url, headers=headers, json=payload) as resp:
                async for event in self._parse_sse_response(resp):
                    yield event
        else:
            async with (
                httpx.AsyncClient(timeout=self._timeout) as client,
                client.stream("POST", url, headers=headers, json=payload) as resp,
            ):
                async for event in self._parse_sse_response(resp):
                    yield event

    async def _parse_sse_response(self, response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
        if response.status_code >= 400:
            body = (await response.aread()).decode("utf-8", errors="replace")
            raise AgentRuntimeError(
                f"GEAP streamQuery failed ({response.status_code}): {body}",
                status_code=response.status_code,
            )

        data_lines: list[str] = []
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line:
                if data_lines:
                    chunk = "\n".join(data_lines)
                    data_lines.clear()
                    parsed = self._decode_json_chunk(chunk)
                    if parsed is not None:
                        yield parsed
                continue

            if line.startswith(":"):
                continue

            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line.startswith("{"):
                # Fallback for newline-delimited JSON streams.
                parsed = self._decode_json_chunk(line)
                if parsed is not None:
                    yield parsed

        if data_lines:
            parsed = self._decode_json_chunk("\n".join(data_lines))
            if parsed is not None:
                yield parsed

    @staticmethod
    def _decode_json_chunk(chunk: str) -> dict[str, Any] | None:
        if not chunk or chunk == "[DONE]":
            return None
        try:
            obj = json.loads(chunk)
        except json.JSONDecodeError:
            logger.warning("Skipping non-JSON SSE chunk from GEAP: %s", chunk[:200])
            return None
        return obj if isinstance(obj, dict) else None


_MOCK_PONG_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Neon Paddle Pong</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: #090d16;
      color: #e2e8f0;
      font-family: system-ui, -apple-system, sans-serif;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      height: 100vh;
      overflow: hidden;
    }
    #hud {
      margin-bottom: 12px;
      font-size: 16px;
      font-weight: 700;
      letter-spacing: 0.06em;
      color: #38bdf8;
      display: flex;
      align-items: center;
      gap: 14px;
    }
    #mute-btn {
      background: #1e293b;
      color: #e2e8f0;
      border: 1px solid #38bdf8;
      border-radius: 6px;
      padding: 4px 10px;
      font-size: 12px;
      cursor: pointer;
    }
    canvas {
      border: 2px solid #38bdf8;
      border-radius: 10px;
      background: #0f172a;
      box-shadow: 0 0 28px rgba(56, 189, 248, 0.25);
    }
  </style>
</head>
<body>
  <div id="hud">
    <span>SCORE: <span id="score">0</span> &middot; Mouse or Up/Down arrows</span>
    <button id="mute-btn" type="button">Sound: ON (M)</button>
  </div>
  <canvas id="game" width="560" height="360"></canvas>
  <script>
    const canvas = document.getElementById('game');
    const ctx = canvas.getContext('2d');
    const scoreEl = document.getElementById('score');
    const muteBtn = document.getElementById('mute-btn');
    let paddleY = 140, paddleH = 80, paddleW = 12;
    let ballX = 280, ballY = 180, vx = 4, vy = 3, score = 0;
    let muted = false;
    let audioCtx = null;
    const keys = {};

    function ensureAudio() {
      if (!audioCtx && (window.AudioContext || window.webkitAudioContext)) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        audioCtx = new Ctx();
      }
      if (audioCtx && audioCtx.state === 'suspended') {
        audioCtx.resume().catch(() => {});
      }
    }

    function playTone(freq, duration, type = 'square', gainPeak = 0.08) {
      if (muted) return;
      ensureAudio();
      if (!audioCtx) return;
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, audioCtx.currentTime);
      gain.gain.setValueAtTime(gainPeak, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + duration);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start();
      osc.stop(audioCtx.currentTime + duration);
    }

    function toggleMute() {
      muted = !muted;
      muteBtn.textContent = muted ? 'Sound: OFF (M)' : 'Sound: ON (M)';
    }

    muteBtn.addEventListener('click', () => { ensureAudio(); toggleMute(); });
    window.addEventListener('pointerdown', ensureAudio);
    window.addEventListener('keydown', (e) => {
      ensureAudio();
      if (e.key === 'm' || e.key === 'M') toggleMute();
      keys[e.key] = true;
    });
    window.addEventListener('keyup', (e) => { keys[e.key] = false; });
    canvas.addEventListener('mousemove', (e) => {
      const rect = canvas.getBoundingClientRect();
      paddleY = Math.max(0, Math.min(canvas.height - paddleH, e.clientY - rect.top - paddleH / 2));
    });

    function tick() {
      if (keys['ArrowUp']) paddleY = Math.max(0, paddleY - 6);
      if (keys['ArrowDown']) paddleY = Math.min(canvas.height - paddleH, paddleY + 6);

      ballX += vx; ballY += vy;
      if (ballY < 8 || ballY > canvas.height - 8) {
        vy = -vy;
        playTone(320, 0.06, 'triangle', 0.05);
      }
      if (ballX > canvas.width - 8) { vx = -vx; playTone(360, 0.06, 'triangle', 0.05); }
      if (ballX < 28 && ballY >= paddleY && ballY <= paddleY + paddleH) {
        vx = Math.abs(vx) * 1.03;
        score += 1;
        scoreEl.textContent = String(score);
        playTone(540 + Math.min(score * 25, 360), 0.09, 'square', 0.07);
      }
      if (ballX < 0) {
        ballX = 280; ballY = 180; vx = 4; vy = 3; score = 0;
        scoreEl.textContent = '0';
        playTone(140, 0.22, 'sawtooth', 0.08);
      }

      ctx.fillStyle = '#0f172a';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = '#38bdf8';
      ctx.fillRect(14, paddleY, paddleW, paddleH);
      ctx.beginPath();
      ctx.arc(ballX, ballY, 8, 0, Math.PI * 2);
      ctx.fillStyle = '#f472b6';
      ctx.fill();
      requestAnimationFrame(tick);
    }
    tick();
  </script>
</body>
</html>"""


class MockRuntimeClient:
    """Deterministic local mock mimicking a deployed `sgb7000` AdkApp on GEAP."""

    def __init__(self) -> None:
        self.created_sessions: list[str] = []
        self.requested_models: list[str | None] = []
        self.received_user_ids: list[str] = []
        self.received_messages: list[str | dict[str, Any]] = []
        self.received_state_deltas: list[dict[str, Any] | None] = []

    async def create_session(self, user_id: str) -> str:
        session_id = f"mock-session-{uuid.uuid4().hex[:8]}"
        self.created_sessions.append(session_id)
        return session_id

    async def stream_query(
        self,
        user_id: str,
        session_id: str,
        message: str | dict[str, Any],
        model: str | None = None,
        state_delta: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.requested_models.append(model)
        self.received_user_ids.append(user_id)
        self.received_messages.append(message)
        self.received_state_deltas.append(state_delta)
        active_model = model or "gemini-3.8-flash"
        if isinstance(message, dict) and message.get("role") == "user":
            # Mock resume after an ADK adk_request_credential OAuth2 callback.
            parts = message.get("parts") or []
            if any(
                isinstance(p, dict)
                and isinstance(p.get("function_response"), dict)
                and p["function_response"].get("name") == "adk_request_credential"
                for p in parts
            ):
                resp_part = next(
                    p["function_response"]
                    for p in parts
                    if isinstance(p, dict) and isinstance(p.get("function_response"), dict)
                )
                yield {
                    "id": "evt-auth-resp",
                    "author": "sgb7000",
                    "content": {
                        "role": "user",
                        "parts": [{"function_response": resp_part}],
                    },
                }
                yield {
                    "id": "evt-auth-done",
                    "author": "sgb7000",
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "text": (
                                    f"Authorization completed for {user_id}. "
                                    "Your action has been executed."
                                )
                            }
                        ],
                    },
                }
                return

        prompt = message if isinstance(message, str) else json.dumps(message)
        lower = prompt.lower()

        if "authorize" in lower or "connect drive" in lower:
            call_id = f"auth-{uuid.uuid4().hex[:8]}"
            drive_scope = "https://www.googleapis.com/auth/drive.readonly"
            auth_url = "https://accounts.google.com/o/oauth2/v2/auth"
            yield {
                "id": "evt-auth-req",
                "author": "sgb7000",
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "function_call": {
                                "id": call_id,
                                "name": "adk_request_credential",
                                "args": {
                                    "function_call_id": call_id,
                                    "auth_config": {
                                        "auth_scheme": {
                                            "type": "oauth2",
                                            "provider": "Google Drive",
                                            "flows": {
                                                "authorizationCode": {
                                                    "authorizationUrl": auth_url,
                                                    "scopes": {
                                                        drive_scope: "Read Drive files",
                                                    },
                                                }
                                            },
                                        },
                                        "raw_auth_credential": {
                                            "oauth2": {
                                                "client_id": "demo-client-id",
                                                "client_secret": "do-not-leak-secret",
                                            }
                                        },
                                    },
                                },
                            }
                        }
                    ],
                },
            }
            return

        if any(word in lower for word in ("game", "pong", "snake", "build", "make", "create")):
            # 1. Streamed thinking/reasoning chunks (matching ADK StreamingMode.SSE)
            thought_chunks = [
                (
                    "Planning a crisp neon arcade Pong canvas with smooth "
                    "mouse/keyboard paddle tracking. "
                ),
                (
                    "Adding Web Audio API sound effects for paddle hits, wall bounces, "
                    "and misses plus an M-key mute toggle."
                ),
            ]
            for idx, chunk in enumerate(thought_chunks, start=1):
                yield {
                    "id": f"evt-thought-{idx}",
                    "author": "sgb7000",
                    "partial": True,
                    "content": {"role": "model", "parts": [{"text": chunk, "thought": True}]},
                }
            yield {
                "id": "evt-thought-final",
                "author": "sgb7000",
                "partial": False,
                "content": {
                    "role": "model",
                    "parts": [{"text": "".join(thought_chunks), "thought": True}],
                },
            }

            # 2. Brief streamed plan before calling publish_game
            plan_chunks = [
                f"Designing **Neon Paddle Pong** with `{active_model}` — ",
                (
                    "dark neon canvas, responsive paddle controls, "
                    "and retro Web Audio sound effects..."
                ),
            ]
            for idx, chunk in enumerate(plan_chunks, start=1):
                yield {
                    "id": f"evt-plan-{idx}",
                    "author": "sgb7000",
                    "partial": True,
                    "content": {"role": "model", "parts": [{"text": chunk}]},
                }
            yield {
                "id": "evt-plan-final",
                "author": "sgb7000",
                "partial": False,
                "content": {"role": "model", "parts": [{"text": "".join(plan_chunks)}]},
            }

            call_id = f"adk-{uuid.uuid4().hex[:12]}"
            game_payload = {
                "title": "Neon Paddle Pong",
                "description": (
                    "A fast vanilla JS arcade paddle game with retro Web Audio sound effects."
                ),
                "controls": "Mouse or Arrow Up / Arrow Down, M to mute",
                "html_code": _MOCK_PONG_HTML,
                "version": "sgb7000-a2",
                "model": active_model,
            }
            yield {
                "id": "evt-call-1",
                "author": "sgb7000",
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "function_call": {
                                "id": call_id,
                                "name": "publish_game",
                                "args": {
                                    "title": game_payload["title"],
                                    "description": game_payload["description"],
                                    "controls": game_payload["controls"],
                                    "html_code": game_payload["html_code"],
                                },
                            }
                        }
                    ],
                },
            }
            yield {
                "id": "evt-resp-1",
                "author": "sgb7000",
                "content": {
                    "role": "user",
                    "parts": [
                        {
                            "function_response": {
                                "id": call_id,
                                "name": "publish_game",
                                "response": {
                                    "status": "published",
                                    "title": game_payload["title"],
                                    "version": "sgb7000-a2",
                                    "model": active_model,
                                },
                            }
                        }
                    ],
                },
                "actions": {
                    "state_delta": {
                        "current_game": game_payload,
                    }
                },
            }
            reply_chunks = [
                "I built **Neon Paddle Pong** for you! ",
                (
                    "Play it in the game stage using your mouse or Up/Down arrows, "
                    "and press **M** (or click the HUD button) to mute/unmute the "
                    "synthesized sound effects."
                ),
            ]
            for idx, chunk in enumerate(reply_chunks, start=1):
                yield {
                    "id": f"evt-text-{idx}",
                    "author": "sgb7000",
                    "partial": True,
                    "content": {"role": "model", "parts": [{"text": chunk}]},
                }
            yield {
                "id": "evt-text-final",
                "author": "sgb7000",
                "partial": False,
                "content": {"role": "model", "parts": [{"text": "".join(reply_chunks)}]},
            }
        else:
            yield {
                "id": "evt-chat-1",
                "author": "sgb7000",
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "text": (
                                f"Hi! I'm **sgb7000** running on `{active_model}`. "
                                "Tell me what vanilla JS web game you want to build!"
                            )
                        }
                    ],
                },
            }
