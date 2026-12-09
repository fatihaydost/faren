import type { components } from "./generated";

export type SSEEvent = components["schemas"]["SSEEvent"];
export type SSEEventType = SSEEvent["type"];
export type HeartbeatPayload = components["schemas"]["HeartbeatPayload"];
export type HealthResponse = components["schemas"]["HealthResponse"];

export type ConnectionStatus = "connecting" | "connected" | "disconnected";

export const EVENT_SOURCE_CONNECTING = 0;
export const EVENT_SOURCE_OPEN = 1;
export const EVENT_SOURCE_CLOSED = 2;
export const DEFAULT_RECONNECT_DELAY_MS = 1500;
export const DEFAULT_HEARTBEAT_TIMEOUT_MS = 15_000;

export interface EventSourceLike {
  readonly readyState: number;
  addEventListener(type: string, listener: EventListener): void;
  removeEventListener(type: string, listener: EventListener): void;
  close(): void;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

export interface SSEHandlers {
  onEvent?: (event: SSEEvent) => void;
  onHeartbeat?: (payload: HeartbeatPayload, event: SSEEvent) => void;
  onStatusChange?: (status: ConnectionStatus) => void;
  onParseError?: (raw: string) => void;
}

export interface SSEConnectionOptions {
  reconnectDelayMs?: number;
  heartbeatTimeoutMs?: number;
}

export interface SSEConnectionHandle {
  close(): void;
}

const SSE_EVENT_TYPE_MAP: Record<SSEEventType, true> = {
  "system.heartbeat": true,
  "run.started": true,
  "fetch.completed": true,
  "extract.completed": true,
  "diff.computed": true,
  "health.changed": true,
  "repair.started": true,
  "repair.completed": true,
  "analyst.completed": true,
  "action.pending": true,
  "run.finished": true,
};

const SSE_EVENT_TYPES = Object.keys(SSE_EVENT_TYPE_MAP) as readonly SSEEventType[];

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonBlankString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isNullableNonBlankString(value: unknown): value is string | null {
  return value === null || isNonBlankString(value);
}

function isSSEEventType(value: unknown): value is SSEEventType {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(SSE_EVENT_TYPE_MAP, value)
  );
}

export function parseSSEEvent(raw: string): SSEEvent | null {
  let decoded: unknown;
  try {
    decoded = JSON.parse(raw);
  } catch {
    return null;
  }

  if (!isPlainObject(decoded)) {
    return null;
  }

  const version = decoded["v"];
  const eventId = decoded["event_id"];
  const ts = decoded["ts"];
  const radarId = decoded["radar_id"];
  const sourceId = decoded["source_id"];
  const runId = decoded["run_id"];
  const type = decoded["type"];
  const payload = decoded["payload"];

  if (version !== 1) {
    return null;
  }
  if (!isNonBlankString(eventId) || !isNonBlankString(ts)) {
    return null;
  }
  if (
    !isNullableNonBlankString(radarId) ||
    !isNullableNonBlankString(sourceId) ||
    !isNullableNonBlankString(runId)
  ) {
    return null;
  }
  if (!isSSEEventType(type) || !isPlainObject(payload)) {
    return null;
  }

  return {
    v: 1,
    event_id: eventId,
    ts,
    radar_id: radarId,
    source_id: sourceId,
    run_id: runId,
    type,
    payload,
  };
}

export function parseHeartbeatPayload(payload: unknown): HeartbeatPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const seq = payload["seq"];
  const serverTime = payload["server_time"];

  if (typeof seq !== "number" || !Number.isSafeInteger(seq) || seq < 1) {
    return null;
  }
  if (!isNonBlankString(serverTime)) {
    return null;
  }

  return {
    seq,
    server_time: serverTime,
  };
}

export function parseHealthResponse(raw: unknown): HealthResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const status = raw["status"];
  const version = raw["version"];
  const dbJournalMode = raw["db_journal_mode"];
  const schemaVersion = raw["schema_version"];

  if (status !== "ok") {
    return null;
  }
  if (typeof version !== "string" || typeof dbJournalMode !== "string") {
    return null;
  }
  if (schemaVersion !== null && typeof schemaVersion !== "string") {
    return null;
  }

  return {
    status,
    version,
    db_journal_mode: dbJournalMode,
    schema_version: schemaVersion,
  };
}

const defaultEventSourceFactory: EventSourceFactory = (targetUrl: string) => {
  if (typeof globalThis.EventSource !== "function") {
    throw new Error("EventSource is not available in this environment");
  }
  return new globalThis.EventSource(targetUrl);
};

