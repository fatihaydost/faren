import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import type { components } from "./generated";
import {
  DEFAULT_HEARTBEAT_TIMEOUT_MS,
  EVENT_SOURCE_CLOSED,
  EVENT_SOURCE_CONNECTING,
  EVENT_SOURCE_OPEN,
  createSSEConnection,
  parseHealthResponse,
  parseHeartbeatPayload,
  parseSSEEvent,
  type ConnectionStatus,
  type EventSourceLike,
  type HeartbeatPayload,
  type SSEEvent,
} from "./sseClient";

type HealthResponse = components["schemas"]["HealthResponse"];
type RecordsListResponse = components["schemas"]["RecordsListResponse"];
type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];

class MockEventSource implements EventSourceLike {
  readonly url: string;
  readyState: number = EVENT_SOURCE_CONNECTING;
  closed = false;
  closeCalls = 0;

  private readonly listeners = new Map<string, Set<EventListener>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: EventListener): void {
    let bucket = this.listeners.get(type);
    if (bucket === undefined) {
      bucket = new Set<EventListener>();
      this.listeners.set(type, bucket);
    }
    bucket.add(listener);
  }

  removeEventListener(type: string, listener: EventListener): void {
    const bucket = this.listeners.get(type);
    if (bucket !== undefined) {
      bucket.delete(listener);
      if (bucket.size === 0) {
        this.listeners.delete(type);
      }
    }
  }

  close(): void {
    this.closed = true;
    this.closeCalls += 1;
    this.readyState = EVENT_SOURCE_CLOSED;
  }

  listenerCount(type?: string): number {
    if (type !== undefined) {
      return this.listeners.get(type)?.size ?? 0;
    }
    let total = 0;
    for (const bucket of this.listeners.values()) {
      total += bucket.size;
    }
    return total;
  }

  emitOpen(): void {
    this.readyState = EVENT_SOURCE_OPEN;
    this.dispatch("open", new Event("open"));
  }

  emitError(nextReadyState: number = EVENT_SOURCE_CONNECTING): void {
    this.readyState = nextReadyState;
    this.dispatch("error", new Event("error"));
  }

  emitEvent(eventType: string, data: unknown): void {
    this.dispatch(eventType, new MessageEvent(eventType, { data }));
  }

  private dispatch(type: string, event: Event): void {
    const bucket = this.listeners.get(type);
    if (bucket === undefined) {
      return;
    }
    for (const listener of [...bucket]) {
      listener(event);
    }
  }
}

function makeHeartbeatJson(
  seq: number,
  eventId = "01JFA000000000000000000001",
  serverTime = "2026-12-09T20:00:00Z",
): string {
  const envelope: SSEEvent = {
    v: 1,
    event_id: eventId,
    ts: serverTime,
    radar_id: null,
    source_id: null,
    run_id: null,
    type: "system.heartbeat",
    payload: {
      seq,
      server_time: serverTime,
    },
  };
  return JSON.stringify(envelope);
}

