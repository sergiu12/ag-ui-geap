# Changelog

All notable changes to `ag-ui-geap` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.7.0] - 2026-12-31

### Added
- **Configurable model allowlist (`AG_UI_GEAP_ALLOWED_MODELS`):** Defaults to active models (`gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`) and supports custom model lists or `["*"]` for downstream ADK agents.
- **Sanitized client error mode (`AG_UI_GEAP_EXPOSE_ERROR_DETAILS`):** Defaults to `false` so unexpected upstream/runtime exceptions stay in server logs while emitting a safe client-facing `RUN_ERROR` message (opt in with `true` for debugging).
- **`--firestore-database` for `ag-ui-geap deploy`:** Supports deploying the middleware against named Firestore Native databases (defaulting to `(default)`).
- **Comma-safe `--env` encoding in `ag-ui-geap deploy`:** Automatically switches `gcloud --set-env-vars` to custom delimiter syntax (e.g., `^@^`) when an `--env` value contains commas (such as JSON list settings like `AG_UI_GEAP_CORS_ALLOW_ORIGINS` or `AG_UI_GEAP_ALLOWED_MODELS`).
- **Optional runtime service account overrides in `deploy/deploy-cloud-run.sh`:** Added optional `MIDDLEWARE_SERVICE_ACCOUNT` and `FRONTEND_SERVICE_ACCOUNT` in `deploy/deploy-cloud-run.sh` and `deploy/.env.example` for org-hardened Google Cloud projects.
- **Hero UI screenshot & documentation overhaul:** Added `docs/game-builder-ui.png`, a "Choose Your Path" quick-pick table, an ADK SSE → AG-UI event mapping table, CopilotKit `HttpAgent` wiring snippets, explicit Cloud Run/QA prerequisites, and a rewritten `agent/sgb7000/README.md` referencing `agent/sgb7000/.env.example`.

### Changed
- **Removed deprecated `gemini-4-argon`:** Dropped `gemini-4-argon` (deprecated Dec 15, 2026; unavailable to new Google Cloud projects) from middleware defaults, `agent/sgb7000`, and the frontend model dropdown.
- **Clean Hatchling sdist:** Excluded `Dockerfile`, `.dockerignore`, and `.gitignore` from the PyPI source distribution (`middleware/pyproject.toml`).
- **Cleaned up `agent/sgb7000` scaffold artifacts:** Replaced starter weather-agent eval cases in `basic-dataset.json` with `sgb7000` game-builder prompts, removed stale `.agents-cli-spec.md` reference from `GEMINI.md`, and repacked `deployment/terraform/shared/dummy_source.b64` without upstream macOS AppleDouble metadata.

### Security
- **Redacted `adk_request_credential` `function_response` payloads:** `translator.py` now recursively redacts secrets in `adk_request_credential` tool responses as well as calls, and expands `_REDACTED_KEYS` to cover `id_token`, `idToken`, `accessToken`, `refreshToken`, `api_key`, and `apiKey`.
- **Documented Cloud Run IAP JWT trust boundary:** Explicitly documented in `README.md` and `frontend/app/api/copilotkit/route.ts` that in-process IAP JWT decoding relies on `--iap --no-allow-unauthenticated` with only the IAP service agent holding `roles/run.invoker`.

### Fixed
- **Fixed `run_in_computer_use.py` README invocation:** Added the required `--agent-engine-name` flag and documented non-IAP target URL / sandbox prerequisites.

## [0.6.0] - 2026-12-31

### Added
- **`--build-service-account` for `ag-ui-geap deploy`:** Supports deploying from source with a dedicated least-privilege Cloud Build service account (such as one granted only `roles/run.builder`) on org-hardened Google Cloud projects where the default Compute Engine service account has no IAM grants. Accepts either a full resource name (`projects/<project>/serviceAccounts/<email>`) or a bare email (normalizing `<name>@<sa-project>.iam.gserviceaccount.com` for both same-project and cross-project accounts, falling back to `--project` for other bare SA emails, and rejecting malformed inputs cleanly).
- **`BUILD_SERVICE_ACCOUNT` in `deploy/deploy-cloud-run.sh` and `deploy/.env.example`:** Forwards the normalized `--build-service-account` flag to both middleware and frontend `gcloud run deploy --source` calls when configured.

## [0.5.1] - 2026-12-31

