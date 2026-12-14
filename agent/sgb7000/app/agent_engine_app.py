"""Standard AdkApp entrypoint for Gemini Platform Agent Runtime."""

from __future__ import annotations

from agentplatform.frameworks.adk import AdkApp

from app.agent import app as adk_definition

adk_app = AdkApp(app=adk_definition)
