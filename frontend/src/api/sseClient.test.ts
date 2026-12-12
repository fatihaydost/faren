import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import type { components } from "./generated";
import {
  DEFAULT_HEARTBEAT_TIMEOUT_MS,
  EVENT_SOURCE_CLOSED,
  EVENT_SOURCE_CONNECTING,
  EVENT_SOURCE_OPEN,
  buildSSEStreamUrl,
  createSSEConnection,
  parseHealthResponse,
  parseHeartbeatPayload,
  parseSSEEvent,
  type AnalystCompletedPayload,
  type ConnectionStatus,
  type EventSourceLike,
  type ExploreUpdatedPayload,
  type FarenSSEEvent,
  type GraduationChangedPayload,
  type HeartbeatPayload,
  type RunTriggerKind,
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
    schema_version: "0004_graduation_explorer",
    dev_loopback_allow: [],
    sandbox_image_pin_source: "none",
    llm_configured: false,
    browser_available: false,
    browser_sandbox_mode: "unavailable",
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
      const trigger: RunTriggerKind = parsed.payload.trigger;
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

  it("parses M2c explore.updated and graduation.changed with nullable run_id and run.finished with sandbox_unavailable", () => {
    const exploreRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000031",
      ts: "2026-12-10T10:00:00Z",
      radar_id: null,
      source_id: "src-new",
      run_id: null,
      type: "explore.updated",
      payload: {
        session_id: "exp-01",
        state: "awaiting_approval",
        turns_used: 3,
        total_tokens: 4100,
        preview_record_count: 6,
        failure_reason: null,
      },
    });
    const gradRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000032",
      ts: "2026-12-10T10:05:00Z",
      radar_id: null,
      source_id: "src-new",
      run_id: "run-09",
      type: "graduation.changed",
      payload: {
        previous_state: "probation",
        new_state: "scripted",
        probation_verified_runs: 2,
        probation_required_runs: 2,
        reason: "probation_completed",
      },
    });
    const gradNullRunRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000033",
      ts: "2026-12-10T10:06:00Z",
      radar_id: null,
      source_id: "src-new",
      run_id: null,
      type: "graduation.changed",
      payload: {
        previous_state: "exploring",
        new_state: "probation",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        reason: "explore_approved",
      },
    });
    const sandboxUnavailableRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000034",
      ts: "2026-12-10T10:07:00Z",
      radar_id: null,
      source_id: "src-new",
      run_id: "run-10",
      type: "run.finished",
      payload: {
        status: "sandbox_unavailable",
        records_extracted: 0,
        changes_detected: 0,
        health_state: "healthy",
        is_stale: false,
        duration_ms: 12.5,
      },
    });

    const exploreEvt = parseSSEEvent(exploreRaw);
    expect(exploreEvt).not.toBeNull();
    expect(exploreEvt?.run_id).toBeNull();
    if (exploreEvt !== null && exploreEvt.type === "explore.updated") {
      const payload: ExploreUpdatedPayload = exploreEvt.payload;
      expect(payload.session_id).toBe("exp-01");
      expect(payload.state).toBe("awaiting_approval");
      expect(payload.preview_record_count).toBe(6);
    }

    const gradEvt = parseSSEEvent(gradRaw);
    expect(gradEvt).not.toBeNull();
    expect(gradEvt?.run_id).toBe("run-09");
    if (gradEvt !== null && gradEvt.type === "graduation.changed") {
      const payload: GraduationChangedPayload = gradEvt.payload;
      expect(payload.new_state).toBe("scripted");
      expect(payload.probation_verified_runs).toBe(2);
    }

    const gradNullEvt = parseSSEEvent(gradNullRunRaw);
    expect(gradNullEvt).not.toBeNull();
    expect(gradNullEvt?.run_id).toBeNull();

    const sandboxEvt = parseSSEEvent(sandboxUnavailableRaw);
    expect(sandboxEvt).not.toBeNull();
    if (sandboxEvt !== null && sandboxEvt.type === "run.finished") {
      expect(sandboxEvt.payload.status).toBe("sandbox_unavailable");
    }

    // M1 run-scoped events MUST still reject null run_id
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000035",
          ts: "2026-12-10T10:08:00Z",
          radar_id: null,
          source_id: "src-new",
          run_id: null,
          type: "run.started",
          payload: { spec_version: 1, trigger: "manual" },
        }),
      ),
    ).toBeNull();

    // Blank run_id or invalid payloads on M2c events are rejected
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000036",
          ts: "2026-12-10T10:08:00Z",
          radar_id: null,
          source_id: "src-new",
          run_id: "   ",
          type: "explore.updated",
          payload: {
            session_id: "exp-01",
            state: "running",
            turns_used: 1,
            total_tokens: 100,
          },
        }),
      ),
    ).toBeNull();
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000037",
          ts: "2026-12-10T10:08:00Z",
          radar_id: null,
          source_id: "src-new",
          run_id: null,
          type: "graduation.changed",
          payload: {
            previous_state: "probation",
            new_state: "scripted",
            probation_verified_runs: 2,
            probation_required_runs: 0,
            reason: "bad_required",
          },
        }),
      ),
    ).toBeNull();
  });

  it("parses M3 analyst.completed (source-scoped and radar-scoped with null source_id) and run.started with trigger='scheduled'", () => {
    const scheduledStartRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000040",
      ts: "2026-12-11T08:00:00Z",
      radar_id: "rad_01",
      source_id: "src_alpha",
      run_id: "run_sched_1",
      type: "run.started",
      payload: { spec_version: 1, trigger: "scheduled" },
    });

    const scheduledStart = parseSSEEvent(scheduledStartRaw);
    expect(scheduledStart).not.toBeNull();
    if (scheduledStart !== null && scheduledStart.type === "run.started") {
      expect(scheduledStart.payload.trigger).toBe("scheduled");
    }

    const sourceAnalystRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000041",
      ts: "2026-12-11T08:01:00Z",
      radar_id: "rad_01",
      source_id: "src_alpha",
      run_id: "run_sched_1",
      type: "analyst.completed",
      payload: {
        brief_id: "brf_01",
        alert_id: "alt_01",
        status: "ok",
        headline: "Yeni burs ilanı eklendi",
        item_count: 2,
        llm_calls: 1,
        total_tokens: 820,
      },
    });
    const radarBatchAnalystRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000042",
      ts: "2026-12-11T08:02:00Z",
      radar_id: "rad_01",
      source_id: null,
      run_id: null,
      type: "analyst.completed",
      payload: {
        brief_id: "brf_batch_01",
        alert_id: null,
        status: "fallback_host",
        headline: "2 kaynakta değişiklik tespit edildi",
        item_count: 3,
      },
    });

    const srcEvt: FarenSSEEvent | null = parseSSEEvent(sourceAnalystRaw);
    expect(srcEvt).not.toBeNull();
    if (srcEvt !== null && srcEvt.type === "analyst.completed") {
      const payload: AnalystCompletedPayload = srcEvt.payload;
      expect(srcEvt.radar_id).toBe("rad_01");
      expect(srcEvt.source_id).toBe("src_alpha");
      expect(srcEvt.run_id).toBe("run_sched_1");
      expect(payload.brief_id).toBe("brf_01");
      expect(payload.alert_id).toBe("alt_01");
      expect(payload.status).toBe("ok");
      expect(payload.item_count).toBe(2);
      expect(payload.llm_calls).toBe(1);
      expect(payload.total_tokens).toBe(820);
    }

    const batchEvt = parseSSEEvent(radarBatchAnalystRaw);
    expect(batchEvt).not.toBeNull();
    if (batchEvt !== null && batchEvt.type === "analyst.completed") {
      expect(batchEvt.radar_id).toBe("rad_01");
      expect(batchEvt.source_id).toBeNull();
      expect(batchEvt.run_id).toBeNull();
      expect(batchEvt.payload.status).toBe("fallback_host");
      expect(batchEvt.payload.alert_id).toBeNull();
      expect(batchEvt.payload.llm_calls).toBe(0);
      expect(batchEvt.payload.total_tokens).toBe(0);
    }

    // Reject analyst.completed when BOTH radar_id and source_id are null
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000043",
          ts: "2026-12-11T08:03:00Z",
          radar_id: null,
          source_id: null,
          run_id: null,
          type: "analyst.completed",
          payload: {
            brief_id: "brf_02",
            alert_id: null,
            status: "ok",
            headline: "Orphan event",
            item_count: 1,
          },
        }),
      ),
    ).toBeNull();

    // Reject invalid status or blank headline on analyst.completed and invalid run.started trigger
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000044",
          ts: "2026-12-11T08:03:00Z",
          radar_id: "rad_01",
          source_id: null,
          run_id: null,
          type: "analyst.completed",
          payload: {
            brief_id: "brf_02",
            alert_id: null,
            status: "pending",
            headline: "Not finished",
            item_count: 1,
          },
        }),
      ),
    ).toBeNull();
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000045",
          ts: "2026-12-11T08:03:00Z",
          radar_id: null,
          source_id: "src_alpha",
          run_id: "run_1",
          type: "run.started",
          payload: { spec_version: 1, trigger: "cron" },
        }),
      ),
    ).toBeNull();
  });

  it("buildSSEStreamUrl appends encoded radar_id query param and createSSEConnection listens for analyst.completed", () => {
    expect(buildSSEStreamUrl()).toBe("/api/events");
    expect(buildSSEStreamUrl("/api/events", { radarId: null })).toBe("/api/events");
    expect(buildSSEStreamUrl("/api/events", { radarId: "rad/01" })).toBe(
      "/api/events?radar_id=rad%2F01",
    );
    expect(() => buildSSEStreamUrl("/api/events", { radarId: "   " })).toThrow(
      /radarId/i,
    );

    const sources: MockEventSource[] = [];
    const received: SSEEvent[] = [];
    const handle = createSSEConnection(
      "/api/events",
      { onEvent: (evt) => received.push(evt) },
      (url) => {
        const es = new MockEventSource(url);
        sources.push(es);
        return es;
      },
      { radarId: "rad_01" },
    );

    expect(sources[0]?.url).toBe("/api/events?radar_id=rad_01");
    sources[0]?.emitEvent(
      "analyst.completed",
      JSON.stringify({
        v: 1,
        event_id: "01JFA000000000000000000046",
        ts: "2026-12-11T08:04:00Z",
        radar_id: "rad_01",
        source_id: null,
        run_id: null,
        type: "analyst.completed",
        payload: {
          brief_id: "brf_live",
          alert_id: "alt_live",
          status: "ok",
          headline: "Canlı özet hazır",
          item_count: 1,
          llm_calls: 1,
          total_tokens: 450,
        },
      }),
    );

    expect(received).toHaveLength(1);
    expect(received[0]?.type).toBe("analyst.completed");
    handle.close();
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
        schema_version: "0004_graduation_explorer",
      }),
    ).toEqual(
      makeHealthResponse({
        dev_loopback_allow: [],
        sandbox_image_pin_source: "none",
        llm_configured: false,
      }),
    );
    expect(
      parseHealthResponse(
        makeHealthResponse({
          dev_loopback_allow: ["127.0.0.1:8765"],
          sandbox_image_pin_source: "file",
          llm_configured: true,
        }),
      ),
    ).toEqual(
      makeHealthResponse({
        dev_loopback_allow: ["127.0.0.1:8765"],
        sandbox_image_pin_source: "file",
        llm_configured: true,
      }),
    );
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
    expect(
      parseHealthResponse({ ...makeHealthResponse(), sandbox_image_pin_source: "docker" }),
    ).toBeNull();
    expect(
      parseHealthResponse({ ...makeHealthResponse(), llm_configured: "yes" }),
    ).toBeNull();
  });
});