### Fixed
- **State deltas now use JSON Patch `add` instead of `replace`** for `/_auth_request` (set and clear around `adk_request_credential`) and for the stateless session token key (`/_geap_session`). Under RFC 6902, `@ag-ui/client` rejects `replace` when the key does not exist yet in client state, dropping the entire delta on first use; `add` creates or overwrites cleanly.
- **Dependency floor:** Raised `ag-ui-protocol>=1.0.0,<2.0.0` (was `>=0.1.8`) to match the 1.x `REASONING_*` and `STATE_DELTA` APIs used by the middleware.
- **FastAPI app version:** Wired `FastAPI(version=__version__)` via `ag_ui_geap._version` instead of the stale hardcoded `"0.4.2"` and updated the app description to Google Cloud Gemini Platform.
- **Docker Redis support:** Changed `middleware/Dockerfile` default `ARG EXTRAS` from `"firestore,gcs"` to `"all-stores"` so selecting `SESSION_STORE=redis` includes the `redis` extra out of the box.
- **Stateless session docs:** Fixed `AG_UI_GEAP_SESSION_STATELESS_SECRET` and `AG_UI_GEAP_SESSION_STATELESS_STATE_KEY` variable names in `README.md`.

### Security
- Bumped `hono` (`4.13.23` → `4.13.28`) and `minimatch` (`11.0.13` → `11.0.31`) in `frontend/package-lock.json` to resolve Dependabot advisories.

## [0.5.0] - 2026-12-20

### Added
- **`ag-ui-geap` CLI** (`ag_ui_geap.cli:main`):
  - `ag-ui-geap serve`: Run the AG-UI middleware locally with `uvicorn` (`--host`, `--port`, `--mode`, `--resource-name`, `--session-store`, `--reload`).
  - `ag-ui-geap deploy`: Deploy `ag-ui-geap` directly to Google Cloud Run without creating a `Dockerfile` or wrapper directory in the consuming repository (generates a temporary Cloud Run build context, configures `AG_UI_GEAP_*` env vars, defaults to `--no-allow-unauthenticated`, optionally grants `roles/run.invoker` via `--invoker-sa`, and supports `--dry-run`).

## [0.4.2] - 2026-12-14

### Fixed
- `LICENSE` and `middleware/LICENSE` now contain the unmodified Apache License 2.0 text from <https://www.apache.org/licenses/LICENSE-2.0.txt>. The previous file was a reworded rendition (for example, sections 4 and 8 differed and the appendix was missing), so GitHub could not detect the license. The 0.4.0 wheel and sdist on PyPI include that earlier file; packages built from 0.4.2 onward include the unmodified text.

## [0.4.1] - 2026-12-14

### Security
- **Frontend dependency hardening** (resolves the Dependabot alerts on `frontend/package-lock.json`):
  - Upgraded `next` 15.5 → 16.5.1, which also pulls in patched `postcss` 8.5.23.
  - Added npm `overrides` for vulnerable transitive dependencies that upstream packages still pin:
    - `undici` → `^6.29.2` for `@ai-sdk/provider-utils@3`. This removes the vulnerable `undici@5` and `@fastify/busboy@2` copies.
    - `graphql-scalars` → `^2.0.1` (fixes the `PhoneNumber` ReDoS).
    - `@hono/node-server` → `^2.1.3` (fixes the `serveStatic` double-decode middleware bypass).
    - `katex` → `^0.18.2` (fixes a `trust`-option bypass via pre-existing prototype pollution).
  - Refreshed CopilotKit to 1.92.1, the latest stable 1.x release.
  - One known advisory remains: `zod@3.25.76` (GHSA-mrhx-c7xc-m3w5). CopilotKit 1.x requires `zod ^3`, and there is no patched 3.x release. Forcing zod 4 silently breaks CopilotKit's `zod-to-json-schema` tool-schema generation. See [SECURITY.md](SECURITY.md).

### Changed
- Frontend migrated to Next.js 16:
  - `next lint` (removed in Next.js 16) is replaced by the ESLint CLI with the native flat configs from `eslint-config-next@16`.
  - Dropped the webpack-only `maplibre-gl` alias, since Turbopack is now the default bundler.
  - Added a `typecheck` script and `engines.node >=20.9.0`.

### Fixed
- Frontend CI (`npm run lint` and `npm run build`) on Next.js 16.
- The `GameStage` build timer no longer calls `setState` synchronously inside an effect (flagged by the `react-hooks/set-state-in-effect` rule).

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
