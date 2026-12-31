# ag-ui-geap

AG-UI protocol middleware that connects Google ADK agents deployed to managed Agent Runtime on Google Cloud Gemini Platform\* to CopilotKit and other AG-UI frontends.

> **Disclaimer:** This code is provided "as-is" as a demonstration only. It is not a Google product or service, and Google offers no support, warranties, or liability for it. Whoever chooses to use it accepts all responsibility for its implementation, use, and maintenance. The views expressed here are solely the author's own.

## Why

Agent Runtime serves your ADK agent behind its own `:query` and `:streamQuery` endpoints and its own event format. The `ag-ui-adk` adapter runs an ADK agent object in-process, so it cannot call an agent that is already deployed to Agent Runtime, and pointing a browser straight at Agent Runtime would mean exposing Google Cloud credentials. `ag-ui-geap` runs as a small FastAPI service (for example on Cloud Run) that speaks AG-UI to your frontend and calls Agent Runtime with Application Default Credentials, leaving your agent untouched.

## Features

- Translates Agent Runtime SSE frames into AG-UI `RUN_*`, `REASONING_*`, `TEXT_MESSAGE_*`, `TOOL_CALL_*`, `STEP_*`, and RFC 6902 `add` `STATE_DELTA` events, deduplicating partial and aggregated ADK frames and sanitizing unexpected exceptions by default.
- Pluggable session mapping: Firestore (default or named database), Cloud Storage, Redis, stateless (HMAC-signed AG-UI state), or in-memory.
- Verified end-user identity propagation, ADK OAuth2 credential request/response secret redaction, and ephemeral `temp:` access-token pass-through.
- Mock mode for local development with no cloud dependencies.

## Install

```bash
pip install ag-ui-geap                 # core
pip install "ag-ui-geap[firestore]"    # extras: firestore, gcs, redis, all-stores
```

Requires Python 3.11+.

## Quickstart

Run locally against the built-in mock runtime (zero cloud credentials):

```bash
ag-ui-geap serve --mode mock --port 8080
```

Run locally against a deployed agent (requires `pip install "ag-ui-geap[firestore]"`, Application Default Credentials, an existing Firestore Native database, `roles/aiplatform.user`, and `roles/datastore.user`; omit `--session-store firestore` to use `memory` locally):

```bash
ag-ui-geap serve \
  --mode geap \
  --resource-name "projects/<project-number>/locations/us-central1/reasoningEngines/<id>" \
  --session-store firestore \
  --port 8080
```

Deploy directly to Cloud Run without writing a `Dockerfile` (requires authenticated `gcloud` CLI, enabled Cloud Run / Cloud Build / Artifact Registry / Vertex AI / Firestore APIs, and `roles/aiplatform.user` + `roles/datastore.user` on the runtime service account):

```bash
ag-ui-geap deploy \
  --project your-gcp-project \
  --region us-central1 \
  --service ag-ui-geap-middleware \
  --resource-name "projects/<project-number>/locations/us-central1/reasoningEngines/<id>" \
  --session-store firestore \
  --firestore-database "(default)" \
  --service-account "ag-ui-middleware@your-gcp-project.iam.gserviceaccount.com" \
  --build-service-account "ag-ui-builder@your-gcp-project.iam.gserviceaccount.com" \
  --invoker-sa "ag-ui-frontend@your-gcp-project.iam.gserviceaccount.com"
```

Pass `--dry-run` to preview the generated `Dockerfile` and `gcloud` command without deploying.