describe("M4a-2 repair SSE events and nullable run_id health.changed", () => {
  it("parses repair.started, repair.completed, and out-of-band health.changed (run_id: null) strictly", () => {
    const startedRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000901",
      ts: "2026-12-11T10:00:00Z",
      radar_id: null,
      source_id: "src_1",
      run_id: null,
      type: "repair.started",
      payload: {
        attempt_id: "rpr_1",
        attempt_number: 1,
        from_spec_version: 1,
        trigger_reason: "manual",
      },
    });
    const started = parseSSEEvent(startedRaw);
    expect(started?.type).toBe("repair.started");
    if (started?.type === "repair.started") {
      expect(started.run_id).toBeNull();
      expect(started.payload.attempt_number).toBe(1);
      expect(started.payload.trigger_reason).toBe("manual");
    }

    const completedRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000902",
      ts: "2026-12-11T10:00:05Z",
      radar_id: null,
      source_id: "src_1",
      run_id: "run_1",
      type: "repair.completed",
      payload: {
        attempt_id: "rpr_1",
        attempt_number: 1,
        from_spec_version: 1,
        to_spec_version: 2,
        status: "succeeded",
        shadow_overlap_score: 1.0,
        shadow_fill_rate: 0.95,
        llm_calls: 1,
        total_tokens: 700,
        detail: "ok",
      },
    });
    const completed = parseSSEEvent(completedRaw);
    expect(completed?.type).toBe("repair.completed");
    if (completed?.type === "repair.completed") {
      expect(completed.payload.to_spec_version).toBe(2);
      expect(completed.payload.status).toBe("succeeded");
    }

    const oobHealthRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000903",
      ts: "2026-12-11T10:00:06Z",
      radar_id: null,
      source_id: "src_1",
      run_id: null,
      type: "health.changed",
      payload: {
        previous_state: "needs_attention",
        new_state: "confirmed_drift",
        reason: "manual_repair_triggered",
        consecutive_suspect_runs: 0,
      },
    });
    const oobHealth = parseSSEEvent(oobHealthRaw);
    expect(oobHealth?.type).toBe("health.changed");
    if (oobHealth?.type === "health.changed") {
      expect(oobHealth.run_id).toBeNull();
      expect(oobHealth.payload.new_state).toBe("confirmed_drift");
    }

    // Rejects invalid repair status or out-of-range overlap score
    expect(
      parseSSEEvent(
        JSON.stringify({
          v: 1,
          event_id: "01JFA000000000000000000904",
          ts: "2026-12-11T10:00:06Z",
          radar_id: null,
          source_id: "src_1",
          run_id: null,
          type: "repair.completed",
          payload: {
            attempt_id: "rpr_1",
            attempt_number: 1,
            from_spec_version: 1,
            to_spec_version: 2,
            status: "succeeded",
            shadow_overlap_score: 1.5,
            shadow_fill_rate: 0.95,
          },
        }),
      ),
    ).toBeNull();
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

    sources[0]?.emitEvent(
      "explore.updated",
      JSON.stringify({
        v: 1,
        event_id: "01JFA000000000000000000013",
        ts: "2026-12-09T20:12:01Z",
        radar_id: null,
        source_id: "src-01",
        run_id: null,
        type: "explore.updated",
        payload: {
          session_id: "exp-01",
          state: "running",
          turns_used: 2,
          total_tokens: 800,
          preview_record_count: 0,
          failure_reason: null,
        },
      }),
    );
    sources[0]?.emitEvent(
      "graduation.changed",
      JSON.stringify({
        v: 1,
        event_id: "01JFA000000000000000000014",
        ts: "2026-12-09T20:12:02Z",
        radar_id: null,
        source_id: "src-01",
        run_id: null,
        type: "graduation.changed",
        payload: {
          previous_state: "probation",
          new_state: "scripted",
          probation_verified_runs: 2,
          probation_required_runs: 2,
          reason: "verified",
        },
      }),
    );

    expect(events.map((evt) => evt.type)).toEqual([
      "run.started",
      "explore.updated",
      "graduation.changed",
    ]);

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

