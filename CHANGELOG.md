# Changelog

All notable changes to `ag-ui-geap` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.0] - 2026-12-14

### Added
- **AG-UI SSE Middleware (`ag-ui-geap`)**: FastAPI translation service bridging Google ADK (`AdkApp`) agents on Google Cloud Gemini Platform (fka Gemini Enterprise Agent Platform / GEAP and Vertex AI) Agent Runtime (`:query` and `:streamQuery?alt=sse`) with CopilotKit v2 and other AG-UI frontends.
- **Native SSE Deduplication**: Deduplicates ADK partial `function_call` frames and aggregated final thought/text chunks across `RUN_*`, `REASONING_*`, `TOOL_CALL_*`, `STEP_*`, `STATE_DELTA`, and `TEXT_MESSAGE_*` events.
- **Pluggable Session Mapping Persistence**: Built-in support for `firestore` (recommended for Cloud Run), `gcs` (JSON files with filename-as-key), `redis` (Memorystore/Redis), `stateless` (AG-UI `STATE_DELTA` with optional HMAC-SHA256 signing), and `memory` (local development default).
- **End-User Identity & On-Behalf-Of (OBO) Auth**:
  - Verified end-user identity propagation (`X-Ag-Ui-User-Id`) from Cloud Run native IAP (`X-Goog-IAP-JWT-Assertion` / `X-Goog-Authenticated-User-Email`) with spoof protection (`trust_forwarded_user_id=False` by default).
  - Just-in-time ADK 3-legged OAuth2 (`adk_request_credential`) translation with recursive secret redaction, `/_auth_request` state events, CopilotKit consent card UI, and tool-response resume.
  - Ephemeral `temp:` OAuth2 user access-token pass-through (`X-Ag-Ui-User-Access-Token`) with strict `temp:` key validation and outbound `temp:*` stripping.
- **Safe-by-Default Configuration**: `trust_forwarded_user_id=False`, `cors_allow_origins=[]` (no wildcard CORS with credentials), and opt-in `.env` loading.
- **Reference App, Cloud Run Deployment & QA**: Includes the `sgb7000` ADK agent, Next.js + CopilotKit v2 frontend, Cloud Run IAP/IAM deployment script (`deploy/deploy-cloud-run.sh`), Playwright E2E suite, and PyPI Trusted Publishing workflow.