function makeHealthResponse(overrides: Partial<HealthResponse> = {}): HealthResponse {
  return {
    status: "ok",
    version: "0.1.0",
    db_journal_mode: "wal",
    schema_version: "0001_initial",
    dev_loopback_allow: [],
    ...overrides,
  };
}

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("parseSSEEvent", () => {
  it("parses a valid v: 1 system.heartbeat JSON string into a typed SSEEvent", () => {
    const raw = makeHeartbeatJson(
      7,
      "01JFA000000000000000000007",
      "2026-12-09T20:05:00Z",
    );

    const parsed = parseSSEEvent(raw);
    expect(parsed).toEqual({
      v: 1,
      event_id: "01JFA000000000000000000007",
      ts: "2026-12-09T20:05:00Z",
      radar_id: null,
      source_id: null,
      run_id: null,
      type: "system.heartbeat",
      payload: {
        seq: 7,
        server_time: "2026-12-09T20:05:00Z",
      },
    });
  });

  it("parses a valid v: 1 domain event with radar_id, source_id, and run_id", () => {
    const raw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000008",
      ts: "2026-12-09T20:06:00Z",
      radar_id: "radar-eu-energy",
      source_id: "src-01",
      run_id: "run-01",
      type: "run.started",
      payload: { spec_version: 2, trigger: "manual" },
    });

    const parsed = parseSSEEvent(raw);
    expect(parsed).not.toBeNull();
    expect(parsed?.type).toBe("run.started");
    expect(parsed?.radar_id).toBe("radar-eu-energy");
    expect(parsed?.source_id).toBe("src-01");
    expect(parsed?.run_id).toBe("run-01");
    if (parsed !== null && parsed.type === "run.started") {
      const specVersion: number = parsed.payload.spec_version;
      const trigger: "manual" = parsed.payload.trigger;
      expect(specVersion).toBe(2);
      expect(trigger).toBe("manual");
    }
  });

  it("narrows SSEEvent.payload by event.type in generated TypeScript types", () => {
    const diffRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000021",
      ts: "2026-12-09T20:07:00Z",
      radar_id: null,
      source_id: "src-01",
      run_id: "run-01",
      type: "diff.computed",
      payload: {
        baseline: false,
        new_count: 3,
        changed_count: 1,
        gone_count: 0,
        bulk_summary: false,
        quarantined: false,
      },
    });
    const healthChangedRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000022",
      ts: "2026-12-09T20:07:01Z",
      radar_id: null,
      source_id: "src-01",
      run_id: "run-01",
      type: "health.changed",
      payload: {
        previous_state: "healthy",
        new_state: "suspect",
        reason: "record count drop",
        consecutive_suspect_runs: 1,
      },
    });
    const fetchRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000023",
      ts: "2026-12-09T20:07:02Z",
      radar_id: null,
      source_id: "src-01",
      run_id: "run-01",
      type: "fetch.completed",
      payload: {
        bundle_id: "bnd-01",
        document_count: 2,
        status: "ok",
        error_code: null,
      },
    });
    const extractRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000024",
      ts: "2026-12-09T20:07:03Z",
      radar_id: null,
      source_id: "src-01",
      run_id: "run-01",
      type: "extract.completed",
      payload: {
        status: "ok",
        record_count: 10,
        fill_rate: 0.9,
      },
    });
    const finishedRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000025",
      ts: "2026-12-09T20:07:04Z",
      radar_id: null,
      source_id: "src-01",
      run_id: "run-01",
      type: "run.finished",
      payload: {
        status: "ok",
        records_extracted: 10,
        changes_detected: 4,
        health_state: "healthy",
        is_stale: false,
        duration_ms: 88.5,
      },
    });

    const parsedEvents = [diffRaw, healthChangedRaw, fetchRaw, extractRaw, finishedRaw].map(
      (raw) => {
        const parsed = parseSSEEvent(raw);
        expect(parsed).not.toBeNull();
        return parsed as SSEEvent;
      },
    );

    let sawDiff = false;
    let sawHealth = false;
    let sawFetch = false;
    let sawExtract = false;
    let sawFinished = false;

    for (const event of parsedEvents) {
      // Compile-time narrowing checks (tsc --noEmit fails if payload were Record<string, unknown>)
      if (event.type === "diff.computed") {
        const n: number = event.payload.new_count;
        const q: boolean = event.payload.quarantined;
        expect(n).toBe(3);
        expect(q).toBe(false);
        sawDiff = true;
      } else if (event.type === "health.changed") {
        const s: string = event.payload.new_state;
        const c: number = event.payload.consecutive_suspect_runs;
        expect(s).toBe("suspect");
        expect(c).toBe(1);
        sawHealth = true;
      } else if (event.type === "fetch.completed") {
        const status: "ok" | "fetch_error" = event.payload.status;
        const docs: number = event.payload.document_count;
        expect(status).toBe("ok");
        expect(docs).toBe(2);
        sawFetch = true;
      } else if (event.type === "extract.completed") {
        const rate: number = event.payload.fill_rate;
        expect(rate).toBe(0.9);
        sawExtract = true;
      } else if (event.type === "run.finished") {
        const dur: number = event.payload.duration_ms;
        const stale: boolean = event.payload.is_stale;
        expect(dur).toBe(88.5);
        expect(stale).toBe(false);
        sawFinished = true;
      }
    }

    expect([sawDiff, sawHealth, sawFetch, sawExtract, sawFinished]).toEqual([
      true,
      true,
      true,
      true,
      true,
    ]);

    // Compile-time checks on frozen cursor-paginated M1 DTOs in generated.ts
    const sampleRecordsPage: RecordsListResponse = {
      source_id: "src-01",
      is_stale: false,
      records: [],
      total_count: 0,
      next_cursor: null,
    };
    const sampleChangesPage: ChangeEventsListResponse = {
      source_id: "src-01",
      events: [],
      total_count: 0,
      next_cursor: "cur-1",
    };
    const sampleSummaryStatus: SourceSummaryDTO["last_run_status"] = "fetch_error";
    const sampleDetailStatus: SourceDetailDTO["last_run_status"] = "running";
    const sampleTriggerStatus: RunTriggerResponse["status"] = "interrupted";
    const sampleDevAllow: HealthResponse["dev_loopback_allow"] = [];
    expect(sampleRecordsPage.next_cursor).toBeNull();
    expect(sampleChangesPage.next_cursor).toBe("cur-1");
    expect(sampleSummaryStatus).toBe("fetch_error");
    expect(sampleDetailStatus).toBe("running");
    expect(sampleTriggerStatus).toBe("interrupted");
    expect(sampleDevAllow).toEqual([]);

    // Runtime parseSSEEvent rejects diff.computed missing new_count
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000026",
          ts: "2026-12-09T20:07:05Z",
          radar_id: null,
          source_id: "src-01",
          run_id: "run-01",
          type: "diff.computed",
          payload: {
            baseline: false,
            changed_count: 0,
            gone_count: 0,
            bulk_summary: false,
            quarantined: false,
          },
        }),
      ),
    ).toBeNull();

    // Runtime parseSSEEvent rejects non-heartbeat missing source_id or run_id
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000027",
          ts: "2026-12-09T20:07:06Z",
          radar_id: "rad-01",
          source_id: null,
          run_id: "run-01",
          type: "run.started",
          payload: { spec_version: 1, trigger: "manual" },
        }),
      ),
    ).toBeNull();

    // Runtime parseSSEEvent rejects system.heartbeat with non-null context IDs
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000028",
          ts: "2026-12-09T20:07:07Z",
          radar_id: "rad-01",
          source_id: null,
          run_id: null,
          type: "system.heartbeat",
          payload: { seq: 1, server_time: "2026-12-09T20:07:07Z" },
        }),
      ),
    ).toBeNull();

    // Runtime parseSSEEvent rejects invalid extract.completed fill_rate or invalid health state
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000029",
          ts: "2026-12-09T20:07:08Z",
          radar_id: null,
          source_id: "src-01",
          run_id: "run-01",
          type: "extract.completed",
          payload: { status: "ok", record_count: 1, fill_rate: 1.5 },
        }),
      ),
    ).toBeNull();
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000030",
          ts: "2026-12-09T20:07:09Z",
          radar_id: null,
          source_id: "src-01",
          run_id: "run-01",
          type: "health.changed",
          payload: {
            previous_state: "healthy",
            new_state: "invalid_state",
            reason: "bad",
            consecutive_suspect_runs: 1,
          },
        }),
      ),
    ).toBeNull();
  });

  it("rejects malformed JSON and non-object JSON payloads", () => {
    expect(parseSSEEvent("{not-json")).toBeNull();
    expect(parseSSEEvent("")).toBeNull();
    expect(parseSSEEvent("null")).toBeNull();
    expect(parseSSEEvent("[]")).toBeNull();
    expect(parseSSEEvent('"hello"')).toBeNull();
  });

  it("rejects unsupported schema versions (v !== 1)", () => {
    const base = JSON.parse(makeHeartbeatJson(1)) as Record<string, unknown>;

    expect(parseSSEEvent(JSON.stringify({ ...base, v: 2 }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, v: 0 }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, v: "1" }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, v: true }))).toBeNull();

    const withoutVersion = { ...base };
    delete withoutVersion["v"];
    expect(parseSSEEvent(JSON.stringify(withoutVersion))).toBeNull();
  });

  it("rejects unknown event types and invalid envelope fields", () => {
    const base = JSON.parse(makeHeartbeatJson(1)) as Record<string, unknown>;

    expect(parseSSEEvent(JSON.stringify({ ...base, type: "unknown.event" }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, event_id: "   " }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, ts: "" }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, payload: null }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, payload: [] }))).toBeNull();
    expect(parseSSEEvent(JSON.stringify({ ...base, radar_id: 42 }))).toBeNull();
  });
});