describe("App SSE lifecycle integration", () => {
  function countCallsForPath(
    fetchMock: ReturnType<typeof vi.fn<typeof fetch>>,
    pathname: string,
  ): number {
    return fetchMock.mock.calls.filter(([input]) => {
      const rawUrl =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;
      return new URL(rawUrl, "http://127.0.0.1:5173").pathname === pathname;
    }).length;
  }

  function createAppLifecycleFetchMock(
    sourcesResponses: ReadonlyArray<() => Response>,
  ): ReturnType<typeof vi.fn<typeof fetch>> {
    let sourcesIndex = 0;
    return vi.fn<typeof fetch>(async (input) => {
      const rawUrl =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;
      const parsed = new URL(rawUrl, "http://127.0.0.1:5173");
      if (parsed.pathname === "/api/sources") {
        const factory =
          sourcesResponses[
            Math.min(sourcesIndex, sourcesResponses.length - 1)
          ];
        sourcesIndex += 1;
        return factory !== undefined ? factory() : makeJsonResponse([]);
      }
      if (parsed.pathname === "/api/radars") {
        return makeJsonResponse({ radars: [] });
      }
      if (parsed.pathname === "/api/alerts") {
        return makeJsonResponse({
          items: [],
          unread_count: 0,
          next_cursor: null,
        });
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });
  }

  it("renders connecting/connected/disconnected SSE indicators and refreshes REST state on reconnect (C7)", async () => {
    const sources: MockEventSource[] = [];
    const fetchMock = createAppLifecycleFetchMock([
      () => makeJsonResponse([]),
      () => makeJsonResponse([]),
    ]);
    vi.stubGlobal("fetch", fetchMock);

    class StubEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        sources.push(this);
      }
    }
    vi.stubGlobal("EventSource", StubEventSource);

    render(createElement(App));

    const topbar = screen.getByRole("banner");
    expect(within(topbar).getByRole("status")).toHaveTextContent("Bağlanıyor");

    await waitFor(() => {
      expect(screen.getByText(/Henüz izlenen kaynak yok/i)).toBeInTheDocument();
    });
    expect(countCallsForPath(fetchMock, "/api/sources")).toBe(1);
    expect(countCallsForPath(fetchMock, "/api/radars")).toBe(1);
    expect(countCallsForPath(fetchMock, "/api/alerts")).toBe(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sources",
      expect.objectContaining({ cache: "no-store" }),
    );
    expect(sources).toHaveLength(1);
    expect(sources[0]?.url).toBe("/api/events");

    // Stream opens and emits heartbeats -> Canlı without redundant REST refetch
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

    expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");
    expect(countCallsForPath(fetchMock, "/api/sources")).toBe(1);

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
    expect(countCallsForPath(fetchMock, "/api/sources")).toBe(1);

    // Stream errors out -> Bağlantı kesildi indicator + disconnect banner rendered
    act(() => {
      sources[0]?.emitError(EVENT_SOURCE_CONNECTING);
    });
    expect(within(topbar).getByRole("status")).toHaveTextContent("Bağlantı kesildi");
    expect(screen.getByText(/Canlı güncelleme durdu\./)).toBeInTheDocument();

    // Stream reconnects -> Canlı restored AND C7 full REST refresh runs for sources + radars + alerts
    act(() => {
      sources[0]?.emitOpen();
    });
    expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");

    await waitFor(() => {
      expect(countCallsForPath(fetchMock, "/api/sources")).toBe(2);
      expect(countCallsForPath(fetchMock, "/api/radars")).toBe(2);
      expect(countCallsForPath(fetchMock, "/api/alerts")).toBe(2);
      expect(screen.queryByText(/Canlı güncelleme durdu\./)).not.toBeInTheDocument();
    });
  });

  it("closes EventSource and aborts in-flight fetch on unmount", () => {
    const sources: MockEventSource[] = [];
    const capturedSignals: Array<AbortSignal | null | undefined> = [];
    const fetchMock = vi.fn<typeof fetch>((_input, init) => {
      capturedSignals.push(init?.signal);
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
    expect(capturedSignals.length).toBeGreaterThanOrEqual(1);
    for (const signal of capturedSignals) {
      expect(signal?.aborted).toBe(false);
    }

    unmount();

    expect(sources[0]?.closed).toBe(true);
    expect(sources[0]?.listenerCount()).toBe(0);
    for (const signal of capturedSignals) {
      expect(signal?.aborted).toBe(true);
    }
  });

  it("recovers automatically and refreshes REST state when EventSource closes during backend restart", async () => {
    vi.useFakeTimers();
    const sources: MockEventSource[] = [];
    const fetchMock = createAppLifecycleFetchMock([
      () => makeJsonResponse([]),
      () => makeJsonResponse([]),
    ]);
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
    expect(countCallsForPath(fetchMock, "/api/sources")).toBe(1);

    const topbar = screen.getByRole("banner");
    act(() => {
      sources[0]?.emitOpen();
      sources[0]?.emitError(EVENT_SOURCE_CLOSED);
    });
    expect(within(topbar).getByRole("status")).toHaveTextContent("Bağlantı kesildi");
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

    expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");
    expect(countCallsForPath(fetchMock, "/api/sources")).toBe(2);
    expect(countCallsForPath(fetchMock, "/api/radars")).toBe(2);
    expect(countCallsForPath(fetchMock, "/api/alerts")).toBe(2);
  });

  it("displays an error alert on failed /api/sources and clears it after reconnect refresh", async () => {
    const sources: MockEventSource[] = [];
    const fetchMock = createAppLifecycleFetchMock([
      () => makeJsonResponse({ detail: "Database is not initialized" }, 503),
      () => makeJsonResponse([]),
    ]);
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
      expect(screen.getByRole("alert")).toHaveTextContent("Database is not initialized");
    });

    act(() => {
      sources[0]?.emitError(EVENT_SOURCE_CONNECTING);
      sources[0]?.emitOpen();
    });

    await waitFor(() => {
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.getByText(/Henüz izlenen kaynak yok/i)).toBeInTheDocument();
    });
  });

  it("parses M4b browser_available and browser_sandbox_mode fields in parseHealthResponse", () => {
    const sandboxed = parseHealthResponse({
      status: "ok",
      version: "0.1.0",
      db_journal_mode: "wal",
      schema_version: "0007_m4a_self_healing",
      dev_loopback_allow: [],
      sandbox_image_pin_source: "none",
      llm_configured: true,
      browser_available: true,
      browser_sandbox_mode: "sandboxed",
    });
    expect(sandboxed).not.toBeNull();
    expect(sandboxed?.browser_available).toBe(true);
    expect(sandboxed?.browser_sandbox_mode).toBe("sandboxed");

    const fallbackMode = parseHealthResponse({
      status: "ok",
      version: "0.1.0",
      db_journal_mode: "wal",
      schema_version: "0007_m4a_self_healing",
      browser_available: true,
      browser_sandbox_mode: "no_sandbox_fallback",
    });
    expect(fallbackMode?.browser_available).toBe(true);
    expect(fallbackMode?.browser_sandbox_mode).toBe("no_sandbox_fallback");

    // Defaults when omitted for backward compatibility
    const defaults = parseHealthResponse({
      status: "ok",
      version: "0.1.0",
      db_journal_mode: "wal",
      schema_version: null,
    });
    expect(defaults?.browser_available).toBe(false);
    expect(defaults?.browser_sandbox_mode).toBe("unavailable");

    // Reject invalid values
    expect(
      parseHealthResponse({
        status: "ok",
        version: "0.1.0",
        db_journal_mode: "wal",
        schema_version: null,
        browser_available: "yes",
      }),
    ).toBeNull();
    expect(
      parseHealthResponse({
        status: "ok",
        version: "0.1.0",
        db_journal_mode: "wal",
        schema_version: null,
        browser_sandbox_mode: "privileged",
      }),
    ).toBeNull();
  });

  it("parses and dispatches typed action.pending SSE events and rejects unscoped envelopes", () => {
    const validRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000099",
      ts: "2026-12-12T10:00:00Z",
      radar_id: "rad_1",
      source_id: "src_1",
      run_id: null,
      type: "action.pending",
      payload: {
        action_id: "act_1",
        brief_id: "brf_1",
        server_id: "mcp_1",
        server_name: "Calendar MCP",
        tool_name: "create_task",
        title: "Create follow-up task",
        expires_at: "2026-12-19T10:00:00Z",
      },
    });
    const parsed = parseSSEEvent(validRaw);
    expect(parsed).not.toBeNull();
    expect(parsed?.type).toBe("action.pending");
    if (parsed?.type === "action.pending") {
      expect(parsed.payload.action_id).toBe("act_1");
      expect(parsed.payload.tool_name).toBe("create_task");
    }

    // Both radar_id and source_id null must be rejected (matches run_events CHECK).
    const unscopedRaw = JSON.stringify({
      v: 1,
      event_id: "01JFA000000000000000000100",
      ts: "2026-12-12T10:00:00Z",
      radar_id: null,
      source_id: null,
      run_id: null,
      type: "action.pending",
      payload: {
        action_id: "act_2",
        brief_id: null,
        server_id: null,
        server_name: "Calendar MCP",
        tool_name: "create_task",
        title: "Missing scope",
        expires_at: "2026-12-19T10:00:00Z",
      },
    });
    expect(parseSSEEvent(unscopedRaw)).toBeNull();

    // Verify EventSource listener registration and delivery for action.pending
    const sources: MockEventSource[] = [];
    const received: SSEEvent[] = [];
    const conn = createSSEConnection(
      "/api/events",
      { onEvent: (ev) => received.push(ev) },
      (url) => {
        const src = new MockEventSource(url);
        sources.push(src);
        return src;
      },
    );
    expect(sources[0]?.listenerCount("action.pending")).toBe(1);
    sources[0]?.emitEvent("action.pending", validRaw);
    expect(received.some((e) => e.type === "action.pending")).toBe(true);
    conn.close();
  });
});