**Least-privilege builds (`--build-service-account`):** On projects where `constraints/iam.automaticIamGrantsForDefaultServiceAccounts` is enforced, the default Compute Engine service account has no IAM roles and `gcloud run deploy --source` fails during Cloud Build. Pass `--build-service-account` with either a bare service account email (normalized to `projects/<sa-project>/serviceAccounts/<email>`, supporting both same-project and cross-project accounts) or a full `projects/<project>/serviceAccounts/<email>` resource name. Grant the build service account [`roles/run.builder`](https://docs.cloud.google.com/run/docs/configuring/services/build-service-account) on the project and grant the deployer `roles/iam.serviceAccountUser` on the build (and runtime) service accounts.

## Connect a CopilotKit Frontend

The service exposes `POST /agent` (AG-UI `RunAgentInput` in, AG-UI SSE out) and `GET /healthz`. Point a CopilotKit `HttpAgent` at `/agent`:

```ts
import { CopilotRuntime, ExperimentalEmptyAdapter, copilotRuntimeNextJSAppRouterEndpoint } from "@copilotkit/runtime";
import { HttpAgent } from "@ag-ui/client";

const runtime = new CopilotRuntime({
  agents: {
    myAgent: new HttpAgent({
      url: process.env.AG_UI_MIDDLEWARE_URL ?? "http://127.0.0.1:8080/agent",
      headers: idToken ? { Authorization: `Bearer ${idToken}` } : {},
    }),
  },
  forwardHeaders: {
    deny: ["authorization", "x-serverless-authorization", "x-ag-ui-user-id", "x-ag-ui-user-access-token"],
    denyPrefixes: ["x-goog-", "x-cloud-", "x-forwarded-"],
  },
});
```

Or embed the FastAPI app in your own Python service:

```python
from ag_ui_geap import FirestoreSessionStore, Settings, create_app

app = create_app(
    settings=Settings(
        mode="geap",
        resource_name="projects/123/locations/us-central1/reasoningEngines/456",
        session_store="firestore",
    ),
    session_store=FirestoreSessionStore(collection="ag_ui_geap_sessions"),
)
```

## Configuration

Settings are read from environment variables prefixed with `AG_UI_GEAP_` (loading a `.env` file is opt-in via `Settings(_env_file=".env")`).

| Variable | Default | Purpose |
|---|---|---|
| `AG_UI_GEAP_MODE` | `geap` | `geap` to call Agent Runtime, `mock` for local development |
| `AG_UI_GEAP_RESOURCE_NAME` | | Full `ReasoningEngine` resource name |
| `AG_UI_GEAP_ALLOWED_MODELS` | `["gemini-3.8-flash","gemini-4-hydrogen","gemini-4-neon","gemini-4-carbon"]` | Allowlisted per-turn model override IDs (set `["*"]` to forward any model ID) |
| `AG_UI_GEAP_EXPOSE_ERROR_DETAILS` | `false` | Keep unexpected exception details in server logs only (`true` streams raw exception text in `RUN_ERROR`) |
| `AG_UI_GEAP_CORS_ALLOW_ORIGINS` | `[]` | Explicit CORS origins (disabled by default) |
| `AG_UI_GEAP_SESSION_STORE` | `memory` | `memory`, `firestore`, `gcs`, `redis`, or `stateless` |
| `AG_UI_GEAP_SESSION_FIRESTORE_DATABASE` | `(default)` | Firestore database ID |
| `AG_UI_GEAP_SESSION_GCS_BUCKET` | | Bucket for the `gcs` store |
| `AG_UI_GEAP_SESSION_REDIS_URL` | | Redis URL for the `redis` store |
| `AG_UI_GEAP_SESSION_STATELESS_SECRET` | | HMAC secret for the `stateless` store |
| `AG_UI_GEAP_TRUST_FORWARDED_USER_ID` | `false` | Ignore client-supplied `forwardedProps.user_id` unless explicitly enabled |
| `AG_UI_GEAP_REQUIRE_USER_ID_HEADER` | `false` | Return HTTP 401 when the verified user header is missing |

See `ag_ui_geap.config.Settings` for the full list.

## More

The [GitHub repository](https://github.com/sergiu12/ag-ui-geap) has a full reference app (a CopilotKit frontend and an ADK agent), a Cloud Run deployment script with IAP and service-to-service IAM, and end-to-end tests.

\*Gemini Platform was formerly known as Gemini Enterprise Agent Platform (GEAP) and Vertex AI.

## License

Apache-2.0
