# sgb7000 (Simple Game Builder 7000)

Reference **Google ADK (`AdkApp`)** agent project for [`ag-ui-geap`](../../README.md). `sgb7000` builds self-contained vanilla HTML5 + CSS + JavaScript arcade games with synthesized Web Audio API sound effects and publishes them to shared session state so the AG-UI middleware streams them directly to the CopilotKit stage.

## How It Integrates with `ag-ui-geap`

- **Shared reactive UI state (`publish_game` → `STATE_DELTA`):** In [`app/agent.py`](app/agent.py), `publish_game` writes the generated game payload to `tool_context.state["current_game"]`. ADK emits an `actions.state_delta` event, which `ag-ui-geap` translates into an AG-UI `STATE_DELTA` (`op: "add"`, `/current_game`) that mounts the game inside the frontend's sandboxed `<iframe srcDoc>`.
- **Per-turn model switching:** `_apply_requested_model` (`before_model_callback`) reads `run_config.custom_metadata["model"]` (or `state["selected_model"]`) against `ALLOWED_MODELS` (`gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`) so users can switch Gemini models from the UI header without redeploying the agent.
- **Built-in reasoning:** Configured with `BuiltInPlanner(thinking_config=ThinkingConfig(include_thoughts=True, thinking_level=ThinkingLevel.LOW))` so `ag-ui-geap` streams live `REASONING_*` blocks to CopilotKit.
- **Managed Agent Runtime entrypoint:** [`app/agent_engine_app.py`](app/agent_engine_app.py) exposes the standard `AdkApp(app=adk_definition)` object with zero AG-UI or CopilotKit dependencies inside the agent itself.

## Project Structure

```text
agent/sgb7000/
├── app/
│   ├── agent.py                 # root_agent, publish_game tool, and per-turn model callback
│   ├── agent_engine_app.py      # Standard AdkApp entrypoint for Gemini Platform Agent Runtime
│   ├── fast_api_app.py          # Local ADK / A2A / reasoning_engine HTTP server
│   └── app_utils/               # Shared session/artifact services, A2A routes, and adapter
├── deployment/terraform/        # Optional Terraform infrastructure templates (single-project)
├── tests/
│   ├── unit/test_sgb7000.py     # Offline unit tests (no LLM or cloud credentials required)
│   ├── integration/             # Live-LLM integration tests
│   └── eval/                    # Starter evaluation dataset & LLM-as-judge config
├── .env.example                 # Local development auth template (Gemini Platform ADC or AI Studio key)
└── pyproject.toml               # Python 3.11–3.13 dependencies
```

## Prerequisites

- **Python 3.11–3.13** and **[`uv`](https://docs.astral.sh/uv/getting-started/installation/)**
- **[`agents-cli`](https://google.github.io/agents-cli/guide/evaluation/)** (`uv tool install google-agents-cli`) for local playground, evals, and Agent Runtime deploys
- **[Google Cloud CLI](https://docs.cloud.google.com/sdk/docs/install-sdk)** for Gemini Platform ADC and deployment

## Offline Unit Tests (No Cloud Credentials)

```bash
cd agent/sgb7000
uv sync --dev
.venv/bin/pytest tests/unit -v
```

## Local Development & Live Tests (Requires Gemini Credentials)

Copy [`.env.example`](.env.example) to `.env` (gitignored) and configure either Gemini Platform ADC (`GOOGLE_GENAI_USE_ENTERPRISE=true`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION=global`, with `gcloud auth application-default login`) or a Google AI Studio key (`GEMINI_API_KEY`):

```bash
cd agent/sgb7000
cp .env.example .env   # edit .env with your project ID or GEMINI_API_KEY
```

Then launch the interactive local playground or run live integration tests / evaluations:

```bash
# Local web playground (calls live Gemini models)
agents-cli playground

# Live-LLM integration test (calls Gemini API using .env credentials)
uv run pytest tests/integration/test_agent.py -v

# Starter game-builder evaluation dataset (see tests/eval/datasets/README.md)
agents-cli eval run
```

## Deployment

Deploy `sgb7000` to **Google Cloud Gemini Platform Agent Runtime** (requires authenticated `gcloud` CLI, linked billing, and enabled Vertex AI / Gemini Platform APIs):

```bash
cd agent/sgb7000
gcloud config set project <your-gcp-project-id>
agents-cli deploy
```

`agents-cli deploy` prints the deployed `ReasoningEngine` resource name:

```text
projects/<project-number>/locations/<region>/reasoningEngines/<engine-id>
```

Pass that resource name as `RESOURCE_NAME` (or `--resource-name`) when running `ag-ui-geap serve`, `ag-ui-geap deploy`, or `deploy/deploy-cloud-run.sh` in the [root README](../../README.md#deploying-to-cloud-run).

## Observability & A2A

- Built-in OpenTelemetry instrumentation exports traces and logs to Cloud Trace, Cloud Logging, and BigQuery when deployed.
- Supports the [A2A Protocol](https://a2a-protocol.org/) and can be inspected with the [A2A Inspector](https://github.com/a2aproject/a2a-inspector).
