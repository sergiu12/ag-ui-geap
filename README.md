# ag-ui-geap: Connect ADK Agents on Google Cloud Gemini Platform Agent Runtime to CopilotKit via AG-UI (v0.7.0)

> [!CAUTION]
> **Disclaimer**
>
> <small>This code is provided "as-is" as a demonstration only to illustrate a potential solution. The code does not constitute a Google product or service of any kind, and Google offers no support, warranties, or liability of any kind with its regard. Whoever chooses to use this code accepts all responsibility related to it, including for its implementation, use, and ongoing maintenance. For the avoidance of doubt, this code is not eligible for the Google Open Source Software Vulnerability Rewards Program.</small>
>
> <small>The views and opinions expressed in this repository are solely my own.</small>

A lightweight **AG-UI protocol middleware** (`pip install ag-ui-geap`) and full-stack reference app connecting standard **Google ADK (`AdkApp`)** agents deployed to **Google Cloud Gemini Platform** (fka Gemini Enterprise Agent Platform / GEAP and Vertex AI) Agent Runtime with **CopilotKit (v1.50+ with `/v2` React hooks)** frontends — without wrapping FastAPI or `ag_ui_adk` inside the managed Agent Runtime.

**What is Agent Runtime?** [Agent Runtime](https://docs.cloud.google.com/gemini/platform/build/runtime) (formerly Vertex AI Agent Engine) is the managed runtime on Gemini Platform for deploying, operating, and scaling agents built with ADK, LangChain, LangGraph, or other frameworks. It handles serving infrastructure, autoscaling, IAM, and VPC Service Controls, and exposes each deployed agent as a `ReasoningEngine` resource with `:query` and `:streamQuery` endpoints. *(Package and environment variable names retain the `geap` prefix for compatibility with the former Gemini Enterprise Agent Platform name.)*

![sgb7000 Game Builder UI showing live Gemini 4 Neon streaming thoughts, a published Neon Paddle Pong tool progress card, and a playable HTML5 Canvas + Web Audio game stage](docs/game-builder-ui.png)

*Reference UI (`sgb7000`): CopilotKit split-screen chat streaming live model thoughts, `publish_game` tool progress cards, and a playable vanilla JS + Web Audio game rendered via AG-UI `STATE_DELTA`.*

## Highlights

- **Zero-Dockerfile CLI (`ag-ui-geap serve` & `ag-ui-geap deploy`)**: Run locally or deploy the middleware straight to Cloud Run with `uvx "ag-ui-geap>=0.7.0" deploy`, including least-privilege `--build-service-account` and named `--firestore-database` support.
- **Native ADK SSE → AG-UI Translation**: Maps `:streamQuery?alt=sse` frames into AG-UI `RUN_*`, `REASONING_*`, `TOOL_CALL_*`, `STEP_*`, `TEXT_MESSAGE_*`, and RFC 6902 `add` `STATE_DELTA` events, deduplicating ADK partial + aggregated final chunks and sanitizing unhandled upstream errors.
- **Pluggable Multi-Replica Session Mapping**: Decouples lightweight `(user_id, thread_id) -> session_id` lookup from Agent Runtime history across **Firestore** (recommended Cloud Run default), **Cloud Storage JSON files**, **Redis / Memorystore**, **Stateless HMAC-signed `STATE_DELTA`**, and **In-Memory**.
- **3-Hop Identity & Delegated OAuth2 (OBO)**: Propagates Cloud Run IAP end-user identity with spoof protection, redacts secrets in both `adk_request_credential` calls and responses, passes ephemeral user tokens strictly into ADK `temp:` state, and strips inbound IAP `X-Serverless-Authorization` headers on the frontend-to-middleware hop.

## Why This Exists

When deploying an ADK agent to managed **Gemini Platform Agent Runtime** (`ReasoningEngine`), Google Cloud wraps your Python `AdkApp` inside its own serving harness (`:query` and `:streamQuery?alt=sse`). Wrapping an ADK agent inside an external FastAPI/ASGI adapter (such as `ag_ui_adk`) breaks managed runtime serialization, while pointing a browser directly at Agent Runtime fails because Agent Runtime does not natively speak AG-UI SSE and requires Google Cloud OAuth2 bearer tokens.

**Why `ag_ui_adk` alone is not enough:** `ag_ui_adk` runs an ADK agent object in-process, so it cannot call an agent already deployed to Agent Runtime. Without a bridge, you either self-host the agent on Cloud Run (giving up Agent Runtime's managed session history, autoscaling, and `agents-cli` deploys) or expose Google Cloud credentials to the browser. `ag-ui-geap` keeps the agent untouched on Agent Runtime and all Google Cloud credentials on the server:

![AG-UI Middleware Architecture & Runtime Deployment Topology showing End-User Endpoint (Browser), Google Cloud Run (Frontend Service with Org-Only IAP and AG-UI Middleware with IAM Only), Session Mapping Persistence (Firestore, GCS JSON Files, Redis, Stateless/Memory), and Gemini Platform Managed Agent Runtime](docs/architecture.png)

*Deployment topology & protocol translation overview — also available as a [scalable vector SVG](docs/architecture.svg).*

<details>
<summary>View as Mermaid diagram (vertical layout)</summary>

```mermaid
flowchart TD
    subgraph Client["End-User Endpoint (Browser)"]
        UI["CopilotKit UI\nNext.js + React (/v2 hooks)\nReasoning, tool cards & game iframe"]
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

## Choose Your Path

| Goal | What Runs Where | Cloud Credentials Needed | Start Here |
| --- | --- | --- | --- |
| **Try the full UI in 60 seconds (zero cloud)** | Local mock middleware + local Next.js UI | None | [Quickstart (Local Mock Mode)](#quickstart-local-mock-mode--zero-cloud-dependencies) |
| **Bridge an existing ADK agent on Agent Runtime** | Standalone Cloud Run middleware (`uvx ag-ui-geap deploy`) + your frontend | `gcloud` + GCP project + deployed `ReasoningEngine` | [Option A: Standalone Middleware](#option-a-standalone-middleware-ag-ui-geap-deploy--bring-your-own-frontend) |
| **Deploy the full reference stack (`sgb7000` + IAP UI)** | Agent Runtime + 2 Cloud Run services (IAM middleware + IAP frontend) | `gcloud` + `gcloud beta` + GCP project + Workspace domain (or user email) | [Deploy `agent/sgb7000`](agent/sgb7000/README.md#deployment) → [Option B: Full Reference Stack](#option-b-full-reference-stack-middleware--org-only-iap-frontend) |

## Under the Hood: ADK SSE → AG-UI Translation & Cloud Run Gotchas

### ADK-to-AG-UI Event Mapping ([`translator.py`](middleware/src/ag_ui_geap/translator.py))

| Upstream ADK / Agent Runtime Frame | Emitted AG-UI SSE Event(s) | Key Detail |
| --- | --- | --- |
| `content.parts[].thought == true` | `REASONING_START` → `REASONING_MESSAGE_*` → `REASONING_END` | Streams `partial: true` deltas and suppresses the duplicate final aggregated thought chunk |
| `content.parts[].text` | `TEXT_MESSAGE_START` → `TEXT_MESSAGE_CONTENT` → `TEXT_MESSAGE_END` | Deduplicates ADK's final aggregated text frame after streamed partials |
| `content.parts[].function_call` | `STEP_STARTED` → `TOOL_CALL_START` / `ARGS` / `END` | Emits once on the final frame (skips duplicate partial `function_call` frames) |
| `content.parts[].function_response` | `TOOL_CALL_RESULT` → `STEP_FINISHED` | Redacts secret keys on `adk_request_credential` responses and clears `/_auth_request` |
| `adk_request_credential` call | Redacted `TOOL_CALL_*` + `STATE_DELTA` (`op: "add"`, `/_auth_request`) | Strips `client_secret`, `access_token`, `refresh_token`, `id_token`, `api_key` before reaching browsers |
| `actions.state_delta` | `STATE_DELTA` with RFC 6902 `"op": "add"` | Uses `add` (not `replace`) so `@ag-ui/client` accepts first-time keys; strips all `temp:*` keys outbound |
| `errorCode` / `error_code` / exceptions | `RUN_ERROR` | Forwards explicit model/runtime error frames; sanitizes unexpected exceptions unless `AG_UI_GEAP_EXPOSE_ERROR_DETAILS=true` |

### Connect Your Own CopilotKit Frontend

Point a CopilotKit `HttpAgent` at the middleware's `/agent` endpoint from a server-side route (for example, Next.js App Router). On Cloud Run behind IAP, **strip inbound `X-Serverless-Authorization` and `X-Goog-*` headers** before attaching your OIDC ID token — Cloud Run prioritizes `X-Serverless-Authorization` over `Authorization`, so forwarding the frontend's IAP token causes silent `401` responses from the IAM-protected middleware (see [`frontend/app/api/copilotkit/route.ts`](frontend/app/api/copilotkit/route.ts) for the complete BFF implementation):

```ts
import { CopilotRuntime, ExperimentalEmptyAdapter, copilotRuntimeNextJSAppRouterEndpoint } from "@copilotkit/runtime";
import { HttpAgent } from "@ag-ui/client";

const agent = new HttpAgent({
  url: process.env.AG_UI_MIDDLEWARE_URL ?? "http://127.0.0.1:8080/agent",
  headers: idToken ? { Authorization: `Bearer ${idToken}` } : {},
});

const runtime = new CopilotRuntime({
  agents: { sgb7000: agent },
  forwardHeaders: {
    deny: ["authorization", "x-serverless-authorization", "x-ag-ui-user-id", "x-ag-ui-user-access-token"],
    denyPrefixes: ["x-goog-", "x-cloud-", "x-forwarded-"],
  },
});
```

## Repository Structure

```text
ag-ui-geap/
├── middleware/          # Core FastAPI AG-UI middleware & CLI published on PyPI (middleware/README.md)
├── agent/sgb7000/       # Standard ADK agent project (sgb7000) building vanilla JS + Web Audio games (agent/sgb7000/README.md)
├── frontend/            # Next.js 16 + CopilotKit (/v2 hooks) UI with sandboxed game stage & error banners
├── deploy/              # Cloud Run deployment script (deploy/deploy-cloud-run.sh) & deploy/.env.example
├── docs/                # Architecture diagrams & UI screenshot
└── e2e/                 # Playwright E2E, IAP header/error resilience tests, & post-deploy Cloud Run QA
```

See also: [middleware/README.md](middleware/README.md), [agent/sgb7000/README.md](agent/sgb7000/README.md), [CHANGELOG.md](CHANGELOG.md), and [SECURITY.md](SECURITY.md).

## Quickstart (Local Mock Mode — Zero Cloud Dependencies)

Runs entirely locally with deterministic mock ADK streams (no Google Cloud account, API key, or billing required).

### 1. Start the AG-UI Middleware (Terminal 1)

Requires Python 3.11+.

```bash
cd middleware
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ag-ui-geap serve --mode mock --port 8080
```

### 2. Start the CopilotKit Frontend (Terminal 2, from repo root)

Requires Node.js 20.9+ (Next.js 16).

```bash
cd frontend
npm install
AG_UI_MIDDLEWARE_URL=http://127.0.0.1:8080/agent npm run dev
```

Open `http://localhost:3000` and try two built-in mock flows:
- **Game builder (`STATE_DELTA` + reasoning + tool card):** ask *"Build a neon Pong game"* (pick any Gemini 3.8 Flash / Gemini 4 model in the header dropdown; `sgb7000` runs with Gemini thinking enabled at `ThinkingLevel.LOW`).
- **Redacted 3LO OAuth2 consent card:** type *"Connect Drive"* to see `adk_request_credential` translated into `/_auth_request` with secrets stripped.

## Connecting Locally to a Deployed Agent Runtime (`AdkApp`)

Runs the middleware locally while calling a live deployed agent on Gemini Platform Agent Runtime (requires Application Default Credentials via `gcloud auth application-default login` and `roles/aiplatform.user` on the target Google Cloud project).

1. Deploy the `agent/sgb7000` ADK agent project (or use any existing ADK `AdkApp` deployed to Agent Runtime) and copy its `ReasoningEngine` resource name — see [`agent/sgb7000/README.md#deployment`](agent/sgb7000/README.md#deployment).
2. Run the middleware pointed at your deployed resource (from `middleware/` with `.venv` active):

```bash
ag-ui-geap serve \
  --mode geap \
  --resource-name "projects/<project-number>/locations/us-central1/reasoningEngines/<id>" \
  --port 8080
```

3. Start the frontend in Terminal 2 (same command as Quickstart Step 2) and open `http://localhost:3000`.

## Session Mapping Persistence Options

Gemini Platform Agent Runtime already persists full conversation history and ADK session state. The middleware stores only a lightweight lookup mapping:

```text
(user_id, ag_ui_thread_id)  ──▶  geap_session_id
```

On Cloud Run with multiple replicas or scale-to-zero restarts, an in-memory map loses this link and starts a fresh Agent Runtime session mid-conversation. Configure `AG_UI_GEAP_SESSION_STORE`:

| Backend (`AG_UI_GEAP_SESSION_STORE`) | Optional Extra | Multi-Replica Safe | Infra Required | Best For |
| --- | --- | --- | --- | --- |
| **`firestore`** *(Recommended for Cloud Run)* | `pip install "ag-ui-geap[firestore]"` | Yes | Firestore Native DB (serverless, no VPC) | Multi-replica Cloud Run deployments |
| **`gcs`** | `pip install "ag-ui-geap[gcs]"` | Yes | Existing GCS bucket (`roles/storage.objectUser`) | Zero-database persistence using JSON files |
| **`redis`** | `pip install "ag-ui-geap[redis]"` | Yes | Memorystore / Redis (VPC) | Existing Redis / Memorystore instances |
| **`stateless`** | None (built-in) | Yes | None | Zero-storage / ephemeral deployments |
| **`memory`** *(Local Dev Default)* | None (built-in) | No (single instance) | None | Local mock dev or `--max-instances=1` |

### Why `firestore` is the recommended Cloud Run default

- **Serverless & zero-VPC**: Works from Cloud Run via Application Default Credentials without a Serverless VPC Access connector.
- **Strongly consistent point lookups**: One small document per conversation thread with an `expires_at` timestamp compatible with Firestore native TTL policies.
- `ag-ui-geap deploy` and `deploy/deploy-cloud-run.sh` default to `firestore`, while local `Settings()` defaults to `memory` for zero-cloud quickstarts.

<details>
<summary>Session store configuration examples (Firestore, GCS, Redis, Stateless, Memory)</summary>

#### 1. Firestore (Recommended for Cloud Run)
Requires an existing Firestore database in **Native mode** (`(default)` or a named database ID) and `roles/datastore.user` on the middleware service account:

```bash
pip install "ag-ui-geap[firestore]"
export AG_UI_GEAP_SESSION_STORE=firestore
export AG_UI_GEAP_SESSION_FIRESTORE_PROJECT=your-gcp-project      # optional, defaults to AG_UI_GEAP_PROJECT / ADC
export AG_UI_GEAP_SESSION_FIRESTORE_DATABASE="(default)"          # optional, any named Firestore DB ID
export AG_UI_GEAP_SESSION_FIRESTORE_COLLECTION=ag_ui_geap_sessions
export AG_UI_GEAP_SESSION_TTL_SECONDS=604800                      # 7 days (0 disables TTL)
```

#### 2. Google Cloud Storage (`gcs` — JSON Files, Filename as Key)
Stores one JSON file per mapping (`gs://<bucket>/<prefix>/<safe_user_id>__<safe_thread_id>__<sha256_16hex>.json`). Requires `roles/storage.objectUser` on the bucket; pair with a GCS Object Lifecycle rule to expire old files:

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
Stores nothing on the server. Turn 1 emits a `STATE_DELTA` (`op: "add"`) setting `/_geap_session`; CopilotKit returns it in `RunAgentInput.state` on turn 2+. Set `AG_UI_GEAP_SESSION_STATELESS_SECRET` to HMAC-SHA256 sign tokens bound to `(user_id, thread_id)`:

```bash
export AG_UI_GEAP_SESSION_STORE=stateless
export AG_UI_GEAP_SESSION_STATELESS_STATE_KEY=_geap_session       # optional (default: _geap_session)
export AG_UI_GEAP_SESSION_STATELESS_SECRET=replace-with-random-secret
```

#### 5. In-Memory (`memory` — Local Dev Default)
```bash
export AG_UI_GEAP_SESSION_STORE=memory
```

</details>

## End-User Identity & On-Behalf-Of (OBO) Authentication

Beyond service-to-service Cloud Run IAM/OIDC and ADC OAuth2, `ag-ui-geap` supports acting on behalf of the authenticated end user across all three hops:

### Case 1: Verified End-User Identity Propagation
- **Frontend ([`frontend/app/api/copilotkit/route.ts`](frontend/app/api/copilotkit/route.ts)):** Extracts the user identity from Cloud Run native IAP (`X-Goog-IAP-JWT-Assertion` with `iss`/`exp`/optional `IAP_JWT_AUDIENCE` checks, or `X-Goog-Authenticated-User-Email`), strips all inbound `X-Goog-*` / `X-Serverless-Authorization` and any browser-spoofed `X-Ag-Ui-User-Id` headers, and sets the server-verified `X-Ag-Ui-User-Id` header on the IAM-authenticated call to the middleware.
  - **Trust boundary note:** The reference route validates JWT claims without verifying ES256 JWKS signatures in-process; it relies on deploying the frontend with `--iap --no-allow-unauthenticated` and granting `roles/run.invoker` **only** to the IAP service agent so IAP overwrites those headers at the edge.
- **Middleware (`AG_UI_GEAP_USER_ID_HEADER`):** Prefers `X-Ag-Ui-User-Id` over `forwarded_props["user_id"]`, isolating sessions per verified user in `SessionStore` and Agent Runtime. `AG_UI_GEAP_TRUST_FORWARDED_USER_ID` defaults to `false`, and `AG_UI_GEAP_REQUIRE_USER_ID_HEADER=true` returns HTTP `401` if the verified header is missing.

### Case 2: Delegated End-User OAuth2 (3LO & Ephemeral `temp:` Tokens)
- **Pattern A — Just-in-time ADK 3LO (`adk_request_credential`):** When an ADK tool emits `adk_request_credential`, `translator.py` redacts sensitive fields (`client_secret`, `access_token`, `refresh_token`, `id_token`, `api_key`) in both the outbound call args and tool response, and emits a normalized `STATE_DELTA` (`op: "add"`) at `/_auth_request`. The frontend renders an OAuth2 consent card (`data-testid="oauth-consent-card"`), and resuming with an AG-UI `tool` message (or `forwardedProps.auth_response`) forwards the ADK `function_response` back to Agent Runtime and clears `/_auth_request`.
- **Pattern B — Ephemeral `temp:` User Access Token Pass-Through:** When a server-side OAuth layer attaches a short-lived user access token in `X-Ag-Ui-User-Access-Token` (configured via `AG_UI_UPSTREAM_USER_TOKEN_HEADER` on the frontend and kept separate from Cloud Run's `Authorization` OIDC header), the middleware passes it into `run_config.custom_metadata.state_delta` under a validated `temp:` key (`AG_UI_GEAP_USER_TOKEN_STATE_KEY=temp:user_access_token`) so ADK never persists it, and `translator.py` strips all `temp:*` keys from outbound `STATE_DELTA` events.

## Deploying to Cloud Run

Choose **either Option A** (standalone middleware for your own frontend) **or Option B** (full reference stack including the CopilotKit IAP frontend). Both target `ag-ui-geap-middleware` by default, so running both in the same project will overwrite the first service unless you customize the service name.

### Cloud Prerequisites

1. **CLI & Auth:** Authenticated [`gcloud` CLI](https://docs.cloud.google.com/sdk/docs/install-sdk) (`gcloud beta` required for Option B's `--iap` and `gcloud beta iap web` commands) and [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (for `uvx` in Option A).
2. **Enabled Google Cloud APIs** on your target Google Cloud project:
   ```bash
   gcloud services enable \
     run.googleapis.com \
     cloudbuild.googleapis.com \
     artifactregistry.googleapis.com \
     aiplatform.googleapis.com \
     firestore.googleapis.com \
     iap.googleapis.com \
     --project "$PROJECT_ID"
   ```
3. **Deployed ADK Agent (`RESOURCE_NAME`):** An existing `ReasoningEngine` resource name (e.g., from deploying [`agent/sgb7000`](agent/sgb7000/README.md#deployment)).
4. **Firestore Native Database** (when using the default `firestore` session store): create `(default)` or a named Firestore database in Native mode (`gcloud firestore databases create --project "$PROJECT_ID" --location "$REGION"`).
5. **Service Accounts & IAM Roles:**
   - **Middleware runtime SA:** `roles/aiplatform.user` (invoke Agent Runtime) + `roles/datastore.user` (Firestore session store; or `roles/storage.objectUser` for `gcs`).
   - **Build SA (recommended on org-hardened projects with `constraints/iam.automaticIamGrantsForDefaultServiceAccounts`):** [`roles/run.builder`](https://docs.cloud.google.com/run/docs/configuring/services/build-service-account) on the project, and grant the deployer `roles/iam.serviceAccountUser` on the build and runtime SAs.
   - **Frontend IAP access (Option B):** `ORG_DOMAIN` grants `domain:<ORG_DOMAIN>` via Google Workspace / Cloud Identity. On personal Gmail projects without an organization, grant `user:you@gmail.com` via `gcloud beta iap web add-iam-policy-binding` instead.

### Option A: Standalone Middleware (`ag-ui-geap deploy` — bring your own frontend)

Deploys `ag-ui-geap` directly to Cloud Run from PyPI with no `Dockerfile` required (see [middleware/README.md](middleware/README.md)). Preview the generated `Dockerfile` and `gcloud` command first with `--dry-run`:

```bash
export PROJECT_ID="your-gcp-project"
export REGION="us-central1"
export RESOURCE_NAME="projects/<project-number>/locations/us-central1/reasoningEngines/<id>"

# Preview without deploying (--dry-run); remove --dry-run to deploy
uvx "ag-ui-geap>=0.7.0" deploy \
  --project "$PROJECT_ID" \
  --region "$REGION" \
  --service ag-ui-geap-middleware \
  --mode geap \
  --resource-name "$RESOURCE_NAME" \
  --session-store firestore \
  --firestore-database "(default)" \
  --service-account "ag-ui-middleware@${PROJECT_ID}.iam.gserviceaccount.com" \
  --build-service-account "ag-ui-builder@${PROJECT_ID}.iam.gserviceaccount.com" \
  --invoker-sa "ag-ui-frontend@${PROJECT_ID}.iam.gserviceaccount.com" \
  --dry-run
```

If your ADK agent uses models outside the default allowlist, pass `--env 'AG_UI_GEAP_ALLOWED_MODELS=["gemini-2.5-flash","gemini-4-neon"]'` (or `["*"]`).

### Option B: Full Reference Stack (Middleware + Org-Only IAP Frontend)

Use [`deploy/deploy-cloud-run.sh`](deploy/deploy-cloud-run.sh) to deploy both Cloud Run services (`ag-ui-geap-middleware` with IAM + `ag-ui-geap-frontend` with native Cloud Run IAP) and wire up service-to-service OIDC IAM.

Configure [`deploy/.env.example`](deploy/.env.example) → `deploy/.env` (gitignored). `PROJECT_ID`, `ORG_DOMAIN`, and `RESOURCE_NAME` are required; optional `BUILD_SERVICE_ACCOUNT`, `MIDDLEWARE_SERVICE_ACCOUNT`, and `FRONTEND_SERVICE_ACCOUNT` support least-privilege org-hardened projects:

```bash
cp deploy/.env.example deploy/.env   # edit deploy/.env with your values
./deploy/deploy-cloud-run.sh
```

Variables exported in your shell override values in `deploy/.env`, and `ENV_FILE=path/to/file` points the script at a different file.

## Automated Testing & Post-Deploy QA

### Offline / Local Checks (No Cloud Credentials)

- **Middleware unit, CLI, session-store & OBO auth tests** (uses the `.venv` from Quickstart Step 1):
  ```bash
  cd middleware && .venv/bin/ruff check src tests && .venv/bin/mypy src && .venv/bin/pytest -v
  ```
- **Agent unit tests** (requires `uv`):
  ```bash
  cd agent/sgb7000 && uv sync --dev && .venv/bin/pytest tests/unit -v
  ```
- **Frontend lint, typecheck & production build**:
  ```bash
  cd frontend && npm install && npm run lint && npm run typecheck && npm run build
  ```
- **Playwright E2E & IAP header-stripping / HTTP 401 error-banner tests** (one-time `e2e/.venv` + Chromium install; `test_iap_and_error_resilience.py` requires `frontend` `npm run build` above):
  ```bash
  cd e2e && uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -e . && .venv/bin/playwright install chromium
  .venv/bin/pytest test_iap_and_error_resilience.py -v
  # With Quickstart mock middleware + frontend running on :8080 and :3000:
  .venv/bin/pytest test_game_builder_e2e.py -v
  ```

### Post-Deploy Cloud QA (Requires Deployed Services, GCP ADC & Live APIs)

- **Cloud Run security gates, live authenticated AG-UI happy path & Cloud Logging check** (requires ADC + `roles/run.invoker` on the middleware + `roles/logging.viewer`; calls the live LLM on Agent Runtime; add `--use-managed-agent --org-domain "$ORG_DOMAIN"` to also run the optional Gemini Platform Managed Agent gate):
  ```bash
  cd e2e && .venv/bin/python run_managed_agent_qa.py \
    --project "$PROJECT_ID" \
    --frontend-url "https://<your-frontend-url>" \
    --middleware-url "https://<your-middleware-url>"
  ```
- **Cloud Browser E2E via Gemini Platform Computer Use Sandbox (CDP)** (provisions a billable Computer Use sandbox and drives a non-IAP / test-accessible `--target-url` over CDP; requires ADC + `roles/aiplatform.user` and a service account for CDP header signing):
  ```bash
  cd e2e && .venv/bin/python run_in_computer_use.py \
    --project "$PROJECT_ID" \
    --location "$REGION" \
    --agent-engine-name "$RESOURCE_NAME" \
    --service-account "<sa-email>" \
    --target-url "https://<your-non-iap-target-url>"
  ```

## License

- **Source code** in this repository is licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).
- **Non-code assets** (documentation, diagrams, prose, and screenshots) are licensed under **Creative Commons Attribution 4.0 International (CC BY 4.0)** ([https://creativecommons.org/licenses/by/4.0/](https://creativecommons.org/licenses/by/4.0/)).