describe("parseHeartbeatPayload", () => {
  it("parses a valid HeartbeatPayload", () => {
    const parsed = parseHeartbeatPayload({
      seq: 3,
      server_time: "2026-12-09T20:10:00Z",
    });

    expect(parsed).toEqual({
      seq: 3,
      server_time: "2026-12-09T20:10:00Z",
    });
  });

  it("rejects invalid seq or server_time values", () => {
    expect(parseHeartbeatPayload({ seq: 0, server_time: "2026-12-09T20:10:00Z" })).toBeNull();
    expect(parseHeartbeatPayload({ seq: -1, server_time: "2026-12-09T20:10:00Z" })).toBeNull();
    expect(parseHeartbeatPayload({ seq: 1.5, server_time: "2026-12-09T20:10:00Z" })).toBeNull();
    expect(parseHeartbeatPayload({ seq: "1", server_time: "2026-12-09T20:10:00Z" })).toBeNull();
    expect(parseHeartbeatPayload({ seq: true, server_time: "2026-12-09T20:10:00Z" })).toBeNull();
    expect(parseHeartbeatPayload({ seq: 1, server_time: "" })).toBeNull();
    expect(parseHeartbeatPayload({ seq: 1, server_time: "   " })).toBeNull();
    expect(parseHeartbeatPayload({ seq: 1 })).toBeNull();
  });
});

