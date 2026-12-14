"use client";

import { useEffect, useState } from "react";
import {
  CopilotChat,
  useAgent,
  useDefaultRenderTool,
} from "@copilotkit/react-core/v2";
import { BuiltGame, GameStage } from "@/components/game-stage";

interface AuthRequestState {
  call_id?: string;
  provider?: string;
  authorization_uri?: string;
  scopes?: string[];
  status?: string;
}

interface GameBuilderState {
  current_game?: BuiltGame | null;
  selected_model?: string;
  _auth_request?: AuthRequestState | null;
}

const MODEL_OPTIONS = [
  { id: "gemini-3.8-flash", label: "Gemini 3.8 Flash" },
  { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen" },
  { id: "gemini-4-neon", label: "Gemini 4 Neon" },
  { id: "gemini-4-argon", label: "Gemini 4 Argon" },
  { id: "gemini-4-carbon", label: "Gemini 4 Carbon" },
] as const;

const DEFAULT_MODEL = MODEL_OPTIONS[0].id;

export default function HomePage() {
  const { agent } = useAgent({ agentId: "sgb7000" });
  const [selectedModel, setSelectedModel] = useState<string>(DEFAULT_MODEL);
  const [activityStatus, setActivityStatus] = useState<string | null>(null);
  const [runError, setRunError] = useState<string | null>(null);

  const agentState = (agent.state ?? {}) as GameBuilderState;

  // Keep shared AG-UI agent state synchronized with the selected model.
  useEffect(() => {
    const current = (agent.state ?? {}) as GameBuilderState;
    if (current.selected_model !== selectedModel) {
      agent.setState({
        ...current,
        selected_model: selectedModel,
      });
    }
  }, [agent, selectedModel]);

  // Subscribe to AG-UI streaming lifecycle events so the stage reflects live progress.
  useEffect(() => {
    const subscription = agent.subscribe({
      onRunStartedEvent: () => {
        setRunError(null);
        setActivityStatus("Connecting to sgb7000…");
      },
      onReasoningStartEvent: () => {
        setActivityStatus("Thinking through game design & mechanics…");
      },
      onToolCallStartEvent: ({ event }) => {
        const toolName = event.toolCallName || "tool";
        setActivityStatus(
          toolName === "publish_game"
            ? "Publishing game & Web Audio SFX to stage…"
            : `Running ${toolName}…`
        );
      },
      onStepStartedEvent: ({ event }) => {
        if (event.stepName?.startsWith("tool:")) {
          const name = event.stepName.slice(5);
          setActivityStatus(
            name === "publish_game"
              ? "Publishing game & Web Audio SFX to stage…"
              : `Running ${name}…`
          );
        }
      },
      onTextMessageStartEvent: () => {
        setActivityStatus("Streaming response…");
      },
      onRunErrorEvent: ({ event }) => {
        setRunError(event.message || "Agent execution failed.");
        setActivityStatus(null);
      },
      onRunFailed: ({ error }) => {
        setRunError(error?.message || "Agent request failed.");
        setActivityStatus(null);
      },
      onRunFinishedEvent: () => {
        setActivityStatus(null);
      },
      onRunFinalized: () => {
        setActivityStatus(null);
      },
    });
    return () => subscription.unsubscribe();
  }, [agent]);

  // Render live action cards for publish_game and any other backend tools.
  useDefaultRenderTool({
    render: ({ name, parameters, status }) => {
      const args = (parameters && typeof parameters === "object"
        ? parameters
        : {}) as Record<string, unknown>;
      const isComplete = status === "complete";

      if (name === "adk_request_credential") {
        const authReq = agentState._auth_request;
        const provider = authReq?.provider || "External Service";
        const authUri = authReq?.authorization_uri || "";
        const scopes = authReq?.scopes ?? [];
        return (
          <div className="tool-card" data-testid="oauth-consent-card">
            <div className="tool-card-header">
              <span
                className={isComplete ? "status-check" : "pulse-dot pulse-dot-sm"}
                aria-hidden="true"
              />
              <span className="tool-card-title">
                {isComplete
                  ? `Authorized: ${provider}`
                  : `Authorization required: ${provider}`}
              </span>
            </div>
            {scopes.length > 0 && (
              <div className="tool-card-meta">
                Scopes: {scopes.join(", ")}
              </div>
            )}
            {!isComplete && authUri && (
              <div className="tool-card-meta">
                <a
                  href={authUri}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ color: "#38bdf8", textDecoration: "underline" }}
                >
                  Connect {provider}
                </a>
              </div>
            )}
          </div>
        );
      }

      if (name === "publish_game") {
        const title = typeof args.title === "string" && args.title ? args.title : "Web Game";
        const controls = typeof args.controls === "string" ? args.controls : "";
        const htmlCode = typeof args.html_code === "string" ? args.html_code : "";
        const lineCount = htmlCode ? htmlCode.split("\n").length : 0;

        return (
          <div className="tool-card" data-testid="publish-game-card">
            <div className="tool-card-header">
              <span
                className={isComplete ? "status-check" : "pulse-dot pulse-dot-sm"}
                aria-hidden="true"
              />
              <span className="tool-card-title">
                {isComplete ? `Published: ${title}` : `Building: ${title}…`}
              </span>
            </div>
            {controls && <div className="tool-card-meta">Controls: {controls}</div>}
            {lineCount > 0 && (
              <div className="tool-card-meta">
                Single-file HTML5 + Vanilla JS ({lineCount} lines)
              </div>
            )}
          </div>
        );
      }

      return (
        <div className="tool-card" data-testid={`tool-card-${name}`}>
          <div className="tool-card-header">
            <span
              className={isComplete ? "status-check" : "pulse-dot pulse-dot-sm"}
              aria-hidden="true"
            />
            <span className="tool-card-title">
              {isComplete ? `Completed: ${name}` : `Running: ${name}…`}
            </span>
          </div>
        </div>
      );
    },
  });

  return (
    <main className="studio-shell">
      <aside className="chat-pane" aria-label="sgb7000 Chat">
        <div className="pane-header">
          <div className="pane-title-group">
            <h1 className="pane-title">sgb7000 Game Builder</h1>
            <span className="badge">ADK &rarr; AG-UI</span>
          </div>
          <label className="model-picker" aria-label="Select Gemini model">
            <span className="model-picker-label">Model</span>
            <select
              data-testid="model-selector"
              className="model-select"
              value={selectedModel}
              onChange={(e) => setSelectedModel(e.target.value)}
              disabled={agent.isRunning}
            >
              {MODEL_OPTIONS.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        {runError && (
          <div className="error-banner" role="alert" data-testid="chat-error-banner">
            <span>
              <strong>Agent error:</strong> {runError}
            </span>
            <button
              type="button"
              className="error-banner-dismiss"
              aria-label="Dismiss error"
              onClick={() => setRunError(null)}
            >
              &times;
            </button>
          </div>
        )}
        <div className="chat-body">
          <CopilotChat
            agentId="sgb7000"
            labels={{
              welcomeMessageText:
                "Hi! I'm sgb7000. Chat with me or ask me to build a playable vanilla JS web game with sound effects.",
              chatInputPlaceholder:
                "Ask sgb7000 to build a game (e.g., Build a Mario-style platformer)...",
              reasoningMessageThinkingLabel: "Thinking…",
            }}
          />
        </div>
      </aside>
      <GameStage
        game={agentState.current_game ?? null}
        isBuilding={agent.isRunning}
        activityStatus={activityStatus}
        selectedModel={selectedModel}
        runError={runError}
      />
    </main>
  );
}
