import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "./generated";
import * as sourcesClientModule from "./sourcesClient";
import {
  ApiError,
  approveExploreSession,
  deleteUnapprovedSource,
  fetchSourceChangeEvents,
  fetchSourceDetail,
  fetchSourceExploreSession,
  fetchSourceProbation,
  fetchSourceRecords,
  fetchSources,
  reExploreSource,
  rejectExploreSession,
  startSourceExplore,
  triggerSourceRun,
  type CanaryDiffRowDTO,
  type CanaryDiffStatus,
  type Expectations,
  type ExploreApproveResponse,
  type ExploreCandidateSpecSummaryDTO,
  type ExploreRejectRequest,
  type ExploreRejectResponse,
  type ExploreSessionDTO,
  type ExploreSessionState,
  type ExploreStartRequest,
  type ExploreStartResponse,
  type ExtractorKind,
  type LatestRunSummaryDTO,
  type ProbationOutcome,
  type ProbationStatusResponse,
  type ProbationVerificationDTO,
  type ReExploreRequest,
} from "./sourcesClient";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
type RecordDTO = components["schemas"]["RecordDTO"];
type RecordsListResponse = components["schemas"]["RecordsListResponse"];
type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];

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
    extractor_kind: "builtin",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 6,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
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
    schema_locked: true,
    last_error_message: null,
    latest_run_summary: null,
    latest_probation_failure: null,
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

function makeRecordsListResponse(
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

function makeChangeEventsListResponse(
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
    records_extracted: 6,
    changes_detected: 2,
    health_state: "healthy",
    is_stale: false,
    duration_ms: 142.5,
    ...overrides,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ApiError", () => {
  it("sets status, detail, message, and isConflict accurately for 409 vs non-409 statuses", () => {
    const conflict = new ApiError(409, "Run already in progress");
    expect(conflict).toBeInstanceOf(Error);
    expect(conflict).toBeInstanceOf(ApiError);
    expect(conflict.name).toBe("ApiError");
    expect(conflict.status).toBe(409);
    expect(conflict.detail).toBe("Run already in progress");
    expect(conflict.message).toBe("Run already in progress");
    expect(conflict.isConflict).toBe(true);

    const notFound = new ApiError(404, "Source not found");
    expect(notFound.status).toBe(404);
    expect(notFound.isConflict).toBe(false);
  });
});

describe("fetchSources", () => {
  it("fetches and parses GET /api/sources with Accept header, no-store cache, and AbortSignal", async () => {
    const controller = new AbortController();
    const expected: SourceSummaryDTO[] = [
      makeSourceSummary(),
      makeSourceSummary({
        source_id: "src_beta",
        name: "Beta Grants",
        graduation_state: "exploring",
        health_state: "suspect",
        is_stale: true,
        baseline_established: false,
        consecutive_suspect_runs: 1,
        active_record_count: 0,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSources(controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("supports an empty sources array", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual([]);
  });

  it("normalizes omitted optional nullable fields on SourceSummaryDTO to null", async () => {
    const minimalItem = {
      source_id: "src_minimal",
      name: "Minimal Source",
      seed_url: "http://127.0.0.1:8765/minimal",
      active_spec_version: 1,
      graduation_state: "exploring",
      health_state: "healthy",
      is_stale: false,
      baseline_established: false,
      consecutive_suspect_runs: 0,
      active_record_count: 0,
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse([minimalItem]));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSources();
    expect(result).toEqual([
      {
        ...minimalItem,
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: null,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      },
    ]);
  });

  it("accepts all M1 last_run_status values including 'running' and 'interrupted'", async () => {
    const expected: SourceSummaryDTO[] = [
      makeSourceSummary({ source_id: "src_running", last_run_status: "running" }),
      makeSourceSummary({ source_id: "src_interrupted", last_run_status: "interrupted" }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual(expected);
  });

  it("rejects malformed JSON and unexpected payload shapes", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("{not-json", { status: 200 }))
      .mockResolvedValueOnce(makeJsonResponse({ sources: [] }))
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), health_state: "broken" }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), active_spec_version: 0 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), active_record_count: -1 }]),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
  });
});