describe("parseHealthResponse", () => {
  it("parses valid HealthResponse payloads including null schema_version and optional/present dev_loopback_allow", () => {
    expect(parseHealthResponse(makeHealthResponse())).toEqual(makeHealthResponse());
    expect(parseHealthResponse(makeHealthResponse({ schema_version: null }))).toEqual(
      makeHealthResponse({ schema_version: null }),
    );
    expect(
      parseHealthResponse({
        status: "ok",
        version: "0.1.0",
        db_journal_mode: "wal",
        schema_version: "0001_initial",
      }),
    ).toEqual(makeHealthResponse({ dev_loopback_allow: [] }));
    expect(
      parseHealthResponse(makeHealthResponse({ dev_loopback_allow: ["127.0.0.1:8765"] })),
    ).toEqual(makeHealthResponse({ dev_loopback_allow: ["127.0.0.1:8765"] }));
  });

  it("rejects malformed health payloads", () => {
    expect(parseHealthResponse(null)).toBeNull();
    expect(parseHealthResponse({ ...makeHealthResponse(), status: "degraded" })).toBeNull();
    expect(parseHealthResponse({ ...makeHealthResponse(), db_journal_mode: 123 })).toBeNull();
    expect(
      parseHealthResponse({ ...makeHealthResponse(), dev_loopback_allow: "127.0.0.1:8765" }),
    ).toBeNull();
    expect(parseHealthResponse({ ...makeHealthResponse(), dev_loopback_allow: [123] })).toBeNull();
    expect(parseHealthResponse({ ...makeHealthResponse(), dev_loopback_allow: null })).toBeNull();
  });
});

