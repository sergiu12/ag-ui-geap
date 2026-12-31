"""Configuration for the AG-UI to GEAP Agent Runtime middleware."""

from __future__ import annotations

from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SessionStoreBackend = Literal["memory", "firestore", "gcs", "redis", "stateless"]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables prefixed with `AG_UI_GEAP_`."""

    model_config = SettingsConfigDict(
        env_prefix="AG_UI_GEAP_",
        extra="ignore",
    )

    mode: Literal["geap", "mock"] = "geap"
    project: str = ""
    location: str = "us-central1"
    resource_id: str = ""
    resource_name: str = ""
    default_user_id: str = "ag-ui-user"
    cors_allow_origins: list[str] = []
    allowed_models: list[str] = [
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-4-carbon",
    ]
    expose_error_details: bool = False
    request_timeout_seconds: float = 900.0
    log_level: str = "INFO"

    # End-user identity propagation (Case 1: verified user_id from IAM-authenticated caller)
    user_id_header: str = "X-Ag-Ui-User-Id"
    trust_forwarded_user_id: bool = False
    require_user_id_header: bool = False

    # Ephemeral end-user OAuth2 access token pass-through (Case 2, Pattern B)
    # Kept completely separate from Cloud Run IAM Authorization headers and stored
    # strictly in ADK `temp:` state so tokens are never persisted to session history.
    user_token_header: str = "X-Ag-Ui-User-Access-Token"
    user_token_state_key: str = "temp:user_access_token"

    # Session mapping persistence: (user_id, thread_id) -> geap_session_id
    # Local/zero-dependency default is "memory"; recommended Cloud Run default is "firestore".
    session_store: SessionStoreBackend = "memory"
    session_ttl_seconds: int = 86400 * 7

    # Firestore backend settings (AG_UI_GEAP_SESSION_STORE=firestore)
    session_firestore_project: str = ""
    session_firestore_database: str = "(default)"
    session_firestore_collection: str = "ag_ui_geap_sessions"

    # Google Cloud Storage JSON-file backend settings (AG_UI_GEAP_SESSION_STORE=gcs)
    session_gcs_bucket: str = ""
    session_gcs_prefix: str = "sessions"

    # Redis / Cloud Memorystore backend settings (AG_UI_GEAP_SESSION_STORE=redis)
    session_redis_url: str = ""
    session_redis_prefix: str = "ag_ui_geap:session"

    # Stateless AG-UI STATE_DELTA round-trip settings (AG_UI_GEAP_SESSION_STORE=stateless)
    session_stateless_state_key: str = "_geap_session"
    session_stateless_secret: str = ""

    @field_validator("user_token_state_key")
    @classmethod
    def _validate_temp_state_key(cls, value: str) -> str:
        if not value.startswith("temp:"):
            raise ValueError(
                "user_token_state_key must start with 'temp:' so ADK never persists "
                "end-user OAuth2 tokens into session history."
            )
        return value

    def resolved_resource_name(self) -> str:
        """Return the full ReasoningEngine resource name."""
        if self.resource_name:
            return self.resource_name.lstrip("/")
        if not (self.project and self.location and self.resource_id):
            raise ValueError(
                "GEAP mode requires either AG_UI_GEAP_RESOURCE_NAME or "
                "(AG_UI_GEAP_PROJECT, AG_UI_GEAP_LOCATION, AG_UI_GEAP_RESOURCE_ID)."
            )
        return (
            f"projects/{self.project}/locations/{self.location}/reasoningEngines/{self.resource_id}"
        )

    def resolved_location(self) -> str:
        """Return the GCP location extracted from resource_name or settings.location."""
        if self.resource_name:
            parts = self.resource_name.strip("/").split("/")
            if len(parts) >= 4 and parts[2] == "locations":
                return parts[3]
        return self.location