export function createSSEConnection(
  url: string,
  handlers: SSEHandlers,
  eventSourceFactory: EventSourceFactory = defaultEventSourceFactory,
  options?: SSEConnectionOptions,
): SSEConnectionHandle {
  const rawDelay = options?.reconnectDelayMs ?? DEFAULT_RECONNECT_DELAY_MS;
  const reconnectDelayMs =
    Number.isFinite(rawDelay) && rawDelay >= 0 ? rawDelay : DEFAULT_RECONNECT_DELAY_MS;
  const rawHeartbeatTimeout = options?.heartbeatTimeoutMs;
  const heartbeatTimeoutMs =
    rawHeartbeatTimeout !== undefined &&
    Number.isFinite(rawHeartbeatTimeout) &&
    rawHeartbeatTimeout > 0
      ? rawHeartbeatTimeout
      : DEFAULT_HEARTBEAT_TIMEOUT_MS;

  let closed = false;
  let currentStatus: ConnectionStatus | null = null;
  let activeSource: EventSourceLike | null = null;
  let activeCleanup: (() => void) | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let heartbeatTimer: ReturnType<typeof setTimeout> | null = null;

  const setStatus = (next: ConnectionStatus): void => {
    if (closed || next === currentStatus) {
      return;
    }
    currentStatus = next;
    handlers.onStatusChange?.(next);
  };

  const clearReconnectTimer = (): void => {
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const clearHeartbeatTimer = (): void => {
    if (heartbeatTimer !== null) {
      clearTimeout(heartbeatTimer);
      heartbeatTimer = null;
    }
  };

  const detachActiveSource = (): void => {
    clearHeartbeatTimer();
    const cleanup = activeCleanup;
    activeCleanup = null;
    activeSource = null;
    cleanup?.();
  };

  const scheduleReconnect = (): void => {
    if (closed) {
      return;
    }
    clearHeartbeatTimer();
    clearReconnectTimer();
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      if (!closed) {
        openConnection();
      }
    }, reconnectDelayMs);
  };

  const resetHeartbeatTimer = (expectedSource: EventSourceLike): void => {
    clearHeartbeatTimer();
    if (closed || expectedSource !== activeSource) {
      return;
    }
    heartbeatTimer = setTimeout(() => {
      heartbeatTimer = null;
      if (closed || expectedSource !== activeSource) {
        return;
      }
      detachActiveSource();
      setStatus("disconnected");
      scheduleReconnect();
    }, heartbeatTimeoutMs);
  };

  const openConnection = (): void => {
    if (closed) {
      return;
    }
    detachActiveSource();

    const source = eventSourceFactory(url);
    activeSource = source;

    const handleOpen: EventListener = () => {
      if (closed || source !== activeSource) {
        return;
      }
      resetHeartbeatTimer(source);
      setStatus("connected");
    };

    const handleMessage: EventListener = (rawEvent: Event) => {
      if (closed || source !== activeSource) {
        return;
      }
      const data: unknown = (rawEvent as MessageEvent<unknown>).data;
      if (typeof data !== "string") {
        handlers.onParseError?.(String(data));
        return;
      }

      const parsed = parseSSEEvent(data);
      if (parsed === null) {
        handlers.onParseError?.(data);
        return;
      }

      if (parsed.type === "system.heartbeat") {
        const heartbeat = parseHeartbeatPayload(parsed.payload);
        if (heartbeat === null) {
          handlers.onParseError?.(data);
          return;
        }
        resetHeartbeatTimer(source);
        setStatus("connected");
        handlers.onEvent?.(parsed);
        handlers.onHeartbeat?.(heartbeat, parsed);
        return;
      }

      resetHeartbeatTimer(source);
      setStatus("connected");
      handlers.onEvent?.(parsed);
    };

    const handleError: EventListener = () => {
      if (closed || source !== activeSource) {
        return;
      }
      clearHeartbeatTimer();
      setStatus("disconnected");

      if (source.readyState === EVENT_SOURCE_CLOSED) {
        detachActiveSource();
        scheduleReconnect();
      }
    };

    source.addEventListener("open", handleOpen);
    source.addEventListener("error", handleError);
    source.addEventListener("message", handleMessage);
    for (const eventType of SSE_EVENT_TYPES) {
      source.addEventListener(eventType, handleMessage);
    }

    activeCleanup = () => {
      source.removeEventListener("open", handleOpen);
      source.removeEventListener("error", handleError);
      source.removeEventListener("message", handleMessage);
      for (const eventType of SSE_EVENT_TYPES) {
        source.removeEventListener(eventType, handleMessage);
      }
      source.close();
    };
  };

  setStatus("connecting");
  openConnection();

  return {
    close(): void {
      if (closed) {
        return;
      }
      closed = true;
      clearHeartbeatTimer();
      clearReconnectTimer();
      detachActiveSource();
    },
  };
}
