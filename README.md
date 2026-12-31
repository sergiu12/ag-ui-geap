# ag-ui-geap: Connect ADK Agents on Google Cloud Gemini Platform Agent Runtime to CopilotKit via AG-UI (v0.6.0)

> [!CAUTION]
> **Disclaimer**
>
> <small>This code is provided "as-is" as a demonstration only to illustrate a potential solution. The code does not constitute a Google product or service of any kind, and Google offers no support, warranties, or liability of any kind with its regard. Whoever chooses to use this code accepts all responsibility related to it, including for its implementation, use, and ongoing maintenance. For the avoidance of doubt, this code is not eligible for the Google Open Source Software Vulnerability Rewards Program.</small>
>
> <small>The views and opinions expressed in this repository are solely my own.</small>

A lightweight **AG-UI protocol middleware** that connects standard **Google ADK (`AdkApp`)** agents deployed to **Google Cloud Gemini Platform** (fka Gemini Enterprise Agent Platform / GEAP and Vertex AI) Agent Runtime with **CopilotKit (v1.50+ / v2)** frontends — without wrapping FastAPI or `ag_ui_adk` inside the managed Agent Runtime.

**What is Agent Runtime?** [Agent Runtime](https://docs.cloud.google.com/gemini/platform/build/runtime) (formerly Vertex AI Agent Engine) is the fully managed, opinionated runtime on Gemini Platform for deploying, operating, and scaling agents built with ADK, LangChain, LangGraph, or other frameworks. It takes care of serving infrastructure, scaling, IAM, and VPC Service Controls, and exposes each deployed agent as a `ReasoningEngine` resource with `:query` and `:streamQuery` endpoints.

**Version:** `0.6.0`

## Highlights

- **Built-in CLI (`ag-ui-geap serve` & `ag-ui-geap deploy`)**: Run locally or deploy straight to Cloud Run without creating a `Dockerfile` or wrapper package in downstream repositories (`uvx ag-ui-geap deploy --project ... --resource-name ...`).
- **Native AG-UI SSE Translation**: Translates Gemini Platform Agent Runtime (`:query` & `:streamQuery?alt=sse`) events into AG-UI `RUN_*`, `REASONING_*`, `TOOL_CALL_*`, `TEXT_MESSAGE_*`, and `STATE_DELTA` events with deduplication of ADK partial function calls and aggregated final chunks.
- **Pluggable Session Mapping Persistence**: Supports **Firestore** (recommended for Cloud Run), **Google Cloud Storage JSON files** (filename-as-key), **Redis / Cloud Memorystore**, **Stateless AG-UI `STATE_DELTA`** (with optional HMAC-SHA256 signing), and **In-Memory** (local dev).
- **End-User Identity & On-Behalf-Of (OBO) Auth**: Propagates verified IAP end-user identity (`X-Ag-Ui-User-Id`) with spoof protection (`AG_UI_GEAP_TRUST_FORWARDED_USER_ID=false`), translates ADK `adk_request_credential` 3LO OAuth2 consent requests with secret redaction and UI consent cards, and supports ephemeral `temp:` OAuth2 token pass-through (`X-Ag-Ui-User-Access-Token`).
- **Live Streaming Thoughts, Actions & Web Audio SFX**: CopilotKit v2 UI renders live model reasoning blocks, `publish_game` tool progress cards, a **Gemini 3.8 Flash / Gemini 4** model selector (`thinking_level`), and a sandboxed HTML5 `<iframe srcDoc>` game stage with synthesized Web Audio API sound effects.
- **Cloud Run Deployment Security & Resilience**: One-command Cloud Run deployment with IAM-protected middleware, org-only Cloud Run native IAP on the frontend, strict inbound IAP proxy-header stripping (`X-Serverless-Authorization`, `X-Goog-*`, `X-Cloud-*`), and visible UI error banners on `RUN_ERROR` or HTTP transport failures.

## Why This Exists

When deploying an ADK agent directly to the managed **Gemini Platform Agent Runtime** (`ReasoningEngine`), Google Cloud serializes and wraps your Python `AdkApp` inside its own serving harness (`:query` and `:streamQuery?alt=sse`). Wrapping an ADK agent inside an external FastAPI/ASGI adapter (such as `ag_ui_adk`) breaks managed runtime serialization, while connecting CopilotKit's `@ag-ui/client` `HttpAgent` directly to Agent Runtime fails because Agent Runtime does not natively speak AG-UI SSE and requires dynamic OAuth2 bearer token refresh.

**Why `ag_ui_adk` alone is not enough:** `ag_ui_adk` takes an ADK agent object and runs it in-process, so it cannot call an agent that is already deployed to Agent Runtime. Your options without this middleware are to self-host the agent on Cloud Run with `ag_ui_adk`, giving up Agent Runtime's managed conversation history, autoscaling, and `agents-cli` deployments, or to expose Google Cloud credentials to the browser. `ag-ui-geap` keeps the agent on Agent Runtime and the credentials on the server.

This repository solves that cleanly with a minimal translation middleware:

![AG-UI Middleware Architecture & Runtime Deployment Topology showing End-User Endpoint (Browser), Google Cloud Run (Frontend Service with Org-Only IAP and AG-UI Middleware with IAM Only), Session Mapping Persistence (Firestore, GCS JSON Files, Redis, Stateless/Memory), and Gemini Platform Managed Agent Runtime](docs/architecture.png)

*Deployment topology & protocol translation overview — also available as a [scalable vector SVG](docs/architecture.svg).*

<details>
<summary>View as Mermaid diagram (vertical layout)</summary>

```mermaid
flowchart TD
    subgraph Client["End-User Endpoint (Browser)"]
        UI["CopilotKit v2 UI\nNext.js + React\nReasoning, tool cards & game iframe"]
    end

    subgraph CloudRun["Google Cloud Run"]
        CKRT["Frontend Service (Org-Only IAP)\nPOST /api/copilotkit\nHttpAgent + OIDC token\nStrips X-Serverless-Auth & X-Goog-*"]
        MW["AG-UI Middleware (IAM Only)\nFastAPI + ag-ui-protocol\nPOST /agent (AG-UI SSE)\nADK deduplication + ADC OAuth2"]
    end

    subgraph Store["Session Mapping Persistence"]
        SS["Firestore (Default) | GCS JSON Files\nRedis / Memorystore | Stateless / Memory\n(user_id, thread_id) -> geap_session_id"]
    end

    subgraph GEAP["Gemini Platform Managed Agent Runtime"]
        AGENT["Standard ADK AdkApp (sgb7000)\n:query (create session)\n:streamQuery?alt=sse\nGemini 3.8 Flash / Gemini 4"]
    end

    UI -- "HTTPS (CopilotKit Protocol + Org IAP)" --> CKRT
    CKRT -- "OIDC Bearer + AG-UI POST / SSE" --> MW
    MW <-->|"get / set session_id"| SS
    MW -- "OAuth2 Bearer (ADC) :query & :streamQuery?alt=sse" --> AGENT
```

</details>

## Repository Structure

```text
ag-ui-geap/
├── middleware/          # Core FastAPI AG-UI <-> Gemini Platform Agent Runtime middleware & session stores
├── agent/sgb7000/       # Standard ADK agent (sgb7000) that builds vanilla JS + Web Audio games
├── frontend/            # Next.js + CopilotKit v2 UI with live sandboxed game stage & error banners
├── deploy/              # Cloud Run deployment script (IAM middleware + org-only IAP frontend)
├── docs/                # Architecture diagrams & technical visuals
└── e2e/                 # Playwright E2E, IAP header/error resilience tests, & post-deploy Cloud Run QA
```

## Quickstart (Local Mock Mode — Zero Cloud Dependencies)

### 1. Start the AG-UI Middleware

```bash
cd middleware
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
AG_UI_GEAP_MODE=mock uvicorn ag_ui_geap.app:create_app --factory --port 8080
```

### 2. Start the CopilotKit Frontend

Requires Node.js 20.9+ (Next.js 16).

```bash
cd frontend
npm install
AG_UI_MIDDLEWARE_URL=http://127.0.0.1:8080/agent npm run dev
```

Open `http://localhost:3000` and ask `sgb7000` to build a game (e.g., *"Build a neon Pong game"*).

## Connecting to a Deployed Gemini Platform Agent Runtime (`AdkApp`)

1. Deploy `agent/sgb7000` to Gemini Platform Agent Runtime using `agents-cli` (or the Agent Platform SDK).
2. Configure the middleware with your deployed `ReasoningEngine` resource name and run with Application Default Credentials (`gcloud auth application-default login` or a Cloud Run service account):

```bash
export AG_UI_GEAP_MODE=geap
export AG_UI_GEAP_PROJECT=your-gcp-project
export AG_UI_GEAP_LOCATION=us-central1
export AG_UI_GEAP_RESOURCE_ID=your-reasoning-engine-id
uvicorn ag_ui_geap.app:create_app --factory --port 8080
```

## Session Mapping Persistence Options

Gemini Platform Agent Runtime already persists full conversation history and ADK session state. The middleware only stores a lightweight lookup mapping:

```text
(user_id, ag_ui_thread_id)  ──▶  geap_session_id
```

On Cloud Run with multiple replicas or scale-to-zero restarts, an in-memory map loses this link and causes a new Agent Runtime session to be created mid-conversation. Configure `AG_UI_GEAP_SESSION_STORE` to choose how the mapping is persisted:

| Backend (`AG_UI_GEAP_SESSION_STORE`) | Optional Extra | Multi-Replica Safe | Infra Required | Best For |
| --- | --- | --- | --- | --- |
| **`firestore`** *(Recommended for Cloud Run)* | `pip install "ag-ui-geap[firestore]"` | Yes | Firestore DB (serverless, no VPC) | Multi-replica Cloud Run deployments |
| **`gcs`** | `pip install "ag-ui-geap[gcs]"` | Yes | Existing GCS bucket | Zero-database persistence using JSON files |
| **`redis`** | `pip install "ag-ui-geap[redis]"` | Yes | Memorystore / Redis (VPC) | Existing Redis / Memorystore instances |
| **`stateless`** | None (built-in) | Yes | None | Zero-storage / ephemeral deployments |
| **`memory`** *(Local Dev Default)* | None (built-in) | No (single instance) | None | Local mock dev or `--max-instances=1` |

### Why `firestore` is the recommended default for Cloud Run

- **Serverless & zero-VPC**: Works out of the box from Cloud Run using Application Default Credentials without configuring a Serverless VPC Access connector.
- **Strongly consistent point lookups**: Each mapping is a single Firestore document, read by key and written once per conversation thread.
- **Native TTL & server-side isolation**: Every document includes an `expires_at` timestamp compatible with Firestore TTL policies, and session IDs stay server-side bound to `user_id`.
- `deploy/deploy-cloud-run.sh` defaults to `SESSION_STORE=firestore`, while local `Settings()` defaults to `memory` so zero-cloud-dependency quickstarts still work immediately.

### Configuration Examples

#### 1. Firestore (Recommended for Cloud Run)
Requires an existing Firestore database in **Native mode** (either `(default)` or any named database ID) and `roles/datastore.user` granted to the middleware's service account:

```bash
pip install "ag-ui-geap[firestore]"
export AG_UI_GEAP_SESSION_STORE=firestore
export AG_UI_GEAP_SESSION_FIRESTORE_PROJECT=your-gcp-project      # optional, defaults to AG_UI_GEAP_PROJECT / ADC
export AG_UI_GEAP_SESSION_FIRESTORE_DATABASE="(default)"          # optional, set to any named Firestore DB ID
export AG_UI_GEAP_SESSION_FIRESTORE_COLLECTION=ag_ui_geap_sessions
export AG_UI_GEAP_SESSION_TTL_SECONDS=604800                      # 7 days (0 disables TTL)
```

#### 2. Google Cloud Storage (`gcs` — Simple JSON Files, Filename as Key)
Stores one plain JSON file per mapping inside your bucket, where **the object filename serves directly as the lookup key**:

```text
gs://<bucket>/<prefix>/<safe_user_id>__<safe_thread_id>__<sha256_16hex>.json
```

Each file contains `{"user_id", "thread_id", "session_id", "updated_at", "expires_at"}`. Pair with a GCS Object Lifecycle rule to auto-delete expired files.

```bash
pip install "ag-ui-geap[gcs]"
export AG_UI_GEAP_SESSION_STORE=gcs
export AG_UI_GEAP_SESSION_GCS_BUCKET=your-sessions-bucket
export AG_UI_GEAP_SESSION_GCS_PREFIX=sessions                     # optional; empty string writes to bucket root
export AG_UI_GEAP_SESSION_TTL_SECONDS=604800
```

#### 3. Redis / Cloud Memorystore (`redis`)
```bash
pip install "ag-ui-geap[redis]"
export AG_UI_GEAP_SESSION_STORE=redis
export AG_UI_GEAP_SESSION_REDIS_URL=redis://10.0.0.3:6379/0
export AG_UI_GEAP_SESSION_REDIS_PREFIX=ag_ui_geap:session
export AG_UI_GEAP_SESSION_TTL_SECONDS=604800
```

#### 4. Stateless (`stateless` — AG-UI `STATE_DELTA` Round-Trip)
Stores nothing on the server. On turn 1, the middleware emits an AG-UI `STATE_DELTA` setting `/_geap_session`; CopilotKit merges it into client state and sends it back in `RunAgentInput.state` on turn 2+. Set `AG_UI_GEAP_SESSION_STATELESS_SECRET` to HMAC-SHA256 sign tokens bound to `(user_id, thread_id)` so clients cannot forge or replay another user's session:

```bash
export AG_UI_GEAP_SESSION_STORE=stateless
export AG_UI_GEAP_SESSION_STATELESS_STATE_KEY=_geap_session       # optional (default: _geap_session)
export AG_UI_GEAP_SESSION_STATELESS_SECRET=replace-with-random-secret
```

#### 5. In-Memory (`memory` — Local Dev Default)
```bash
export AG_UI_GEAP_SESSION_STORE=memory
```

## End-User Identity & On-Behalf-Of (OBO) Authentication

Beyond service-to-service Cloud Run IAM/OIDC and ADC OAuth2, `ag-ui-geap` supports acting on behalf of the authenticated end user across all three hops:

### Case 1: Verified End-User Identity Propagation
- **Frontend (`frontend/app/api/copilotkit/route.ts`):** Extracts the authenticated user from Cloud Run IAP (`X-Goog-IAP-JWT-Assertion` with `iss`/`exp`/optional `IAP_JWT_AUDIENCE` validation, or `X-Goog-Authenticated-User-Email`), strips all inbound `X-Goog-*` / `X-Serverless-Authorization` and any browser-spoofed `X-Ag-Ui-User-Id` headers, and sets the server-verified `X-Ag-Ui-User-Id` header on the IAM-authenticated call to the middleware.
- **Middleware (`AG_UI_GEAP_USER_ID_HEADER`):** Prefers `X-Ag-Ui-User-Id` over `forwarded_props["user_id"]`, isolating sessions per verified user in `SessionStore` and Gemini Platform Agent Runtime. `AG_UI_GEAP_TRUST_FORWARDED_USER_ID` defaults to `false` so client-supplied `forwarded_props.user_id` is ignored unless explicitly opted in, and `AG_UI_GEAP_REQUIRE_USER_ID_HEADER=true` enforces HTTP `401` if the verified header is missing.

### Case 2: Delegated End-User OAuth2 (3LO & Ephemeral `temp:` Tokens)
- **Pattern A — Just-in-time ADK 3LO (`adk_request_credential`):** When an ADK tool emits `adk_request_credential`, `translator.py` redacts sensitive fields (`client_secret`, `access_token`, `refresh_token`) and emits a normalized `STATE_DELTA` at `/_auth_request` (`call_id`, `provider`, `authorization_uri`, `scopes`, `status: "pending"`). The CopilotKit frontend renders an OAuth2 consent card (`data-testid="oauth-consent-card"`), and resuming with an AG-UI `tool` message (or `forwardedProps.auth_response`) forwards the ADK `function_response` back to Agent Runtime and clears `/_auth_request`.
- **Pattern B — Ephemeral `temp:` User Access Token Pass-Through:** When a server-side OAuth layer attaches a short-lived user access token in `X-Ag-Ui-User-Access-Token` (configured via `AG_UI_UPSTREAM_USER_TOKEN_HEADER` on the frontend and kept separate from Cloud Run's `Authorization` OIDC header), the middleware passes it into `run_config.custom_metadata.state_delta` under a validated `temp:` key (`AG_UI_GEAP_USER_TOKEN_STATE_KEY=temp:user_access_token`) so ADK never persists it, and `translator.py` strips any `temp:*` keys from outbound AG-UI `STATE_DELTA` events.

## Deploying to Cloud Run (IAM Middleware + Org-Only IAP Frontend)

### Standalone Middleware (`ag-ui-geap deploy` CLI)

If you only want to deploy the middleware to Cloud Run for an existing ADK agent on Agent Runtime (no `Dockerfile` required — see [middleware/README.md](middleware/README.md)):

```bash
uvx "ag-ui-geap>=0.6.0" deploy \
  --project "$PROJECT_ID" \
  --region "$REGION" \
  --service ag-ui-geap-middleware \
  --mode geap \
  --resource-name "$RESOURCE_NAME" \
  --service-account "ag-ui-middleware@${PROJECT_ID}.iam.gserviceaccount.com" \
  --build-service-account "ag-ui-builder@${PROJECT_ID}.iam.gserviceaccount.com" \
  --invoker-sa "ag-ui-frontend@${PROJECT_ID}.iam.gserviceaccount.com"
```

Use `--build-service-account` (bare email or `projects/<project>/serviceAccounts/<email>`) on projects where `constraints/iam.automaticIamGrantsForDefaultServiceAccounts` disables automatic grants on the default Compute Engine service account. Grant the build service account [`roles/run.builder`](https://docs.cloud.google.com/run/docs/configuring/services/build-service-account) on the project and grant the deployer `roles/iam.serviceAccountUser` on the build and runtime service accounts.

### Full Stack (Middleware + CopilotKit Frontend)

Use [`deploy/deploy-cloud-run.sh`](deploy/deploy-cloud-run.sh) to deploy both Cloud Run services and wire up service-to-service OIDC IAM and native Cloud Run IAP. By default it deploys the middleware with `SESSION_STORE=firestore` (or override with `SESSION_STORE=gcs SESSION_GCS_BUCKET=...`, `SESSION_STORE=stateless`, etc., and set optional `BUILD_SERVICE_ACCOUNT` for least-privilege Cloud Build).

Put your configuration in `deploy/.env` (gitignored). `PROJECT_ID`, `ORG_DOMAIN`, and `RESOURCE_NAME` are required:

```bash
cp deploy/.env.example deploy/.env   # then edit deploy/.env
./deploy/deploy-cloud-run.sh
```

Variables exported in your shell override values in the file, and `ENV_FILE=path/to/file` points the script at a different file. You can also skip the file and pass everything inline:

```bash
PROJECT_ID=your-gcp-project \
REGION=us-central1 \
ORG_DOMAIN=your-domain.com \
RESOURCE_NAME="projects/<project-number>/locations/us-central1/reasoningEngines/<id>" \
SESSION_STORE=firestore \
SESSION_FIRESTORE_DATABASE="(default)" \
  ./deploy/deploy-cloud-run.sh
```

## Automated Testing & Post-Deploy QA

- **Middleware unit, session-store & OBO auth tests** (covers all 5 session backends, verified `X-Ag-Ui-User-Id` isolation, `adk_request_credential` 3LO redaction/resume, and ephemeral `temp:` OAuth2 token pass-through):
  ```bash
  cd middleware && .venv/bin/pytest -v
  ```
- **Agent unit tests**:
  ```bash
  cd agent/sgb7000 && .venv/bin/pytest tests/unit -v
  ```
- **Frontend lint & production build**:
  ```bash
  cd frontend && npm run lint && npm run build
  ```
- **IAP header-stripping, IAP JWT user-identity extraction & HTTP 401 error-banner regression tests** (self-contained against production Next.js):
  ```bash
  cd e2e && .venv/bin/pytest test_iap_and_error_resilience.py -v
  ```
- **Local Playwright E2E** (against local mock middleware + frontend):
  ```bash
  cd e2e && .venv/bin/pytest test_game_builder_e2e.py -v
  ```
- **Post-Deploy Cloud Run QA** (Managed Agent security gates + authenticated AG-UI happy path + Cloud Logging verification):
  ```bash
  cd e2e && .venv/bin/python run_managed_agent_qa.py \
    --project your-gcp-project \
    --frontend-url https://<your-frontend-url> \
    --middleware-url https://<your-middleware-url>
  ```
- **Cloud Browser E2E via Gemini Platform Computer Use Sandbox (CDP)**:
  ```bash
  cd e2e && .venv/bin/python run_in_computer_use.py \
    --project your-gcp-project \
    --location us-central1 \
    --service-account <sa-email> \
    --target-url https://<your-frontend-url>
  ```

## License

- **Source code** in this repository is licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).
- **Non-code assets** (documentation, diagrams, prose, and screenshots) are licensed under **Creative Commons Attribution 4.0 International (CC BY 4.0)** ([https://creativecommons.org/licenses/by/4.0/](https://creativecommons.org/licenses/by/4.0/)).
