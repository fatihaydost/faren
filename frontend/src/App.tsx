import { useEffect, useState } from "react";

import type { components } from "./api/generated";
import {
  createSSEConnection,
  parseHealthResponse,
  type ConnectionStatus,
  type EventSourceFactory,
  type HeartbeatPayload,
} from "./api/sseClient";

type HealthResponse = components["schemas"]["HealthResponse"];

export interface AppProps {
  eventsUrl?: string;
  healthUrl?: string;
  eventSourceFactory?: EventSourceFactory;
  reconnectDelayMs?: number;
}

interface StatusPresentation {
  label: string;
  colorVar: string;
  bgVar: string;
}

const STATUS_PRESENTATION: Record<ConnectionStatus, StatusPresentation> = {
  connecting: {
    label: "Connecting",
    colorVar: "var(--color-status-warn)",
    bgVar: "var(--color-status-warn-bg)",
  },
  connected: {
    label: "Connected",
    colorVar: "var(--color-status-ok)",
    bgVar: "var(--color-status-ok-bg)",
  },
  disconnected: {
    label: "Disconnected",
    colorVar: "var(--color-status-err)",
    bgVar: "var(--color-status-err-bg)",
  },
};

function isAbortError(error: unknown, signal: AbortSignal): boolean {
  if (signal.aborted) {
    return true;
  }
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

export function App({
  eventsUrl = "/api/events",
  healthUrl = "/api/health",
  eventSourceFactory,
  reconnectDelayMs,
}: AppProps = {}) {
  const [status, setStatus] = useState<ConnectionStatus>("connecting");
  const [heartbeatCount, setHeartbeatCount] = useState(0);
  const [lastHeartbeat, setLastHeartbeat] = useState<HeartbeatPayload | null>(null);
  const [lastEventId, setLastEventId] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let wasDisconnected = false;
    let currentController: AbortController | null = null;
    let requestSeq = 0;

    const refreshHealth = async (): Promise<void> => {
      currentController?.abort();
      const controller = new AbortController();
      currentController = controller;
      const seq = ++requestSeq;

      try {
        const response = await fetch(healthUrl, {
          cache: "no-store",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`Health check failed (HTTP ${response.status})`);
        }
        const payload: unknown = await response.json();
        const parsed = parseHealthResponse(payload);
        if (parsed === null) {
          throw new Error("Invalid health check response payload");
        }
        if (!active || seq !== requestSeq) {
          return;
        }
        setHealth(parsed);
        setHealthError(null);
      } catch (error: unknown) {
        if (!active || seq !== requestSeq || isAbortError(error, controller.signal)) {
          return;
        }
        setHealthError(
          error instanceof Error ? error.message : "Unable to load backend health",
        );
      }
    };

    void refreshHealth();

    const connection = createSSEConnection(
      eventsUrl,
      {
        onStatusChange: (nextStatus) => {
          if (!active) {
            return;
          }
          setStatus(nextStatus);
          if (nextStatus === "disconnected") {
            wasDisconnected = true;
          } else if (nextStatus === "connected" && wasDisconnected) {
            wasDisconnected = false;
            void refreshHealth();
          }
        },
        onHeartbeat: (payload, event) => {
          if (!active) {
            return;
          }
          setHeartbeatCount((prev) => prev + 1);
          setLastHeartbeat(payload);
          setLastEventId(event.event_id);
        },
      },
      eventSourceFactory,
      reconnectDelayMs === undefined ? undefined : { reconnectDelayMs },
    );

    return () => {
      active = false;
      currentController?.abort();
      connection.close();
    };
  }, [eventsUrl, healthUrl, eventSourceFactory, reconnectDelayMs]);

  const statusMeta = STATUS_PRESENTATION[status];

  return (
    <main className="min-h-screen bg-[var(--color-bg)] p-6 text-[var(--color-text)]">
      <div className="mx-auto max-w-2xl space-y-6">
        <header className="flex flex-wrap items-center justify-between gap-4 rounded-[var(--radius-md)] border border-[var(--color-border)] bg-[var(--color-surface)] p-6">
          <div>
            <h1 className="text-xl font-semibold tracking-tight">
              Faren — M0 Walking Skeleton
            </h1>
            <p className="mt-1 text-sm text-[var(--color-text-muted)]">
              Localhost typed SSE stream and SQLite WAL health monitor.
            </p>
          </div>
          <div
            role="status"
            aria-live="polite"
            data-status={status}
            className="inline-flex items-center gap-2 rounded-[var(--radius-pill)] border border-[var(--color-border-strong)] px-3 py-1 text-xs font-medium"
            style={{
              backgroundColor: statusMeta.bgVar,
              color: statusMeta.colorVar,
            }}
          >
            <span
              aria-hidden="true"
              className="inline-block h-2 w-2 rounded-[var(--radius-pill)]"
              style={{ backgroundColor: statusMeta.colorVar }}
            />
            <span>{statusMeta.label}</span>
          </div>
        </header>

        <section
          aria-labelledby="heartbeat-heading"
          className="rounded-[var(--radius-md)] border border-[var(--color-border)] bg-[var(--color-surface)] p-6"
        >
          <h2
            id="heartbeat-heading"
            className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]"
          >
            SSE Heartbeat Stream
          </h2>
          <dl className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">Heartbeat Seq</dt>
              <dd className="mt-1 text-lg font-semibold">
                <code data-testid="heartbeat-seq">
                  {lastHeartbeat === null ? 0 : lastHeartbeat.seq}
                </code>
              </dd>
            </div>
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">
                Heartbeats Received
              </dt>
              <dd className="mt-1 text-lg font-semibold">
                <code data-testid="heartbeat-count">{heartbeatCount}</code>
              </dd>
            </div>
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">
                Last Server Time
              </dt>
              <dd className="mt-1 break-all text-sm">
                <code data-testid="heartbeat-server-time">
                  {lastHeartbeat?.server_time ?? "—"}
                </code>
              </dd>
            </div>
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">Last Event ID</dt>
              <dd className="mt-1 break-all text-sm">
                <code data-testid="last-event-id">{lastEventId ?? "—"}</code>
              </dd>
            </div>
          </dl>
        </section>

        <section
          aria-labelledby="health-heading"
          className="rounded-[var(--radius-md)] border border-[var(--color-border)] bg-[var(--color-surface)] p-6"
        >
          <h2
            id="health-heading"
            className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-muted)]"
          >
            Backend Health
          </h2>
          {healthError !== null ? (
            <p
              role="alert"
              className="mt-3 rounded-[var(--radius-sm)] border border-[var(--color-border-strong)] bg-[var(--color-status-err-bg)] px-3 py-2 text-xs text-[var(--color-status-err)]"
            >
              {healthError}
            </p>
          ) : null}
          <dl className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">Status</dt>
              <dd className="mt-1 text-sm font-medium">
                <code data-testid="health-status">
                  {health?.status ?? (healthError === null ? "loading" : "unavailable")}
                </code>
              </dd>
            </div>
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">
                SQLite Journal Mode
              </dt>
              <dd className="mt-1 text-sm font-medium">
                <code data-testid="health-journal-mode">
                  {health?.db_journal_mode ?? "—"}
                </code>
              </dd>
            </div>
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">
                Schema Version
              </dt>
              <dd className="mt-1 text-sm font-medium">
                <code data-testid="health-schema-version">
                  {health === null ? "—" : (health.schema_version ?? "none")}
                </code>
              </dd>
            </div>
            <div className="rounded-[var(--radius-sm)] border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <dt className="text-xs text-[var(--color-text-muted)]">API Version</dt>
              <dd className="mt-1 text-sm font-medium">
                <code data-testid="health-version">{health?.version ?? "—"}</code>
              </dd>
            </div>
          </dl>
        </section>
      </div>
    </main>
  );
}

export default App;