describe("fetchSourceDetail", () => {
  it("fetches GET /api/sources/{source_id} with encodeURIComponent and AbortSignal passthrough", async () => {
    const controller = new AbortController();
    const rawId = "src/alpha beta?x=1#top";
    const expected = makeSourceDetail({
      source_id: rawId,
      last_run_status: "fetch_error",
      last_error_message: "HTTP 403 Forbidden",
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSourceDetail(rawId, controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/sources/${encodeURIComponent(rawId)}`,
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("extracts JSON detail string on 404 Not Found with isConflict === false", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source not found: 'src_missing'" }, 404, "Not Found"),
      );
    vi.stubGlobal("fetch", fetchMock);

    let caught: unknown;
    try {
      await fetchSourceDetail("src_missing");
    } catch (error: unknown) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(ApiError);
    const apiErr = caught as ApiError;
    expect(apiErr.status).toBe(404);
    expect(apiErr.detail).toBe("Source not found: 'src_missing'");
    expect(apiErr.isConflict).toBe(false);
  });

  it("falls back to HTTP status text (or HTTP <status>) on non-JSON 500 error responses", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response("<html>500 Error</html>", {
          status: 500,
          statusText: "Internal Server Error",
          headers: { "Content-Type": "text/html" },
        }),
      )
      .mockResolvedValueOnce(new Response("", { status: 503 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 500,
      detail: "Internal Server Error",
      isConflict: false,
    });

    await expect(fetchSourceDetail("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
      detail: "HTTP 503",
      isConflict: false,
    });
  });

  it("rejects blank sourceId and invalid SourceDetailDTO shapes", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeSourceDetail(), record_schema: { fields: [] } }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeSourceDetail(), record_key: [] }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          record_schema: {
            fields: [{ name: "x", type: "blob", required: true, track_changes: true }],
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeSourceDetail(), last_error_message: "   " }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("   ")).rejects.toThrow(/sourceId/i);
    expect(fetchMock).not.toHaveBeenCalled();

    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
  });
});

describe("fetchSourceRecords", () => {
  it("forwards status, limit, cursor query params and AbortSignal with URL-encoded sourceId", async () => {
    const controller = new AbortController();
    const expected = makeRecordsListResponse({
      source_id: "src/with space",
      total_count: 12,
      next_cursor: "eyJrIjoiYW5uLTA1In0=",
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSourceRecords("src/with space", {
      status: "active",
      limit: 25,
      cursor: "cur+1/2==",
      signal: controller.signal,
    });

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sources/src%2Fwith%20space/records?status=active&limit=25&cursor=cur%2B1%2F2%3D%3D",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("omits query string when no options or null cursor are provided", async () => {
    const expected = makeRecordsListResponse();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected))
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await fetchSourceRecords("src_alpha");
    await fetchSourceRecords("src_alpha", { cursor: null });

    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src_alpha/records", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/sources/src_alpha/records", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
  });

  it("extracts FastAPI 422 validation error detail array cleanly", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      makeJsonResponse(
        {
          detail: [
            {
              loc: ["query", "cursor"],
              msg: "Invalid pagination cursor",
              type: "value_error",
            },
          ],
        },
        422,
        "Unprocessable Entity",
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchSourceRecords("src_alpha", { cursor: "bad" }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 422,
      detail: "Invalid pagination cursor",
      isConflict: false,
    });
  });

  it("rejects blank sourceId and invalid non-positive or non-integer limit before calling fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceRecords("")).rejects.toThrow(/sourceId/i);
    await expect(fetchSourceRecords("src_alpha", { limit: 0 })).rejects.toThrow(RangeError);
    await expect(fetchSourceRecords("src_alpha", { limit: -5 })).rejects.toThrow(RangeError);
    await expect(fetchSourceRecords("src_alpha", { limit: Number.NaN })).rejects.toThrow(
      RangeError,
    );
    await expect(fetchSourceRecords("src_alpha", { limit: 1.5 })).rejects.toThrow(RangeError);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects malformed RecordsListResponse payloads", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          records: [{ ...makeRecord(), status: "deleted" }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          records: [{ ...makeRecord(), data: ["not-a-plain-object"] }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          is_stale: "false",
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          next_cursor: "   ",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
  });
});

describe("fetchSourceChangeEvents", () => {
  it("fetches GET /api/sources/{source_id}/change-events with limit, cursor, and AbortSignal", async () => {
    const controller = new AbortController();
    const expected = makeChangeEventsListResponse({
      events: [
        makeChangeEvent(),
        makeChangeEvent({
          event_id: "evt_02",
          record_key: null,
          kind: "bulk_summary",
          changed_fields: [],
          before: null,
          after: { gone_count: 5, new_count: 6 },
          quarantined: false,
        }),
        makeChangeEvent({
          event_id: "evt_03",
          record_key: null,
          kind: "incident",
          changed_fields: [],
          before: null,
          after: { reason: "key_drift" },
          quarantined: true,
        }),
      ],
      total_count: 10,
      next_cursor: "evt-cursor-2",
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSourceChangeEvents("src/alpha&1", {
      limit: 50,
      cursor: "evt-cursor-1",
      signal: controller.signal,
    });

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sources/src%2Falpha%261/change-events?limit=50&cursor=evt-cursor-1",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("omits query params when options are absent or cursor is null", async () => {
    const expected = makeChangeEventsListResponse({ events: [], total_count: 0 });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected))
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await fetchSourceChangeEvents("src_alpha");
    await fetchSourceChangeEvents("src_alpha", { cursor: null });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/sources/src_alpha/change-events",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
      },
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/sources/src_alpha/change-events",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
      },
    );
  });

  it("rejects blank sourceId and invalid limit before calling fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceChangeEvents("  ")).rejects.toThrow(/sourceId/i);
    await expect(fetchSourceChangeEvents("src_alpha", { limit: 0 })).rejects.toThrow(
      RangeError,
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects malformed ChangeEventsListResponse payloads", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          events: [{ ...makeChangeEvent(), kind: "unknown_kind" }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          events: [{ ...makeChangeEvent(), changed_fields: ["title", "  "] }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          events: [{ ...makeChangeEvent(), before: ["not-an-object"] }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          total_count: 1.5,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
  });
});

describe("triggerSourceRun", () => {
  it("sends POST /api/sources/{source_id}/run with exact JSON write headers, '{}' body, no-store cache, and AbortSignal", async () => {
    const controller = new AbortController();
    const expected = makeRunTriggerResponse();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await triggerSourceRun("src/alpha#1", controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources/src%2Falpha%231/run", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("throws ApiError with isConflict === true on 409 Conflict", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      makeJsonResponse(
        { detail: "A run is already in progress for source 'src_alpha'" },
        409,
        "Conflict",
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    let caught: unknown;
    try {
      await triggerSourceRun("src_alpha");
    } catch (error: unknown) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(ApiError);
    const apiErr = caught as ApiError;
    expect(apiErr.status).toBe(409);
    expect(apiErr.isConflict).toBe(true);
    expect(apiErr.detail).toBe("A run is already in progress for source 'src_alpha'");
  });

  it("throws ApiError with isConflict === true on 409 Conflict even without JSON detail and sets isConflict === false on 404", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("", { status: 409, statusText: "Conflict" }))
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source not found: 'src_unknown'" }, 404, "Not Found"),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      detail: "Conflict",
      isConflict: true,
    });

    await expect(triggerSourceRun("src_unknown")).rejects.toMatchObject({
      name: "ApiError",
      status: 404,
      detail: "Source not found: 'src_unknown'",
      isConflict: false,
    });
  });

  it("rejects blank sourceId before calling fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("")).rejects.toThrow(/sourceId/i);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("propagates native AbortError untouched without wrapping in ApiError", async () => {
    const controller = new AbortController();
    const abortErr = new DOMException("The operation was aborted.", "AbortError");
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValueOnce(abortErr);
    vi.stubGlobal("fetch", fetchMock);

    let caught: unknown;
    try {
      await triggerSourceRun("src_alpha", controller.signal);
    } catch (error: unknown) {
      caught = error;
    }

    expect(caught).toBe(abortErr);
    expect(caught).not.toBeInstanceOf(ApiError);
  });

  it("rejects malformed RunTriggerResponse payloads (e.g., invalid status 'running' or negative duration)", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("not-json", { status: 200 }))
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeRunTriggerResponse(), status: "running" }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeRunTriggerResponse(), duration_ms: -5 }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeRunTriggerResponse(), records_extracted: 1.2 }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
  });

  it("accepts 'sandbox_unavailable' status on RunTriggerResponse (m12)", async () => {
    const expected = makeRunTriggerResponse({
      status: "sandbox_unavailable",
      records_extracted: 0,
      changes_detected: 0,
      health_state: "healthy",
      is_stale: false,
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("src_alpha")).resolves.toEqual(expected);
  });
});

function makeExpectations(overrides: Partial<Expectations> = {}): Expectations {
  return {
    min_records: 3,
    can_be_empty: false,
    max_drop_ratio: 0.7,
    max_churn_ratio: 0.7,
    min_key_overlap: 0.6,
    min_fill_rate: 0.8,
    sample_records: [{ id: "SCH-1", title: "Robotik Bursu" }],
    ...overrides,
  };
}

function makeCandidateSpec(
  overrides: Partial<ExploreCandidateSpecSummaryDTO> = {},
): ExploreCandidateSpecSummaryDTO {
  return {
    version: 1,
    extractor_kind: "code",
    record_key: ["id"],
    record_schema: {
      fields: [
        { name: "id", type: "str", required: true, track_changes: false, label: "Kimlik" },
        { name: "title", type: "str", required: true, track_changes: true, label: "Burs Adı" },
      ],
    },
    expectations: makeExpectations(),
    summary: "Burs tablosundaki başlık ve kimlik alanlarını okur.",
    ...overrides,
  };
}

function makeExploreSession(
  overrides: Partial<ExploreSessionDTO> = {},
): ExploreSessionDTO {
  return {
    session_id: "exp_01",
    source_id: "src_new",
    state: "awaiting_approval",
    goal: "Bursları takip et",
    feedback_note: null,
    confirm_schema_reset: false,
    snapshot_bundle_id: "bnd_01",
    candidate_spec: makeCandidateSpec(),
    preview_records: [{ id: "SCH-1", title: "Robotik Bursu" }],
    preview_record_count: 1,
    explorer_model: "openrouter/free-model",
    turns_used: 3,
    total_tokens: 4200,
    failure_reason: null,
    started_at: "2026-12-10T09:00:00Z",
    finished_at: "2026-12-10T09:00:12Z",
    updated_at: "2026-12-10T09:00:12Z",
    ...overrides,
  };
}

function makeCanaryDiffRow(
  overrides: Partial<CanaryDiffRowDTO> = {},
): CanaryDiffRowDTO {
  return {
    key: "SCH-1",
    field: "stipend",
    canary_value: 2500,
    extractor_value: 1500,
    status: "mismatch",
    ...overrides,
  };
}

function makeProbationVerification(
  overrides: Partial<ProbationVerificationDTO> = {},
): ProbationVerificationDTO {
  return {
    verification_id: "pv_01",
    source_id: "src_new",
    spec_version: 1,
    run_id: "run_01",
    bundle_id: "bnd_01",
    record_set_fingerprint: "fp_abc123",
    outcome: "verified",
    overlap_score: 1.0,
    grounded_canary_count: 5,
    canary_model: "openrouter/canary-model",
    used_distinct_model: true,
    llm_calls: 1,
    total_tokens: 950,
    diff_table: [],
    detail: "",
    created_at: "2026-12-10T09:10:00Z",
    ...overrides,
  };
}

describe("M2c sourcesClient extensions (D5, m3, m12)", () => {
  it("does NOT expose any replay UI client function (D5) and re-exports M2c types", () => {
    const replayExports = Object.keys(sourcesClientModule).filter((key) =>
      /replay/i.test(key),
    );
    expect(replayExports).toEqual([]);

    // Compile-time type checks on re-exported M2c types
    const kind: ExtractorKind = "code";
    const sessionState: ExploreSessionState = "awaiting_approval";
    const outcome: ProbationOutcome = "unchanged_skipped";
    const diffStatus: CanaryDiffStatus = "missing";
    const summary: LatestRunSummaryDTO = {
      new_count: 1,
      changed_count: 2,
      gone_count: 0,
      total_events: 3,
    };
    expect([kind, sessionState, outcome, diffStatus, summary.total_events]).toEqual([
      "code",
      "awaiting_approval",
      "unchanged_skipped",
      "missing",
      3,
    ]);
  });

  it("parses M2c SourceSummaryDTO fields including null active_spec_version, extractor_kind, probation counts, latest_explore_state, and sandbox_unavailable", async () => {
    const expected: SourceSummaryDTO[] = [
      makeSourceSummary({
        source_id: "src_exploring",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "running",
        last_run_status: null,
      }),
      makeSourceSummary({
        source_id: "src_code_probation",
        active_spec_version: 2,
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        latest_explore_state: "approved",
        last_run_status: "sandbox_unavailable",
      }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual(expected);
  });

  it("rejects invalid M2c SourceSummaryDTO fields", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), extractor_kind: "llm" }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), latest_explore_state: "paused" }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), probation_verified_runs: -1 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), probation_required_runs: 0 }]),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
  });

  it("parses FieldDef.label (m3), nullable record_schema/empty record_key, schema_locked, latest_run_summary, and latest_probation_failure on SourceDetailDTO", async () => {
    const unapprovedDetail = makeSourceDetail({
      source_id: "src_unapproved",
      active_spec_version: null,
      extractor_kind: null,
      graduation_state: "exploring",
      latest_explore_state: "running",
      record_schema: null,
      record_key: [],
      schema_locked: false,
      latest_run_summary: null,
      latest_probation_failure: null,
    });

    const richDetail = makeSourceDetail({
      source_id: "src_rich",
      extractor_kind: "code",
      graduation_state: "exploring",
      schema_locked: true,
      record_schema: {
        fields: [
          { name: "id", type: "str", required: true, track_changes: false, label: null },
          {
            name: "title",
            type: "str",
            required: true,
            track_changes: true,
            label: "Burs Adı",
          },
          { name: "stipend", type: "int", required: false, track_changes: true },
        ],
      },
      latest_run_summary: {
        new_count: 10,
        changed_count: 45,
        gone_count: 5,
        total_events: 60,
      },
      latest_probation_failure: makeProbationVerification({
        source_id: "src_rich",
        outcome: "failed",
        overlap_score: 0.25,
        diff_table: [makeCanaryDiffRow()],
        detail: "Canary mismatch on stipend",
      }),
    });

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(unapprovedDetail))
      .mockResolvedValueOnce(makeJsonResponse(richDetail));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("src_unapproved")).resolves.toEqual(unapprovedDetail);
    await expect(fetchSourceDetail("src_rich")).resolves.toEqual(richDetail);
  });

  it("rejects blank or non-string FieldDef.label and inconsistent latest_run_summary on SourceDetailDTO", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          record_schema: {
            fields: [
              { name: "id", type: "str", required: true, track_changes: true, label: "   " },
            ],
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          record_schema: {
            fields: [
              { name: "id", type: "str", required: true, track_changes: true, label: 42 },
            ],
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          latest_run_summary: {
            new_count: 1,
            changed_count: 2,
            gone_count: 0,
            total_events: 99,
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          schema_locked: "yes",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
  });

  it("startSourceExplore sends POST /api/sources/explore with JSON headers/body and parses 202 response", async () => {
    const controller = new AbortController();
    const payload: ExploreStartRequest = {
      name: "Yeni Burslar",
      seed_url: "https://example.edu.tr/burslar",
      goal: "Burs adları ve son tarihler",
    };
    const expected: ExploreStartResponse = {
      source: makeSourceSummary({
        source_id: "src_new",
        name: "Yeni Burslar",
        seed_url: "https://example.edu.tr/burslar",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "running",
      }),
      session: makeExploreSession({
        state: "running",
        candidate_spec: null,
        preview_records: [],
        preview_record_count: 0,
        finished_at: null,
      }),
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 202));
    vi.stubGlobal("fetch", fetchMock);

    const result = await startSourceExplore(payload, controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources/explore", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("fetchSourceExploreSession returns null on 404, parses 200 session, and throws ApiError on 500", async () => {
    const controller = new AbortController();
    const expected = makeExploreSession();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse({ detail: "Not found" }, 404))
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(makeJsonResponse({ detail: "DB error" }, 500));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchSourceExploreSession("src/new", controller.signal),
    ).resolves.toBeNull();
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/sources/src%2Fnew/explore-session",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );

    await expect(fetchSourceExploreSession("src_new")).resolves.toEqual(expected);
    await expect(fetchSourceExploreSession("src_new")).rejects.toMatchObject({
      name: "ApiError",
      status: 500,
      detail: "DB error",
    });
    await expect(fetchSourceExploreSession("  ")).rejects.toThrow(/sourceId/i);
  });

  it("approveExploreSession sends POST /api/explore-sessions/{id}/approve with '{}' body and parses response", async () => {
    const controller = new AbortController();
    const expected: ExploreApproveResponse = {
      source: makeSourceDetail({
        source_id: "src_new",
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "approved",
        schema_locked: true,
      }),
      session: makeExploreSession({ state: "approved" }),
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200));
    vi.stubGlobal("fetch", fetchMock);

    const result = await approveExploreSession("exp/01", controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith("/api/explore-sessions/exp%2F01/approve", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });
    await expect(approveExploreSession("  ")).rejects.toThrow(/sessionId/i);
  });

  it("rejectExploreSession sends POST /api/explore-sessions/{id}/reject with JSON payload and parses nullable next_session", async () => {
    const controller = new AbortController();
    const payload: ExploreRejectRequest = {
      retry: true,
      feedback_note: "Başlık alanını düzelt",
    };
    const expected: ExploreRejectResponse = {
      rejected_session: makeExploreSession({
        session_id: "exp_01",
        state: "rejected",
        feedback_note: "Başlık alanını düzelt",
      }),
      next_session: makeExploreSession({
        session_id: "exp_02",
        state: "running",
        candidate_spec: null,
        preview_records: [],
        preview_record_count: 0,
        finished_at: null,
      }),
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({ rejected_session: expected.rejected_session, next_session: null }, 200),
      );
    vi.stubGlobal("fetch", fetchMock);

    const retryResult = await rejectExploreSession("exp_01", payload, controller.signal);
    expect(retryResult).toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/explore-sessions/exp_01/reject", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: controller.signal,
    });

    const cancelResult = await rejectExploreSession("exp_01", { retry: false });
    expect(cancelResult.next_session).toBeNull();
  });

  it("reExploreSource sends POST /api/sources/{id}/re-explore with JSON payload and parses 202 ExploreSessionDTO", async () => {
    const controller = new AbortController();
    const payload: ReExploreRequest = {
      confirm_schema_reset: false,
      feedback_note: "Yeni tablo yapısını kullan",
    };
    const expected = makeExploreSession({
      session_id: "exp_03",
      state: "running",
      confirm_schema_reset: false,
      candidate_spec: null,
      preview_records: [],
      preview_record_count: 0,
      finished_at: null,
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 202));
    vi.stubGlobal("fetch", fetchMock);

    const result = await reExploreSource("src/new", payload, controller.signal);
    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources/src%2Fnew/re-explore", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("fetchSourceProbation fetches GET /api/sources/{id}/probation and validates verification rows", async () => {
    const controller = new AbortController();
    const failure = makeProbationVerification({
      verification_id: "pv_fail",
      outcome: "failed",
      overlap_score: 0.4,
      diff_table: [makeCanaryDiffRow()],
      detail: "Mismatch detected",
    });
    const expected: ProbationStatusResponse = {
      source_id: "src_new",
      active_spec_version: 1,
      graduation_state: "probation",
      probation_verified_runs: 1,
      probation_required_runs: 2,
      verifications: [makeProbationVerification(), failure],
      latest_failure: failure,
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...expected,
          verifications: [{ ...makeProbationVerification(), overlap_score: 1.5 }],
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchSourceProbation("src/new", controller.signal),
    ).resolves.toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src%2Fnew/probation", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });
    await expect(fetchSourceProbation("src_new")).rejects.toThrow(ApiError);
  });

  it("deleteUnapprovedSource sends DELETE with JSON '{}' body for LocalhostGuardMiddleware and resolves void on 204", async () => {
    const controller = new AbortController();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source is already approved" }, 409, "Conflict"),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      deleteUnapprovedSource("src/unapproved", controller.signal),
    ).resolves.toBeUndefined();
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src%2Funapproved", {
      method: "DELETE",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(deleteUnapprovedSource("src_approved")).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      isConflict: true,
      detail: "Source is already approved",
    });
    await expect(deleteUnapprovedSource("   ")).rejects.toThrow(/sourceId/i);
  });
});
