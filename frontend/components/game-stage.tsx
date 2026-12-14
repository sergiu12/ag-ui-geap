"use client";

import { useEffect, useState } from "react";

export interface BuiltGame {
  title: string;
  description: string;
  controls: string;
  html_code: string;
  version?: string;
  model?: string;
}

interface GameStageProps {
  game: BuiltGame | null;
  isBuilding?: boolean;
  activityStatus?: string | null;
  selectedModel?: string;
  runError?: string | null;
}

export function GameStage({
  game,
  isBuilding = false,
  activityStatus = null,
  selectedModel,
  runError = null,
}: GameStageProps) {
  const [reloadKey, setReloadKey] = useState(0);
  const [showCode, setShowCode] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    if (!isBuilding) return;
    const startedAt = Date.now();
    const timer = window.setInterval(() => {
      setElapsedSec(Math.max(1, Math.floor((Date.now() - startedAt) / 1000)));
    }, 500);
    return () => {
      window.clearInterval(timer);
      // Reset when the build finishes so the next run starts from 0s
      // (done in cleanup to avoid a synchronous setState in the effect body).
      setElapsedSec(0);
    };
  }, [isBuilding]);

  const statusText = activityStatus || "Working on your request…";

  if (!game || !game.html_code) {
    return (
      <section className="stage-pane" aria-label="Game Stage">
        <div className="stage-toolbar">
          <div className="stage-meta">
            <strong>Game Stage</strong>
            <span className="stage-controls">
              {isBuilding ? statusText : "Waiting for sgb7000 to publish a game"}
            </span>
          </div>
          <div className="stage-actions">
            {selectedModel && <span className="badge badge-muted">{selectedModel}</span>}
            <span className="badge">{isBuilding ? `Live · ${elapsedSec}s` : "AG-UI Live"}</span>
          </div>
        </div>
        {runError && (
          <div className="error-banner" role="alert" data-testid="agent-error-banner">
            <strong>Agent error:</strong> {runError}
          </div>
        )}
        <div className="stage-viewport">
          <div className="empty-stage" data-testid="empty-game-stage">
            {isBuilding ? (
              <div className="building-state" data-testid="stage-building-indicator">
                <div className="pulse-row">
                  <span className="pulse-dot" />
                  <h2>{statusText}</h2>
                </div>
                <p>
                  Streaming thoughts and tool actions in the chat panel ({elapsedSec}s elapsed)…
                </p>
              </div>
            ) : (
              <>
                <h2>No Game Built Yet</h2>
                <p>
                  Ask <strong>sgb7000</strong> in the chat to build a vanilla JS web game with
                  synthesized Web Audio sound effects — for example, &ldquo;Build a Neon Pong
                  game&rdquo; or &ldquo;Create a Mario-style platformer&rdquo;.
                </p>
              </>
            )}
          </div>
        </div>
      </section>
    );
  }

  return (
    <section className="stage-pane" aria-label="Game Stage">
      <div className="stage-toolbar">
        <div className="stage-meta">
          <strong data-testid="game-title">{game.title}</strong>
          <span className="stage-controls">
            {game.controls ? `Controls: ${game.controls}` : game.description}
          </span>
        </div>
        <div className="stage-actions">
          {isBuilding && (
            <span className="badge badge-live" data-testid="stage-building-indicator">
              <span className="pulse-dot pulse-dot-sm" /> {statusText} ({elapsedSec}s)
            </span>
          )}
          {(game.model || selectedModel) && (
            <span className="badge badge-muted" data-testid="game-model-badge">
              {game.model || selectedModel}
            </span>
          )}
          {game.version && <span className="badge">{game.version}</span>}
          <button
            type="button"
            className="btn"
            onClick={() => setReloadKey((k) => k + 1)}
          >
            Restart
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => setShowCode((v) => !v)}
          >
            {showCode ? "Play Game" : "View Code"}
          </button>
        </div>
      </div>
      {runError && (
        <div className="error-banner" role="alert" data-testid="agent-error-banner">
          <strong>Agent error:</strong> {runError}
        </div>
      )}
      <div className="stage-viewport">
        {showCode ? (
          <pre className="code-view" data-testid="game-source-code">
            <code>{game.html_code}</code>
          </pre>
        ) : (
          <iframe
            key={`${game.title}-${reloadKey}`}
            data-testid="game-iframe"
            className="game-iframe"
            title={game.title}
            sandbox="allow-scripts"
            srcDoc={game.html_code}
          />
        )}
      </div>
    </section>
  );
}
