import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  ChangeEventDTO,
  ChangeEventsListResponse,
  RecordDTO,
  RecordsListResponse,
  RunTriggerResponse,
  SourceDetailDTO,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  EVENT_SOURCE_CLOSED,
  EVENT_SOURCE_CONNECTING,
  EVENT_SOURCE_OPEN,
  type EventSourceLike,
  type SSEEvent,
} from "../api/sseClient";
import {
  DEFAULT_INVALIDATION_DEBOUNCE_MS,
  RUN_CONFLICT_NOTICE_TR,
  useSourceMonitor,
} from "./useSourceMonitor";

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

  emitSSE(event: SSEEvent): void {
    this.dispatch(
      event.type,
      new MessageEvent(event.type, { data: JSON.stringify(event) }),
    );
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

interface Deferred<T> {
  readonly promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeJsonResponse(
  body: unknown,
  status = 200,
  statusText = "",
): Response {
  return new Response(JSON.stringify(body), {
    status,
    statusText,
    headers: { "Content-Type": "application/json" },
  });
}

function makeSourceSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src_alpha",
    name: "Alpha Scholarships",
    seed_url: "http://127.0.0.1:8765/announcements",
    active_spec_version: 1,
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 2,
    last_run_at: "2026-12-10T08:00:00Z",
    last_healthy_at: "2026-12-10T08:00:00Z",
    last_run_status: "ok",
    ...overrides,
  };
}

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    ...makeSourceSummary(),
    record_key: ["id"],
    record_schema: {
      fields: [
        { name: "id", type: "str", required: true, track_changes: false },
        { name: "title", type: "str", required: true, track_changes: true },
        { name: "deadline", type: "date", required: true, track_changes: true },
        { name: "stipend", type: "int", required: false, track_changes: true },
        { name: "url", type: "url", required: false, track_changes: true },
      ],
    },
    last_error_message: null,
    ...overrides,
  };
}

function makeRecord(overrides: Partial<RecordDTO> = {}): RecordDTO {
  return {
    record_key: "ann-01",
    data: {
      id: "ann-01",
      title: "Alpha Grant",
      deadline: "2026-07-01",
      stipend: 1500,
      url: "http://127.0.0.1:8765/a/1",
    },
    status: "active",
    first_seen: "2026-12-09T08:00:00Z",
    last_seen: "2026-12-10T08:00:00Z",
    ...overrides,
  };
}

function makeRecordsResponse(
  overrides: Partial<RecordsListResponse> = {},
): RecordsListResponse {
  return {
    source_id: "src_alpha",
    is_stale: false,
    records: [makeRecord()],
    total_count: 1,
    next_cursor: null,
    ...overrides,
  };
}

function makeChangeEvent(
  overrides: Partial<ChangeEventDTO> = {},
): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_alpha",
    run_id: "run_02",
    record_key: "ann-01",
    kind: "changed",
    changed_fields: ["stipend"],
    before: { stipend: 1500 },
    after: { stipend: 1750 },
    quarantined: false,
    created_at: "2026-12-10T08:00:00Z",
    ...overrides,
  };
}

function makeEventsResponse(
  overrides: Partial<ChangeEventsListResponse> = {},
): ChangeEventsListResponse {
  return {
    source_id: "src_alpha",
    events: [makeChangeEvent()],
    total_count: 1,
    next_cursor: null,
    ...overrides,
  };
}

function makeRunTriggerResponse(
  overrides: Partial<RunTriggerResponse> = {},
): RunTriggerResponse {
  return {
    run_id: "run_03",
    source_id: "src_alpha",
    status: "ok",
    records_extracted: 3,
    changes_detected: 2,
    health_state: "healthy",
    is_stale: false,
    duration_ms: 120.5,
    ...overrides,
  };
}

function makeRunStartedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_01",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:00Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "run.started",
    payload: { spec_version: 1, trigger: "manual" },
  };
}

function makeFetchCompletedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_02",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:01Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "fetch.completed",
    payload: {
      bundle_id: "bnd_01",
      document_count: 1,
      status: "ok",
      error_code: null,
    },
  };
}

function makeExtractCompletedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_03",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:02Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "extract.completed",
    payload: {
      status: "ok",
      record_count: 3,
      fill_rate: 1,
    },
  };
}

function makeDiffComputedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_04",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:03Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "diff.computed",
    payload: {
      baseline: false,
      new_count: 1,
      changed_count: 1,
      gone_count: 0,
      bulk_summary: false,
      quarantined: false,
    },
  };
}

function makeHealthChangedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_05",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:03Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "health.changed",
    payload: {
      previous_state: "healthy",
      new_state: "suspect",
      reason: "silent_empty",
      consecutive_suspect_runs: 1,
    },
  };
}

function makeRunFinishedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_06",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:04Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "run.finished",
    payload: {
      status: "ok",
      records_extracted: 3,
      changes_detected: 2,
      health_state: "healthy",
      is_stale: false,
      duration_ms: 120.5,
    },
  };
}

function makeHeartbeatEvent(seq = 1, eventId = "sse_hb_01"): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:05Z",
    radar_id: null,
    source_id: null,
    run_id: null,
    type: "system.heartbeat",
    payload: {
      seq,
      server_time: "2026-12-10T09:00:05Z",
    },
  };
}

function getRequestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") {
    return input;
  }
  if (input instanceof URL) {
    return input.toString();
  }
  return input.url;
}

async function flushMicrotasks(rounds = 8): Promise<void> {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
  }
}

interface MockBackendState {
  sources: SourceSummaryDTO[];
  details: Record<string, SourceDetailDTO>;
  records: Record<string, Record<string, RecordsListResponse>>;
  events: Record<string, Record<string, ChangeEventsListResponse>>;
  runHandler?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
}

function createRoutedFetch(state: MockBackendState) {
  const requests: Array<{
    url: string;
    method: string;
    init: RequestInit | undefined;
  }> = [];

  const fetchMock = vi.fn<typeof fetch>(
    async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const url = getRequestUrl(input);
      const method = (init?.method ?? "GET").toUpperCase();
      requests.push({ url, method, init });

      if (url === "/api/sources" && method === "GET") {
        return makeJsonResponse(state.sources);
      }

      const runMatch = /^\/api\/sources\/([^/?]+)\/run$/.exec(url);
      if (runMatch !== null && method === "POST") {
        const sourceId = decodeURIComponent(runMatch[1] ?? "");
        if (state.runHandler !== undefined) {
          return await state.runHandler(sourceId, init);
        }
        return makeJsonResponse(makeRunTriggerResponse({ source_id: sourceId }));
      }

      const recordsMatch = /^\/api\/sources\/([^/?]+)\/records(?:\?(.*))?$/.exec(
        url,
      );
      if (recordsMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(recordsMatch[1] ?? "");
        const params = new URLSearchParams(recordsMatch[2] ?? "");
        const cursorKey = params.get("cursor") ?? "__head__";
        const payload = state.records[sourceId]?.[cursorKey];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      const eventsMatch =
        /^\/api\/sources\/([^/?]+)\/change-events(?:\?(.*))?$/.exec(url);
      if (eventsMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(eventsMatch[1] ?? "");
        const params = new URLSearchParams(eventsMatch[2] ?? "");
        const cursorKey = params.get("cursor") ?? "__head__";
        const payload = state.events[sourceId]?.[cursorKey];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      const detailMatch = /^\/api\/sources\/([^/?]+)$/.exec(url);
      if (detailMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(detailMatch[1] ?? "");
        const payload = state.details[sourceId];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      return makeJsonResponse({ detail: `Unhandled ${method} ${url}` }, 404);
    },
  );

  return { fetchMock, requests };
}

function createTwoSourceBackend(): MockBackendState {
  const alphaSummary = makeSourceSummary({
    source_id: "src_alpha",
    name: "Alpha Scholarships",
    active_record_count: 2,
  });
  const betaSummary = makeSourceSummary({
    source_id: "src_beta",
    name: "Beta Fellowships",
    active_record_count: 1,
    health_state: "suspect",
    is_stale: true,
    consecutive_suspect_runs: 1,
  });

  return {
    sources: [alphaSummary, betaSummary],
    details: {
      src_alpha: makeSourceDetail(alphaSummary),
      src_beta: makeSourceDetail(betaSummary),
    },
    records: {
      src_alpha: {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({
              record_key: "ann-02",
              data: {
                id: "ann-02",
                title: "Second Grant",
                deadline: "2026-08-01",
                stipend: 2000,
                url: "http://127.0.0.1:8765/a/2",
              },
            }),
          ],
          total_count: 2,
          next_cursor: null,
        }),
      },
      src_beta: {
        __head__: makeRecordsResponse({
          source_id: "src_beta",
          is_stale: true,
          records: [
            makeRecord({
              record_key: "beta-01",
              data: {
                id: "beta-01",
                title: "Beta Fellowship",
                deadline: "2026-09-15",
                stipend: 3000,
                url: "http://127.0.0.1:8765/b/1",
              },
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      },
    },
    events: {
      src_alpha: {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "evt_a1", source_id: "src_alpha" })],
          total_count: 1,
          next_cursor: null,
        }),
      },
      src_beta: {
        __head__: makeEventsResponse({
          source_id: "src_beta",
          events: [
            makeChangeEvent({
              event_id: "evt_b1",
              source_id: "src_beta",
              record_key: "beta-01",
              kind: "new",
              changed_fields: [],
              before: null,
              after: { title: "Beta Fellowship" },
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      },
    },
  };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("useSourceMonitor", () => {
  describe("initial hydration and auto-selection", () => {
    it("hydrates sources on mount, auto-selects first source, and fetches detail, records(status=all&limit=50), and change-events(limit=50) in parallel", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const eventSourceFactory = (url: string): EventSourceLike => {
        const es = new MockEventSource(url);
        sseSources.push(es);
        return es;
      };

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory }),
      );

      expect(result.current.isInitialLoading).toBe(true);
      expect(result.current.sseStatus).toBe("connecting");
      expect(sseSources).toHaveLength(1);
      expect(sseSources[0]?.url).toBe("/api/events");

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.error).toBeNull();
      expect(result.current.sources).toHaveLength(2);
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.detail?.source_id).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsTotalCount).toBe(2);
      expect(result.current.recordsNextCursor).toBeNull();
      expect(result.current.recordsIsStale).toBe(false);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_a1",
      ]);
      expect(result.current.eventsTotalCount).toBe(1);
      expect(result.current.eventsNextCursor).toBeNull();

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);

      // Opening SSE transitions connecting -> connected WITHOUT duplicating initial REST fetches
      act(() => {
        sseSources[0]?.emitOpen();
      });
      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.sseStatus).toBe("connected");
      expect(requests).toHaveLength(4);
    });

    it("preserves initialSourceId when present in sources and falls back to first source when absent", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const eventSourceFactory = (url: string): EventSourceLike => {
        const es = new MockEventSource(url);
        sseSources.push(es);
        return es;
      };

      const { result: kept } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory,
          initialSourceId: "src_beta",
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(kept.current.selectedSourceId).toBe("src_beta");
      expect(kept.current.detail?.source_id).toBe("src_beta");
      expect(kept.current.recordsIsStale).toBe(true);
      expect(kept.current.records.map((r) => r.record_key)).toEqual(["beta-01"]);

      const { result: fallback } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory,
          initialSourceId: "src_missing",
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(fallback.current.selectedSourceId).toBe("src_alpha");
      expect(fallback.current.detail?.source_id).toBe("src_alpha");
    });

    it("handles an empty sources list cleanly without issuing source detail requests", async () => {
      const state: MockBackendState = {
        sources: [],
        details: {},
        records: {},
        events: {},
      };
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.sources).toEqual([]);
      expect(result.current.selectedSourceId).toBeNull();
      expect(result.current.detail).toBeNull();
      expect(result.current.records).toEqual([]);
      expect(result.current.changeEvents).toEqual([]);
      expect(result.current.error).toBeNull();
      expect(requests.map((r) => r.url)).toEqual(["/api/sources"]);
    });

    it("surfaces initial fetch errors gracefully and clears isInitialLoading", async () => {
      const fetchMock = vi
        .fn<typeof fetch>()
        .mockResolvedValue(
          makeJsonResponse({ detail: "Database temporarily unavailable" }, 503),
        );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.error).toBe("Database temporarily unavailable");
      expect(result.current.sources).toEqual([]);
    });
  });

  describe("coalesced SSE invalidation", () => {
    it("coalesces a rapid 5-event run burst into 1 immediate REST refresh on run.finished with zero trailing debounce refetch", async () => {
      vi.useFakeTimers();
      expect(DEFAULT_INVALIDATION_DEBOUNCE_MS).toBe(80);

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const eventSourceFactory = (url: string): EventSourceLike => {
        const es = new MockEventSource(url);
        sseSources.push(es);
        return es;
      };

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory,
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const es = sseSources[0];
      expect(es).toBeDefined();
      act(() => {
        es?.emitOpen();
      });

      // Clear recorded initial hydration requests (4 requests)
      expect(requests).toHaveLength(4);
      requests.length = 0;

      // Backend updates to v2 state for src_alpha
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        active_record_count: 3,
        last_run_at: "2026-12-10T09:00:04Z",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
            makeRecord({
              record_key: "ann-03",
              data: {
                id: "ann-03",
                title: "Brand New Grant",
                deadline: "2026-10-01",
                stipend: 2500,
                url: "http://127.0.0.1:8765/a/3",
              },
            }),
          ],
          total_count: 3,
          next_cursor: null,
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            makeChangeEvent({
              event_id: "evt_v2_new",
              run_id: "run_03",
              record_key: "ann-03",
              kind: "new",
              changed_fields: [],
              before: null,
              after: { title: "Brand New Grant" },
              created_at: "2026-12-10T09:00:04Z",
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      };

      // Emit 4 non-terminal events over 30ms -> zero REST refreshes yet
      act(() => {
        es?.emitSSE(makeRunStartedEvent("src_alpha", "run_03", "e1"));
      });
      expect(result.current.isRunning).toBe(true);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      act(() => {
        es?.emitSSE(makeFetchCompletedEvent("src_alpha", "run_03", "e2"));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      act(() => {
        es?.emitSSE(makeExtractCompletedEvent("src_alpha", "run_03", "e3"));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      act(() => {
        es?.emitSSE(makeDiffComputedEvent("src_alpha", "run_03", "e4"));
      });

      expect(requests).toHaveLength(0);

      // 5th event (run.finished) flushes immediately, canceling pending debounce timer
      await act(async () => {
        es?.emitSSE(makeRunFinishedEvent("src_alpha", "run_03", "e5"));
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);
      // Exactly 1 full refresh bundle (sources + detail + records + change-events)
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
        "ann-03",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_v2_new",
      ]);

      // Advancing past debounce window triggers zero trailing duplicate fetches
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(4);
    });

    it("debounces non-terminal SSE events and flushes once after invalidationDebounceMs", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      act(() => {
        sseSources[0]?.emitSSE(makeRunStartedEvent("src_alpha", "run_04", "d1"));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(50);
      });
      act(() => {
        sseSources[0]?.emitSSE(
          makeFetchCompletedEvent("src_alpha", "run_04", "d2"),
        );
      });
      // Still 50ms after second event (< 80ms) -> 0 refreshes
      await act(async () => {
        await vi.advanceTimersByTimeAsync(79);
      });
      expect(requests).toHaveLength(0);

      // At 80ms after last non-terminal event -> exactly 1 full refresh
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(4);
      expect(result.current.isRunning).toBe(true);
    });

    it("flushes immediately on health.changed without waiting for debounce timer", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        health_state: "suspect",
        is_stale: true,
        consecutive_suspect_runs: 1,
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      act(() => {
        sseSources[0]?.emitSSE(makeExtractCompletedEvent("src_alpha", "run_05", "h1"));
      });
      expect(requests).toHaveLength(0);

      await act(async () => {
        sseSources[0]?.emitSSE(makeHealthChangedEvent("src_alpha", "run_05", "h2"));
        await flushMicrotasks();
      });

      expect(requests).toHaveLength(4);
      expect(result.current.detail?.health_state).toBe("suspect");

      // Debounce timer was canceled — advancing timers does not refetch again
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(4);
    });

    it("ignores system.heartbeat events and refreshes only sidebar sources for non-selected source events", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Heartbeat must NEVER trigger REST traffic
      await act(async () => {
        sseSources[0]?.emitSSE(makeHeartbeatEvent(1, "hb1"));
        sseSources[0]?.emitSSE(makeHeartbeatEvent(2, "hb2"));
        await vi.advanceTimersByTimeAsync(300);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(0);

      // Update beta in sidebar; selected source is still src_alpha
      state.sources[1] = makeSourceSummary({
        source_id: "src_beta",
        name: "Beta Fellowships",
        health_state: "healthy",
        is_stale: false,
        active_record_count: 9,
      });

      await act(async () => {
        sseSources[0]?.emitSSE(makeRunStartedEvent("src_beta", "run_b1", "ob1"));
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_beta", "run_b1", "ob2"));
        await flushMicrotasks();
      });

      // Only GET /api/sources is fetched; active src_alpha detail/records/events untouched
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
      ]);
      expect(result.current.isRunning).toBe(false);
      expect(
        result.current.sources.find((s) => s.source_id === "src_beta")
          ?.active_record_count,
      ).toBe(9);
      expect(result.current.selectedSourceId).toBe("src_alpha");
    });

    it("preserves full invalidation scope when a selected-source event and another-source event coalesce in the same burst", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Selected source emits diff.computed (full scope), then other source finishes immediately
      await act(async () => {
        sseSources[0]?.emitSSE(makeDiffComputedEvent("src_alpha", "run_a9", "m1"));
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_beta", "run_b9", "m2"));
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);
    });
  });

  describe("full reconnect hydration (disconnected -> connected)", () => {
    it("unconditionally performs a full REST refresh on disconnected -> connected so zero outage changes are lost and reconciles stale isRunning", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          reconnectDelayMs: 500,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const firstEs = sseSources[0];
      act(() => {
        firstEs?.emitOpen();
      });
      expect(result.current.sseStatus).toBe("connected");

      // A run starts before disconnect
      act(() => {
        firstEs?.emitSSE(makeRunStartedEvent("src_alpha", "run_outage", "o1"));
      });
      expect(result.current.isRunning).toBe(true);

      requests.length = 0;

      // SSE disconnects (CLOSED -> triggers reconnect after 500ms)
      act(() => {
        firstEs?.emitError(EVENT_SOURCE_CLOSED);
      });
      expect(result.current.sseStatus).toBe("disconnected");
      // Existing table stays readable during disconnect
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);

      // While disconnected, the run finishes on the backend and adds ann-99 + change event
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        active_record_count: 3,
        last_run_at: "2026-12-10T09:15:00Z",
        last_run_status: "ok",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
            makeRecord({
              record_key: "ann-99",
              data: {
                id: "ann-99",
                title: "Added During Outage",
                deadline: "2026-11-01",
                stipend: 4000,
                url: "http://127.0.0.1:8765/a/99",
              },
            }),
          ],
          total_count: 3,
          next_cursor: null,
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            makeChangeEvent({
              event_id: "evt_outage_new",
              run_id: "run_outage",
              record_key: "ann-99",
              kind: "new",
              changed_fields: [],
              before: null,
              after: { title: "Added During Outage" },
              created_at: "2026-12-10T09:15:00Z",
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      };

      // Advance reconnect delay -> second EventSource opens -> disconnected -> connected
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
      });
      expect(sseSources).toHaveLength(2);
      const secondEs = sseSources[1];

      await act(async () => {
        secondEs?.emitOpen();
        await flushMicrotasks();
      });

      expect(result.current.sseStatus).toBe("connected");
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
        "ann-99",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_outage_new",
      ]);
      // Missed run.finished during disconnect is reconciled cleanly from fresh backend state
      expect(result.current.isRunning).toBe(false);
    });
  });

  describe("rapid source switching and stale response protection", () => {
    it("aborts superseded in-flight fetches on rapid switching and ignores stale out-of-order responses", async () => {
      const alphaSummary = makeSourceSummary({ source_id: "src_alpha", name: "Alpha" });
      const betaSummary = makeSourceSummary({ source_id: "src_beta", name: "Beta" });
      const gammaSummary = makeSourceSummary({ source_id: "src_gamma", name: "Gamma" });

      const betaSignals: AbortSignal[] = [];
      const betaDeferreds: Array<Deferred<Response>> = [];

      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);

          if (url === "/api/sources") {
            return makeJsonResponse([alphaSummary, betaSummary, gammaSummary]);
          }
          if (url === "/api/sources/src_alpha") {
            return makeJsonResponse(makeSourceDetail(alphaSummary));
          }
          if (url.startsWith("/api/sources/src_alpha/records")) {
            return makeJsonResponse(
              makeRecordsResponse({
                source_id: "src_alpha",
                records: [makeRecord({ record_key: "alpha-1" })],
                total_count: 1,
              }),
            );
          }
          if (url.startsWith("/api/sources/src_alpha/change-events")) {
            return makeJsonResponse(
              makeEventsResponse({
                source_id: "src_alpha",
                events: [makeChangeEvent({ event_id: "evt_alpha", source_id: "src_alpha" })],
                total_count: 1,
              }),
            );
          }

          // Deliberately hold src_beta requests open (even ignoring signal.aborted to prove seq guard works too!)
          if (url.startsWith("/api/sources/src_beta")) {
            if (init?.signal !== undefined && init.signal !== null) {
              betaSignals.push(init.signal);
            }
            const deferred = createDeferred<Response>();
            betaDeferreds.push(deferred);
            return deferred.promise;
          }

          if (url === "/api/sources/src_gamma") {
            return makeJsonResponse(makeSourceDetail(gammaSummary));
          }
          if (url.startsWith("/api/sources/src_gamma/records")) {
            return makeJsonResponse(
              makeRecordsResponse({
                source_id: "src_gamma",
                records: [makeRecord({ record_key: "gamma-1" })],
                total_count: 1,
              }),
            );
          }
          if (url.startsWith("/api/sources/src_gamma/change-events")) {
            return makeJsonResponse(
              makeEventsResponse({
                source_id: "src_gamma",
                events: [makeChangeEvent({ event_id: "evt_gamma", source_id: "src_gamma" })],
                total_count: 1,
              }),
            );
          }

          return makeJsonResponse({ detail: "Not found" }, 404);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["alpha-1"]);

      // Rapid switch: src_alpha -> src_beta -> src_gamma before src_beta finishes
      act(() => {
        result.current.selectSource("src_beta");
      });
      expect(result.current.selectedSourceId).toBe("src_beta");
      expect(result.current.isSourceLoading).toBe(true);
      expect(betaSignals).toHaveLength(3);
      expect(betaSignals.every((s) => !s.aborted)).toBe(true);

      await act(async () => {
        result.current.selectSource("src_gamma");
        await flushMicrotasks();
      });

      // Every superseded src_beta fetch was aborted immediately
      expect(betaSignals.every((s) => s.aborted)).toBe(true);
      expect(result.current.selectedSourceId).toBe("src_gamma");
      expect(result.current.isSourceLoading).toBe(false);
      expect(result.current.detail?.source_id).toBe("src_gamma");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["gamma-1"]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual(["evt_gamma"]);

      // Even if stale src_beta responses resolve late out-of-order, they NEVER overwrite src_gamma
      await act(async () => {
        betaDeferreds[0]?.resolve(makeJsonResponse(makeSourceDetail(betaSummary)));
        betaDeferreds[1]?.resolve(
          makeJsonResponse(
            makeRecordsResponse({
              source_id: "src_beta",
              records: [makeRecord({ record_key: "stale-beta-1" })],
              total_count: 1,
            }),
          ),
        );
        betaDeferreds[2]?.resolve(
          makeJsonResponse(
            makeEventsResponse({
              source_id: "src_beta",
              events: [makeChangeEvent({ event_id: "stale_evt_beta", source_id: "src_beta" })],
              total_count: 1,
            }),
          ),
        );
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_gamma");
      expect(result.current.detail?.source_id).toBe("src_gamma");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["gamma-1"]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual(["evt_gamma"]);
    });

    it("ignores stale superseded full-refresh responses when a newer refresh completes first", async () => {
      const state = createTwoSourceBackend();
      let detailCallCount = 0;
      const staleDetailDeferred = createDeferred<Response>();

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url === "/api/sources/src_alpha" && (init?.method ?? "GET") === "GET") {
            detailCallCount += 1;
            if (detailCallCount === 2) {
              // Refresh #1 hangs
              return staleDetailDeferred.promise;
            }
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // Start Refresh #1 (hangs on detail)
      let refresh1Promise: Promise<void> | undefined;
      act(() => {
        refresh1Promise = result.current.refresh();
      });

      // Update backend to newer timestamp and trigger Refresh #2 (supersedes #1)
      state.details["src_alpha"] = makeSourceDetail({
        source_id: "src_alpha",
        last_run_at: "2026-12-10T11:00:00Z",
      });

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.detail?.last_run_at).toBe("2026-12-10T11:00:00Z");

      // Now stale Refresh #1 resolves with older timestamp -> MUST be ignored
      await act(async () => {
        staleDetailDeferred.resolve(
          makeJsonResponse(
            makeSourceDetail({
              source_id: "src_alpha",
              last_run_at: "2026-12-10T07:00:00Z",
            }),
          ),
        );
        await refresh1Promise;
        await flushMicrotasks();
      });

      expect(result.current.detail?.last_run_at).toBe("2026-12-10T11:00:00Z");
    });

    it("falls back to the first remaining source when the selected source is removed on full refresh", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
          initialSourceId: "src_beta",
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      expect(result.current.selectedSourceId).toBe("src_beta");
      expect(result.current.detail?.source_id).toBe("src_beta");

      // Backend removes src_beta before next full refresh
      state.sources = state.sources.filter((s) => s.source_id !== "src_beta");
      delete state.details["src_beta"];
      delete state.records["src_beta"];
      delete state.events["src_beta"];

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.detail?.source_id).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.error).toBeNull();
    });
  });

  describe("manual triggerRun (200 OK, 409 Conflict, errors, and SSE reconciliation)", () => {
    it("sends POST /api/sources/{id}/run with JSON {} body, sets isRunning while pending, clears on 200, and refreshes data", async () => {
      const state = createTwoSourceBackend();
      const runDeferred = createDeferred<Response>();
      let capturedRunInit: RequestInit | undefined;
      let runPostCalls = 0;

      state.runHandler = (_sourceId, init) => {
        runPostCalls += 1;
        capturedRunInit = init;
        return runDeferred.promise;
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);

      // Start triggerRun (and verify duplicate concurrent click is ignored)
      let runPromise: Promise<void> | undefined;
      act(() => {
        runPromise = result.current.triggerRun();
        void result.current.triggerRun();
      });

      expect(result.current.isRunning).toBe(true);
      expect(runPostCalls).toBe(1);
      expect(capturedRunInit?.method).toBe("POST");
      expect(capturedRunInit?.body).toBe("{}");
      const headers = new Headers(capturedRunInit?.headers);
      expect(headers.get("content-type")).toBe("application/json");
      expect(headers.get("accept")).toBe("application/json");

      // Backend updates after run completes
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
            makeRecord({ record_key: "ann-after-run" }),
          ],
          total_count: 3,
        }),
      };

      await act(async () => {
        runDeferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_manual_1", source_id: "src_alpha" }),
          ),
        );
        await runPromise;
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);
      expect(result.current.error).toBeNull();
      expect(result.current.runNotice).toBeNull();
      expect(result.current.records.map((r) => r.record_key)).toContain(
        "ann-after-run",
      );
    });

    it("handles 409 Conflict with calm runNotice ('Kontrol zaten sürüyor'), zero error banner, and refreshes state", async () => {
      const state = createTwoSourceBackend();
      state.runHandler = () =>
        makeJsonResponse(
          { detail: "Run already in progress for source src_alpha" },
          409,
        );

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Backend reports source is currently running when refreshed after 409
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        last_run_status: "running",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      await act(async () => {
        await result.current.triggerRun();
        await flushMicrotasks();
      });

      expect(result.current.runNotice).toBe(RUN_CONFLICT_NOTICE_TR);
      expect(result.current.runNotice).toBe("Kontrol zaten sürüyor");
      expect(result.current.error).toBeNull();
      expect(result.current.isRunning).toBe(true);
      // Verify state refresh happened after 409
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "POST /api/sources/src_alpha/run",
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);

      // When SSE run.finished arrives, runNotice clears and isRunning reconciles to false
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        last_run_status: "ok",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_409", "f409"));
        await flushMicrotasks();
      });

      expect(result.current.runNotice).toBeNull();
      expect(result.current.isRunning).toBe(false);
    });

    it("clears isRunning immediately when SSE run.finished arrives before POST /run resolves and skips redundant duplicate refresh", async () => {
      const state = createTwoSourceBackend();
      const runDeferred = createDeferred<Response>();
      state.runHandler = () => runDeferred.promise;

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      let runPromise: Promise<void> | undefined;
      act(() => {
        runPromise = result.current.triggerRun();
      });
      expect(result.current.isRunning).toBe(true);

      // SSE run.finished arrives slightly before HTTP 200 resolves
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_sync", "rs1"));
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(false);
      // 1 POST + 1 full refresh (4 GETs) = 5
      expect(requests).toHaveLength(5);

      // Now HTTP 200 resolves with the SAME run_id -> no duplicate refresh
      await act(async () => {
        runDeferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_sync", source_id: "src_alpha" }),
          ),
        );
        await runPromise;
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(5);
      expect(result.current.isRunning).toBe(false);
    });

    it("surfaces non-409 triggerRun errors into error state and clears isRunning", async () => {
      const state = createTwoSourceBackend();
      state.runHandler = () =>
        makeJsonResponse({ detail: "Runner failed unexpectedly" }, 500);

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      await act(async () => {
        await result.current.triggerRun();
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);
      expect(result.current.runNotice).toBeNull();
      expect(result.current.error).toBe("Runner failed unexpectedly");
    });

    it("does not let a late HTTP response from an earlier triggerRun clear isRunning for a subsequent manual run", async () => {
      const state = createTwoSourceBackend();
      const run1Deferred = createDeferred<Response>();
      const run2Deferred = createDeferred<Response>();
      let runCalls = 0;

      state.runHandler = () => {
        runCalls += 1;
        return runCalls === 1 ? run1Deferred.promise : run2Deferred.promise;
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });

      // Run #1 starts; SSE run.finished arrives before HTTP #1 settles
      let run1Promise: Promise<void> | undefined;
      act(() => {
        run1Promise = result.current.triggerRun();
      });
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_1", "r1f"));
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(false);

      // Run #2 starts immediately before HTTP #1 resolves
      let run2Promise: Promise<void> | undefined;
      act(() => {
        run2Promise = result.current.triggerRun();
      });
      expect(result.current.isRunning).toBe(true);

      // Late HTTP #1 settles -> must NOT clear isRunning for Run #2
      await act(async () => {
        run1Deferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_1", source_id: "src_alpha" }),
          ),
        );
        await run1Promise;
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(true);

      // HTTP #2 settles -> now isRunning clears cleanly
      await act(async () => {
        run2Deferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_2", source_id: "src_alpha" }),
          ),
        );
        await run2Promise;
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(false);
    });
  });

  describe("cursor pagination (loadMoreRecords & loadMoreEvents)", () => {
    it("appends next record and event pages using next_cursor, deduplicates overlapping items, and resets to fresh head on full refresh", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
          ],
          total_count: 4,
          next_cursor: "cur_r2",
        }),
        cur_r2: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            // Overlap with ann-02 to verify defensive deduplication by record_key
            makeRecord({ record_key: "ann-02" }),
            makeRecord({ record_key: "ann-03" }),
            makeRecord({ record_key: "ann-04" }),
          ],
          total_count: 4,
          next_cursor: null,
        }),
      };

      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            makeChangeEvent({ event_id: "evt_01" }),
            makeChangeEvent({ event_id: "evt_02" }),
          ],
          total_count: 4,
          next_cursor: "cur_e2",
        }),
        cur_e2: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            // Overlap with evt_02 to verify defensive deduplication by event_id
            makeChangeEvent({ event_id: "evt_02" }),
            makeChangeEvent({ event_id: "evt_03" }),
            makeChangeEvent({ event_id: "evt_04" }),
          ],
          total_count: 4,
          next_cursor: null,
        }),
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsNextCursor).toBe("cur_r2");
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_01",
        "evt_02",
      ]);
      expect(result.current.eventsNextCursor).toBe("cur_e2");

      requests.length = 0;

      // Load page 2 of records
      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources/src_alpha/records?status=all&limit=50&cursor=cur_r2",
      ]);
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
        "ann-03",
        "ann-04",
      ]);
      expect(result.current.recordsNextCursor).toBeNull();
      expect(result.current.isLoadingMoreRecords).toBe(false);

      // Calling again with null cursor is a no-op
      requests.length = 0;
      await act(async () => {
        await result.current.loadMoreRecords();
      });
      expect(requests).toHaveLength(0);

      // Load page 2 of change events
      await act(async () => {
        await result.current.loadMoreEvents();
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources/src_alpha/change-events?limit=50&cursor=cur_e2",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_01",
        "evt_02",
        "evt_03",
        "evt_04",
      ]);
      expect(result.current.eventsNextCursor).toBeNull();
      expect(result.current.isLoadingMoreEvents).toBe(false);

      // Full refresh resets both lists and cursors cleanly to fresh head
      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsNextCursor).toBe("cur_r2");
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_01",
        "evt_02",
      ]);
      expect(result.current.eventsNextCursor).toBe("cur_e2");
    });

    it("aborts in-flight pagination on source switch or full refresh so stale page-2 data never contaminates new state", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-01" })],
          total_count: 2,
          next_cursor: "cur_slow",
        }),
      };

      const slowPageDeferred = createDeferred<Response>();
      let pageSignal: AbortSignal | undefined;

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=cur_slow")) {
            pageSignal = init?.signal ?? undefined;
            return slowPageDeferred.promise;
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      let loadMorePromise: Promise<void> | undefined;
      act(() => {
        loadMorePromise = result.current.loadMoreRecords();
      });

      expect(result.current.isLoadingMoreRecords).toBe(true);
      expect(pageSignal?.aborted).toBe(false);

      // Switch source while page 2 is still in flight
      await act(async () => {
        result.current.selectSource("src_beta");
        await flushMicrotasks();
      });

      expect(pageSignal?.aborted).toBe(true);
      expect(result.current.isLoadingMoreRecords).toBe(false);
      expect(result.current.records.map((r) => r.record_key)).toEqual(["beta-01"]);

      // Late resolution of aborted alpha page 2 must NOT contaminate beta
      await act(async () => {
        slowPageDeferred.resolve(
          makeJsonResponse(
            makeRecordsResponse({
              source_id: "src_alpha",
              records: [makeRecord({ record_key: "stale-alpha-page2" })],
              total_count: 2,
              next_cursor: null,
            }),
          ),
        );
        await loadMorePromise;
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual(["beta-01"]);
    });

    it("preserves loaded records and cursor when loadMoreRecords fails so user can retry", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-01" })],
          total_count: 2,
          next_cursor: "cur_retry",
        }),
      };

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      let failOnce = true;
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=cur_retry") && failOnce) {
            failOnce = false;
            return makeJsonResponse({ detail: "Temporary timeout" }, 504);
          }
          if (url.includes("cursor=cur_retry")) {
            return makeJsonResponse(
              makeRecordsResponse({
                source_id: "src_alpha",
                records: [makeRecord({ record_key: "ann-02" })],
                total_count: 2,
                next_cursor: null,
              }),
            );
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(result.current.error).toBe("Temporary timeout");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["ann-01"]);
      expect(result.current.recordsNextCursor).toBe("cur_retry");
      expect(result.current.isLoadingMoreRecords).toBe(false);

      // Retry succeeds cleanly
      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(result.current.error).toBeNull();
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsNextCursor).toBeNull();
    });

    it("aborts in-flight loadMoreRecords and loadMoreEvents when a full refresh runs so late pages never append onto fresh head", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-01" })],
          total_count: 2,
          next_cursor: "cur_r_slow",
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "evt_01" })],
          total_count: 2,
          next_cursor: "cur_e_slow",
        }),
      };

      const slowRecordsPage = createDeferred<Response>();
      const slowEventsPage = createDeferred<Response>();
      let recordsPageSignal: AbortSignal | undefined;
      let eventsPageSignal: AbortSignal | undefined;

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=cur_r_slow")) {
            recordsPageSignal = init?.signal ?? undefined;
            return slowRecordsPage.promise;
          }
          if (url.includes("cursor=cur_e_slow")) {
            eventsPageSignal = init?.signal ?? undefined;
            return slowEventsPage.promise;
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      let moreRecordsPromise: Promise<void> | undefined;
      let moreEventsPromise: Promise<void> | undefined;
      act(() => {
        moreRecordsPromise = result.current.loadMoreRecords();
        moreEventsPromise = result.current.loadMoreEvents();
      });

      expect(result.current.isLoadingMoreRecords).toBe(true);
      expect(result.current.isLoadingMoreEvents).toBe(true);

      // Backend updates head and full refresh runs while pagination is still in flight
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "fresh-head-1" })],
          total_count: 1,
          next_cursor: null,
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "fresh-evt-1" })],
          total_count: 1,
          next_cursor: null,
        }),
      };

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(recordsPageSignal?.aborted).toBe(true);
      expect(eventsPageSignal?.aborted).toBe(true);
      expect(result.current.isLoadingMoreRecords).toBe(false);
      expect(result.current.isLoadingMoreEvents).toBe(false);

      // Late resolution of stale pagination must NOT append onto the fresh head
      await act(async () => {
        slowRecordsPage.resolve(
          makeJsonResponse(
            makeRecordsResponse({
              source_id: "src_alpha",
              records: [makeRecord({ record_key: "stale-page2-rec" })],
              total_count: 2,
              next_cursor: null,
            }),
          ),
        );
        slowEventsPage.resolve(
          makeJsonResponse(
            makeEventsResponse({
              source_id: "src_alpha",
              events: [makeChangeEvent({ event_id: "stale-page2-evt" })],
              total_count: 2,
              next_cursor: null,
            }),
          ),
        );
        await moreRecordsPromise;
        await moreEventsPromise;
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "fresh-head-1",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "fresh-evt-1",
      ]);
    });
  });

  describe("clean unmount and React StrictMode lifecycle", () => {
    it("aborts in-flight fetches, clears debounce timers, and closes SSE connection on unmount", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const observedSignals: AbortSignal[] = [];
      const pendingDetail = createDeferred<Response>();
      let detailCalls = 0;

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          if (init?.signal !== undefined && init.signal !== null) {
            observedSignals.push(init.signal);
          }
          const url = getRequestUrl(input);
          if (url === "/api/sources/src_alpha") {
            detailCalls += 1;
            if (detailCalls === 2) {
              return pendingDetail.promise;
            }
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result, unmount } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const es = sseSources[0];
      act(() => {
        es?.emitOpen();
      });

      // Queue a pending debounce timer AND start an in-flight refresh
      act(() => {
        es?.emitSSE(makeFetchCompletedEvent("src_alpha", "run_u1", "u1"));
        void result.current.refresh();
      });

      const fetchCountBeforeUnmount = fetchMock.mock.calls.length;
      const inFlightSignal = observedSignals[observedSignals.length - 1];
      expect(inFlightSignal?.aborted).toBe(false);

      // Unmount cleans up everything immediately
      unmount();

      expect(es?.closed).toBe(true);
      expect(es?.listenerCount()).toBe(0);
      expect(inFlightSignal?.aborted).toBe(true);

      // Advancing timers far past debounce & heartbeat timeout triggers ZERO fetches & ZERO new EventSources
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
        await flushMicrotasks();
      });

      expect(fetchMock.mock.calls.length).toBe(fetchCountBeforeUnmount);
      expect(sseSources).toHaveLength(1);
    });

    it("clears a standalone pending SSE debounce timer on unmount without firing any fetch", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { unmount } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Queue debounced invalidation and immediately unmount BEFORE 80ms elapses
      act(() => {
        sseSources[0]?.emitSSE(makeFetchCompletedEvent("src_alpha", "run_u2", "u2"));
      });
      unmount();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
        await flushMicrotasks();
      });

      expect(requests).toHaveLength(0);
      expect(sseSources[0]?.closed).toBe(true);
    });

    it("hydrates cleanly under React StrictMode double-mount with zero leaked SSE connections", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];

      const { result, unmount } = renderHook(
        () =>
          useSourceMonitor({
            eventSourceFactory: (url) => {
              const es = new MockEventSource(url);
              sseSources.push(es);
              return es;
            },
          }),
        { reactStrictMode: true },
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // StrictMode creates 2 EventSources; first must be closed, second active
      expect(sseSources).toHaveLength(2);
      expect(sseSources[0]?.closed).toBe(true);
      expect(sseSources[1]?.closed).toBe(false);

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);

      unmount();
      expect(sseSources[1]?.closed).toBe(true);
    });
  });
});