describe("createSSEConnection", () => {
  it("transitions connecting -> connected on open, counts system.heartbeat events, and recovers after native error", () => {
    const sources: MockEventSource[] = [];
    const statuses: ConnectionStatus[] = [];
    const heartbeats: HeartbeatPayload[] = [];
    const events: SSEEvent[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onStatusChange: (status) => statuses.push(status),
        onHeartbeat: (payload) => heartbeats.push(payload),
        onEvent: (event) => events.push(event),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
    );

    expect(sources).toHaveLength(1);
    const source = sources[0];
    expect(source?.url).toBe("/api/events");
    expect(statuses).toEqual(["connecting"]);

    source?.emitOpen();
    expect(statuses).toEqual(["connecting", "connected"]);

    source?.emitEvent(
      "system.heartbeat",
      makeHeartbeatJson(1, "01JFA000000000000000000001"),
    );
    source?.emitEvent(
      "message",
      makeHeartbeatJson(2, "01JFA000000000000000000002"),
    );

    expect(heartbeats).toHaveLength(2);
    expect(heartbeats.map((hb) => hb.seq)).toEqual([1, 2]);
    expect(events).toHaveLength(2);
    expect(statuses).toEqual(["connecting", "connected"]);

    // Transient error where browser keeps EventSource in CONNECTING (readyState 0)
    source?.emitError(EVENT_SOURCE_CONNECTING);
    expect(statuses).toEqual(["connecting", "connected", "disconnected"]);
    expect(source?.closed).toBe(false);

    // Native browser reconnect delivers open + next heartbeat
    source?.emitOpen();
    source?.emitEvent(
      "system.heartbeat",
      makeHeartbeatJson(3, "01JFA000000000000000000003"),
    );

    expect(statuses).toEqual(["connecting", "connected", "disconnected", "connected"]);
    expect(heartbeats).toHaveLength(3);
    expect(heartbeats[2]?.seq).toBe(3);

    handle.close();
    expect(source?.closed).toBe(true);
    expect(source?.listenerCount()).toBe(0);
  });

  it("transitions connecting -> connected directly on heartbeat receipt and reports parse errors safely", () => {
    const sources: MockEventSource[] = [];
    const statuses: ConnectionStatus[] = [];
    const parseErrors: string[] = [];
    const heartbeats: HeartbeatPayload[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onStatusChange: (status) => statuses.push(status),
        onHeartbeat: (payload) => heartbeats.push(payload),
        onParseError: (raw) => parseErrors.push(raw),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
    );

    const source = sources[0];
    source?.emitEvent("system.heartbeat", "not-valid-json");
    expect(parseErrors).toEqual(["not-valid-json"]);
    expect(statuses).toEqual(["connecting"]);

    source?.emitEvent(
      "system.heartbeat",
      makeHeartbeatJson(1, "01JFA000000000000000000010"),
    );
    expect(statuses).toEqual(["connecting", "connected"]);
    expect(heartbeats).toHaveLength(1);

    // Invalid heartbeat payload inside a v: 1 envelope triggers onParseError only
    const badHeartbeat = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000011",
      ts: "2026-12-09T20:11:00Z",
      radar_id: null,
      source_id: null,
      run_id: null,
      type: "system.heartbeat",
      payload: { seq: 0, server_time: "" },
    });
    source?.emitEvent("system.heartbeat", badHeartbeat);
    expect(parseErrors).toEqual(["not-valid-json", badHeartbeat]);
    expect(heartbeats).toHaveLength(1);

    handle.close();
  });

  it("dispatches non-heartbeat named domain events to onEvent without triggering onHeartbeat", () => {
    const sources: MockEventSource[] = [];
    const events: SSEEvent[] = [];
    const heartbeats: HeartbeatPayload[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onEvent: (event) => events.push(event),
        onHeartbeat: (payload) => heartbeats.push(payload),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
    );

    sources[0]?.emitEvent(
      "run.started",
      JSON.stringify({
        v: 1,
        event_id: "01JFA000000000000000000012",
        ts: "2026-12-09T20:12:00Z",
        radar_id: "radar-01",
        source_id: "src-01",
        run_id: "run-01",
        type: "run.started",
        payload: { spec_version: 1, trigger: "manual" },
      }),
    );

    expect(events).toHaveLength(1);
    expect(events[0]?.type).toBe("run.started");
    expect(heartbeats).toHaveLength(0);

    handle.close();
  });

  it("schedules a bounded reconnect when EventSource errors into CLOSED (readyState 2) and recovers on new instance", () => {
    vi.useFakeTimers();
    const sources: MockEventSource[] = [];
    const statuses: ConnectionStatus[] = [];
    const heartbeats: HeartbeatPayload[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onStatusChange: (status) => statuses.push(status),
        onHeartbeat: (payload) => heartbeats.push(payload),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
      { reconnectDelayMs: 1500 },
    );

    const first = sources[0];
    first?.emitOpen();
    expect(statuses).toEqual(["connecting", "connected"]);

    // Simulate Chromium closing EventSource permanently during a backend restart
    first?.emitError(EVENT_SOURCE_CLOSED);
    expect(statuses).toEqual(["connecting", "connected", "disconnected"]);
    expect(first?.closed).toBe(true);
    expect(first?.listenerCount()).toBe(0);
    expect(sources).toHaveLength(1);

    // Before reconnectDelayMs elapses, no new EventSource is created
    vi.advanceTimersByTime(1499);
    expect(sources).toHaveLength(1);

    // At reconnectDelayMs, a fresh EventSource is opened
    vi.advanceTimersByTime(1);
    expect(sources).toHaveLength(2);
    const second = sources[1];
    expect(statuses).toEqual(["connecting", "connected", "disconnected"]);

    // Second attempt also fails while backend is still restarting
    second?.emitError(EVENT_SOURCE_CLOSED);
    expect(second?.closed).toBe(true);
    expect(second?.listenerCount()).toBe(0);

    // Retry fires again after another reconnectDelayMs
    vi.advanceTimersByTime(1500);
    expect(sources).toHaveLength(3);
    const third = sources[2];
    third?.emitEvent(
      "system.heartbeat",
      makeHeartbeatJson(1, "01JFA000000000000000000099"),
    );

    expect(statuses).toEqual(["connecting", "connected", "disconnected", "connected"]);
    expect(heartbeats).toHaveLength(1);
    expect(heartbeats[0]?.seq).toBe(1);

    handle.close();
    expect(third?.closed).toBe(true);
    expect(third?.listenerCount()).toBe(0);
  });

  it("cancels pending reconnect timers and ignores late events after close()", () => {
    vi.useFakeTimers();
    const sources: MockEventSource[] = [];
    const statuses: ConnectionStatus[] = [];
    const heartbeats: HeartbeatPayload[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onStatusChange: (status) => statuses.push(status),
        onHeartbeat: (payload) => heartbeats.push(payload),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
      { reconnectDelayMs: 1500 },
    );

    const first = sources[0];
    first?.emitError(EVENT_SOURCE_CLOSED);
    expect(statuses).toEqual(["connecting", "disconnected"]);

    // Close before the scheduled reconnect fires
    handle.close();
    handle.close(); // idempotent

    vi.advanceTimersByTime(5000);
    expect(sources).toHaveLength(1);

    // Even if a stale source attempts to emit, no callbacks fire
    first?.emitOpen();
    first?.emitEvent("system.heartbeat", makeHeartbeatJson(5));
    expect(statuses).toEqual(["connecting", "disconnected"]);
    expect(heartbeats).toHaveLength(0);
  });

  it("disconnects and schedules a fresh reconnect when a half-open stream goes silent past heartbeatTimeoutMs", () => {
    vi.useFakeTimers();
    const sources: MockEventSource[] = [];
    const statuses: ConnectionStatus[] = [];
    const heartbeats: HeartbeatPayload[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onStatusChange: (status) => statuses.push(status),
        onHeartbeat: (payload) => heartbeats.push(payload),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
      { reconnectDelayMs: 1500, heartbeatTimeoutMs: 5000 },
    );

    const first = sources[0];
    first?.emitOpen();
    expect(statuses).toEqual(["connecting", "connected"]);

    // Just before watchdog fires, stream remains connected on the original EventSource
    vi.advanceTimersByTime(4999);
    expect(statuses).toEqual(["connecting", "connected"]);
    expect(first?.closed).toBe(false);
    expect(sources).toHaveLength(1);

    // At heartbeatTimeoutMs with zero events, stale half-open EventSource is closed & detached
    vi.advanceTimersByTime(1);
    expect(statuses).toEqual(["connecting", "connected", "disconnected"]);
    expect(first?.closed).toBe(true);
    expect(first?.listenerCount()).toBe(0);
    expect(sources).toHaveLength(1);

    // Reconnect is scheduled after reconnectDelayMs
    vi.advanceTimersByTime(1499);
    expect(sources).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(sources).toHaveLength(2);

    // Fresh connection receives a heartbeat and restores connected status
    const second = sources[1];
    second?.emitEvent(
      "system.heartbeat",
      makeHeartbeatJson(1, "01JFA000000000000000000301"),
    );
    expect(statuses).toEqual(["connecting", "connected", "disconnected", "connected"]);
    expect(heartbeats).toHaveLength(1);

    handle.close();
    vi.advanceTimersByTime(60_000);
    expect(sources).toHaveLength(2);
  });

  it("resets the heartbeat watchdog on arriving events and uses 15000ms default when omitted or 0", () => {
    vi.useFakeTimers();
    expect(DEFAULT_HEARTBEAT_TIMEOUT_MS).toBe(15_000);

    const sources: MockEventSource[] = [];
    const statuses: ConnectionStatus[] = [];
    const heartbeats: HeartbeatPayload[] = [];
    const parseErrors: string[] = [];

    const handle = createSSEConnection(
      "/api/events",
      {
        onStatusChange: (status) => statuses.push(status),
        onHeartbeat: (payload) => heartbeats.push(payload),
        onParseError: (raw) => parseErrors.push(raw),
      },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
      { reconnectDelayMs: 1500, heartbeatTimeoutMs: 0 },
    );

    const first = sources[0];
    first?.emitOpen();
    expect(statuses).toEqual(["connecting", "connected"]);

    // Steady heartbeats every 5000ms keep resetting the 15000ms watchdog indefinitely
    for (let seq = 1; seq <= 5; seq += 1) {
      vi.advanceTimersByTime(5000);
      first?.emitEvent(
        "system.heartbeat",
        makeHeartbeatJson(seq, `01JFA00000000000000000040${seq}`),
      );
    }
    expect(statuses).toEqual(["connecting", "connected"]);
    expect(heartbeats).toHaveLength(5);
    expect(sources).toHaveLength(1);

    // Valid non-heartbeat domain event also resets the watchdog
    vi.advanceTimersByTime(10_000);
    first?.emitEvent(
      "run.started",
      JSON.stringify({
        v: 1,
        event_id: "01JFA000000000000000000499",
        ts: "2026-12-09T20:30:00Z",
        radar_id: "radar-01",
        source_id: "src-01",
        run_id: "run-01",
        type: "run.started",
        payload: { spec_version: 1, trigger: "manual" },
      }),
    );
    vi.advanceTimersByTime(10_000);
    expect(statuses).toEqual(["connecting", "connected"]);

    // Malformed payloads do NOT reset the watchdog; silence reaches 15000ms and triggers disconnect
    first?.emitEvent("system.heartbeat", "{malformed");
    expect(parseErrors).toEqual(["{malformed"]);
    vi.advanceTimersByTime(4999);
    expect(statuses).toEqual(["connecting", "connected"]);
    vi.advanceTimersByTime(1);
    expect(statuses).toEqual(["connecting", "connected", "disconnected"]);
    expect(first?.closed).toBe(true);

    handle.close();
  });
});

