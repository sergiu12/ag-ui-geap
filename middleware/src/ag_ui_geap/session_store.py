"""Session mapping backends between AG-UI thread IDs and GEAP Agent Runtime session IDs.

GEAP Agent Runtime already persists full conversation history and ADK session state.
These stores persist only the lightweight `(user_id, thread_id) -> geap_session_id`
lookup mapping so multi-turn conversations survive Cloud Run restarts and horizontal
scaling across replicas.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

logger = logging.getLogger(__name__)

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _sanitize_segment(value: str, max_len: int = 48) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", value.strip()).strip("._-")
    if not cleaned:
        cleaned = "id"
    return cleaned[:max_len]


def build_session_key(user_id: str, thread_id: str) -> str:
    """Build a deterministic, path-safe, collision-resistant key for `(user_id, thread_id)`.

    Format: `<safe_user>__<safe_thread>__<sha256_16hex>`.
    Safe for use as a GCS JSON filename, Firestore document ID, or Redis key suffix.
    """
    digest = hashlib.sha256(f"{user_id}\x00{thread_id}".encode()).hexdigest()[:16]
    safe_user = _sanitize_segment(user_id)
    safe_thread = _sanitize_segment(thread_id)
    return f"{safe_user}__{safe_thread}__{digest}"


def _is_expired(expires_at_raw: Any, now: datetime | None = None) -> bool:
    if expires_at_raw is None:
        return False
    current = now or _utcnow()
    if isinstance(expires_at_raw, datetime):
        dt = expires_at_raw if expires_at_raw.tzinfo else expires_at_raw.replace(tzinfo=UTC)
        return current >= dt
    if isinstance(expires_at_raw, str) and expires_at_raw:
        try:
            dt = datetime.fromisoformat(expires_at_raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return current >= dt
        except ValueError:
            return False
    return False


class SessionStore(Protocol):
    """Protocol for mapping `(user_id, thread_id)` to a GEAP managed `session_id`."""

    async def get(self, user_id: str, thread_id: str) -> str | None:
        """Return the stored GEAP `session_id`, or `None` if not yet created or expired."""
        ...

    async def set(self, user_id: str, thread_id: str, session_id: str) -> None:
        """Persist a GEAP `session_id` for the given `(user_id, thread_id)`."""
        ...


class InMemorySessionStore:
    """Thread-safe in-memory session store for local development and single-replica runs."""

    def __init__(self, ttl_seconds: int = 0) -> None:
        self._ttl_seconds = max(0, ttl_seconds)
        self._sessions: dict[tuple[str, str], tuple[str, datetime | None]] = {}
        self._lock = asyncio.Lock()

    async def get(self, user_id: str, thread_id: str) -> str | None:
        async with self._lock:
            entry = self._sessions.get((user_id, thread_id))
            if entry is None:
                return None
            session_id, expires_at = entry
            if _is_expired(expires_at):
                self._sessions.pop((user_id, thread_id), None)
                return None
            return session_id

    async def set(self, user_id: str, thread_id: str, session_id: str) -> None:
        expires_at = (
            _utcnow() + timedelta(seconds=self._ttl_seconds) if self._ttl_seconds > 0 else None
        )
        async with self._lock:
            self._sessions[(user_id, thread_id)] = (session_id, expires_at)


class GcsSessionStore:
    """Google Cloud Storage session store storing one JSON file per mapping.

    The object filename (`<prefix>/<session_key>.json` or `<session_key>.json`)
    serves directly as the lookup key for `(user_id, thread_id)`.
    """

    def __init__(
        self,
        bucket_name: str,
        prefix: str = "sessions",
        ttl_seconds: int = 86400 * 7,
        bucket: Any | None = None,
    ) -> None:
        if not bucket_name and bucket is None:
            raise ValueError("GcsSessionStore requires a non-empty bucket_name.")
        self._bucket_name = bucket_name
        self._prefix = prefix.strip("/")
        self._ttl_seconds = max(0, ttl_seconds)
        self._bucket = bucket

    def _get_bucket(self) -> Any:
        if self._bucket is None:
            try:
                storage = importlib.import_module("google.cloud.storage")
            except ImportError as exc:
                raise RuntimeError(
                    "GcsSessionStore requires 'google-cloud-storage'. "
                    'Install it with: pip install "ag-ui-geap[gcs]"'
                ) from exc
            client = storage.Client()
            self._bucket = client.bucket(self._bucket_name)
        return self._bucket

    def blob_name(self, user_id: str, thread_id: str) -> str:
        """Return the GCS object path whose filename is the mapping key."""
        filename = f"{build_session_key(user_id, thread_id)}.json"
        if self._prefix:
            return f"{self._prefix}/{filename}"
        return filename

    def _read_sync(self, user_id: str, thread_id: str) -> str | None:
        bucket = self._get_bucket()
        blob = bucket.blob(self.blob_name(user_id, thread_id))
        try:
            raw = blob.download_as_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            # Treat GCS 404 / NotFound as a cache miss without hard-importing google-api-core.
            if exc.__class__.__name__ == "NotFound" or getattr(exc, "code", None) == 404:
                return None
            raise

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Ignoring corrupt GCS session file: %s", blob.name)
            return None

        if not isinstance(payload, dict):
            return None
        if _is_expired(payload.get("expires_at")):
            return None
        session_id = payload.get("session_id")
        return session_id if isinstance(session_id, str) and session_id else None

    def _write_sync(self, user_id: str, thread_id: str, session_id: str) -> None:
        bucket = self._get_bucket()
        blob = bucket.blob(self.blob_name(user_id, thread_id))
        now = _utcnow()
        payload: dict[str, Any] = {
            "user_id": user_id,
            "thread_id": thread_id,
            "session_id": session_id,
            "updated_at": now.isoformat().replace("+00:00", "Z"),
        }
        if self._ttl_seconds > 0:
            expires_at = now + timedelta(seconds=self._ttl_seconds)
            payload["expires_at"] = expires_at.isoformat().replace("+00:00", "Z")
        blob.upload_from_string(
            json.dumps(payload, indent=2),
            content_type="application/json",
        )

    async def get(self, user_id: str, thread_id: str) -> str | None:
        return await asyncio.to_thread(self._read_sync, user_id, thread_id)

    async def set(self, user_id: str, thread_id: str, session_id: str) -> None:
        await asyncio.to_thread(self._write_sync, user_id, thread_id, session_id)


class FirestoreSessionStore:
    """Google Cloud Firestore session store (recommended default for multi-replica Cloud Run).

    Stores one lightweight document per `(user_id, thread_id)` with an `expires_at`
    timestamp compatible with Firestore's native TTL policy.
    """

    def __init__(
        self,
        collection: str = "ag_ui_geap_sessions",
        project: str | None = None,
        database: str = "(default)",
        ttl_seconds: int = 86400 * 7,
        client: Any | None = None,
    ) -> None:
        if not collection:
            raise ValueError("FirestoreSessionStore requires a non-empty collection name.")
        self._collection = collection
        self._project = project or None
        self._database = database or "(default)"
        self._ttl_seconds = max(0, ttl_seconds)
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                firestore = importlib.import_module("google.cloud.firestore")
            except ImportError as exc:
                raise RuntimeError(
                    "FirestoreSessionStore requires 'google-cloud-firestore'. "
                    'Install it with: pip install "ag-ui-geap[firestore]"'
                ) from exc
            self._client = firestore.AsyncClient(
                project=self._project,
                database=self._database,
            )
        return self._client

    def doc_id(self, user_id: str, thread_id: str) -> str:
        return build_session_key(user_id, thread_id)

    async def get(self, user_id: str, thread_id: str) -> str | None:
        client = self._get_client()
        doc_ref = client.collection(self._collection).document(self.doc_id(user_id, thread_id))
        snapshot = await doc_ref.get()
        if not getattr(snapshot, "exists", False):
            return None
        data = snapshot.to_dict() or {}
        if _is_expired(data.get("expires_at")):
            return None
        session_id = data.get("session_id")
        return session_id if isinstance(session_id, str) and session_id else None

    async def set(self, user_id: str, thread_id: str, session_id: str) -> None:
        client = self._get_client()
        doc_ref = client.collection(self._collection).document(self.doc_id(user_id, thread_id))
        now = _utcnow()
        payload: dict[str, Any] = {
            "user_id": user_id,
            "thread_id": thread_id,
            "session_id": session_id,
            "updated_at": now,
        }
        if self._ttl_seconds > 0:
            payload["expires_at"] = now + timedelta(seconds=self._ttl_seconds)
        await doc_ref.set(payload)


class RedisSessionStore:
    """Redis / Cloud Memorystore session store using native key expiration."""

    def __init__(
        self,
        url: str = "",
        prefix: str = "ag_ui_geap:session",
        ttl_seconds: int = 86400 * 7,
        client: Any | None = None,
    ) -> None:
        if not url and client is None:
            raise ValueError("RedisSessionStore requires a non-empty Redis URL.")
        self._url = url
        self._prefix = prefix.rstrip(":")
        self._ttl_seconds = max(0, ttl_seconds)
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                aioredis = importlib.import_module("redis.asyncio")
            except ImportError as exc:
                raise RuntimeError(
                    "RedisSessionStore requires 'redis'. "
                    'Install it with: pip install "ag-ui-geap[redis]"'
                ) from exc
            self._client = aioredis.from_url(self._url, decode_responses=True)
        return self._client

    def redis_key(self, user_id: str, thread_id: str) -> str:
        key = build_session_key(user_id, thread_id)
        return f"{self._prefix}:{key}" if self._prefix else key

    async def get(self, user_id: str, thread_id: str) -> str | None:
        client = self._get_client()
        raw = await client.get(self.redis_key(user_id, thread_id))
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return raw if isinstance(raw, str) and raw else None

    async def set(self, user_id: str, thread_id: str, session_id: str) -> None:
        client = self._get_client()
        key = self.redis_key(user_id, thread_id)
        if self._ttl_seconds > 0:
            await client.set(key, session_id, ex=self._ttl_seconds)
        else:
            await client.set(key, session_id)


class StatelessSessionCodec:
    """Stateless session helper that round-trips `session_id` through AG-UI state.

    When `secret` is provided, tokens are HMAC-SHA256 signed and bound to
    `(user_id, thread_id)` so clients cannot forge or replay another user's session.
    """

    def __init__(self, state_key: str = "_geap_session", secret: str = "") -> None:
        if not state_key:
            raise ValueError("StatelessSessionCodec requires a non-empty state_key.")
        self.state_key = state_key
        self._secret = secret.encode("utf-8") if secret else b""

    def _sign(self, user_id: str, thread_id: str, session_id: str) -> str:
        msg = f"{user_id}\x00{thread_id}\x00{session_id}".encode()
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def encode(self, user_id: str, thread_id: str, session_id: str) -> str:
        if not self._secret:
            return session_id
        sig = self._sign(user_id, thread_id, session_id)
        return f"{session_id}.{sig}"

    def decode(self, user_id: str, thread_id: str, token: Any) -> str | None:
        if not isinstance(token, str) or not token.strip():
            return None
        token = token.strip()
        if not self._secret:
            return token
        if "." not in token:
            logger.warning("Rejecting unsigned stateless session token.")
            return None
        session_id, provided_sig = token.rsplit(".", 1)
        if not session_id or not provided_sig:
            return None
        expected_sig = self._sign(user_id, thread_id, session_id)
        if not hmac.compare_digest(provided_sig, expected_sig):
            logger.warning(
                "Rejecting stateless session token with invalid signature for user_id=%s",
                user_id,
            )
            return None
        return session_id


class StatelessSessionStore:
    """No-op `SessionStore` marker paired with `StatelessSessionCodec` in the FastAPI route."""

    def __init__(self, state_key: str = "_geap_session", secret: str = "") -> None:
        self.codec = StatelessSessionCodec(state_key=state_key, secret=secret)

    async def get(self, user_id: str, thread_id: str) -> str | None:
        return None

    async def set(self, user_id: str, thread_id: str, session_id: str) -> None:
        return None