describe("App walking skeleton", () => {
  it("renders live heartbeats, Disconnected indicator on error, and refreshes /api/health on reconnect (C7)", async () => {
    const sources: MockEventSource[] = [];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse(makeHealthResponse({ schema_version: "0001_initial" })),
      )
      .mockResolvedValueOnce(
        makeJsonResponse(makeHealthResponse({ schema_version: "0002_refreshed" })),
      );
    vi.stubGlobal("fetch", fetchMock);

    class StubEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        sources.push(this);
      }
    }
    vi.stubGlobal("EventSource", StubEventSource);

    render(createElement(App));

    expect(
      screen.getByRole("heading", { level: 1, name: "Faren — M0 Walking Skeleton" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Connecting");

    await waitFor(() => {
      expect(screen.getByTestId("health-journal-mode")).toHaveTextContent("wal");
      expect(screen.getByTestId("health-schema-version")).toHaveTextContent("0001_initial");
      expect(screen.getByTestId("health-status")).toHaveTextContent("ok");
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/health",
      expect.objectContaining({ cache: "no-store" }),
    );
    expect(sources).toHaveLength(1);
    expect(sources[0]?.url).toBe("/api/events");

    // Stream opens and emits two live heartbeats
    act(() => {
      sources[0]?.emitOpen();
      sources[0]?.emitEvent(
        "system.heartbeat",
        makeHeartbeatJson(
          1,
          "01JFA000000000000000000101",
          "2026-12-09T20:15:00Z",
        ),
      );
    });

    expect(screen.getByRole("status")).toHaveTextContent("Connected");
    expect(screen.getByTestId("heartbeat-seq")).toHaveTextContent("1");
    expect(screen.getByTestId("heartbeat-server-time")).toHaveTextContent(
      "2026-12-09T20:15:00Z",
    );
    expect(screen.getByTestId("last-event-id")).toHaveTextContent(
      "01JFA000000000000000000101",
    );
    // Initial connecting -> connected must NOT trigger a redundant health fetch
    expect(fetchMock).toHaveBeenCalledTimes(1);

    act(() => {
      sources[0]?.emitEvent(
        "system.heartbeat",
        makeHeartbeatJson(
          2,
          "01JFA000000000000000000102",
          "2026-12-09T20:15:05Z",
        ),
      );
    });
    expect(screen.getByTestId("heartbeat-seq")).toHaveTextContent("2");
    expect(screen.getByTestId("last-event-id")).toHaveTextContent(
      "01JFA000000000000000000102",
    );

    // Stream errors out -> Disconnected state rendered
    act(() => {
      sources[0]?.emitError(EVENT_SOURCE_CONNECTING);
    });
    expect(screen.getByRole("status")).toHaveTextContent("Disconnected");

    // Stream reconnects -> Connected state restored AND C7 REST /api/health refresh runs
    act(() => {
      sources[0]?.emitOpen();
    });
    expect(screen.getByRole("status")).toHaveTextContent("Connected");

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId("health-schema-version")).toHaveTextContent(
        "0002_refreshed",
      );
    });
  });

  it("closes EventSource and aborts in-flight health fetch on unmount", () => {
    const sources: MockEventSource[] = [];
    let capturedSignal: AbortSignal | null | undefined;
    const fetchMock = vi.fn<typeof fetch>((_input, init) => {
      capturedSignal = init?.signal;
      return new Promise<Response>(() => {
        // Intentionally never resolves to simulate slow in-flight fetch on unmount
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    class StubEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        sources.push(this);
      }
    }
    vi.stubGlobal("EventSource", StubEventSource);

    const { unmount } = render(createElement(App));
    expect(sources).toHaveLength(1);
    expect(capturedSignal?.aborted).toBe(false);

    unmount();

    expect(sources[0]?.closed).toBe(true);
    expect(sources[0]?.listenerCount()).toBe(0);
    expect(capturedSignal?.aborted).toBe(true);
  });

  it("recovers automatically and refreshes /api/health when EventSource closes during backend restart", async () => {
    vi.useFakeTimers();
    const sources: MockEventSource[] = [];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse(makeHealthResponse({ schema_version: "0001_initial" })),
      )
      .mockResolvedValueOnce(
        makeJsonResponse(makeHealthResponse({ schema_version: "0001_after_restart" })),
      );
    vi.stubGlobal("fetch", fetchMock);

    class StubEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        sources.push(this);
      }
    }
    vi.stubGlobal("EventSource", StubEventSource);

    render(createElement(App));

    await act(async () => {
      await Promise.resolve();
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    act(() => {
      sources[0]?.emitOpen();
      sources[0]?.emitError(EVENT_SOURCE_CLOSED);
    });
    expect(screen.getByRole("status")).toHaveTextContent("Disconnected");
    expect(sources[0]?.closed).toBe(true);

    // Advance past default 1500ms reconnect delay so App opens a fresh EventSource
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(sources).toHaveLength(2);

    await act(async () => {
      sources[1]?.emitEvent(
        "system.heartbeat",
        makeHeartbeatJson(
          1,
          "01JFA000000000000000000201",
          "2026-12-09T20:20:00Z",
        ),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByRole("status")).toHaveTextContent("Connected");
    expect(screen.getByTestId("heartbeat-seq")).toHaveTextContent("1");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("health-schema-version")).toHaveTextContent(
      "0001_after_restart",
    );
  });

  it("displays a health error alert on failed /api/health and clears it after reconnect refresh", async () => {
    const sources: MockEventSource[] = [];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse({ detail: "Database is not initialized" }, 503))
      .mockResolvedValueOnce(makeJsonResponse(makeHealthResponse()));
    vi.stubGlobal("fetch", fetchMock);

    class StubEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        sources.push(this);
      }
    }
    vi.stubGlobal("EventSource", StubEventSource);

    render(createElement(App));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("HTTP 503");
      expect(screen.getByTestId("health-status")).toHaveTextContent("unavailable");
    });

    act(() => {
      sources[0]?.emitError(EVENT_SOURCE_CONNECTING);
      sources[0]?.emitOpen();
    });

    await waitFor(() => {
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.getByTestId("health-status")).toHaveTextContent("ok");
      expect(screen.getByTestId("health-journal-mode")).toHaveTextContent("wal");
    });
  });
});
