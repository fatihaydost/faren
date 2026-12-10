import type { components } from "./generated";

export type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
export type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
export type RecordDTO = components["schemas"]["RecordDTO"];
export type RecordsListResponse = components["schemas"]["RecordsListResponse"];
export type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
export type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
export type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];
export type RecordSchema = components["schemas"]["RecordSchema"];
export type FieldDef = components["schemas"]["FieldDef"];

export type RecordStatusFilter = "active" | "gone" | "all";
export type GraduationState = SourceSummaryDTO["graduation_state"];
export type HealthState = SourceSummaryDTO["health_state"];
export type RunRowStatus = NonNullable<SourceSummaryDTO["last_run_status"]>;
export type RunStatus = RunTriggerResponse["status"];
export type RecordStatus = RecordDTO["status"];
export type ChangeKind = ChangeEventDTO["kind"];
export type FieldType = FieldDef["type"];

export interface FetchSourceRecordsOptions {
  status?: RecordStatusFilter;
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
}

export interface FetchSourceChangeEventsOptions {
  limit?: number;
  cursor?: string | null;
  signal?: AbortSignal;
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly isConflict: boolean;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.isConflict = status === 409;
  }
}

const GRADUATION_STATE_MAP: Record<GraduationState, true> = {
  exploring: true,
  probation: true,
  scripted: true,
};

const HEALTH_STATE_MAP: Record<HealthState, true> = {
  healthy: true,
  suspect: true,
  confirmed_drift: true,
  repairing: true,
  probation: true,
  needs_attention: true,
};

const RUN_ROW_STATUS_MAP: Record<RunRowStatus, true> = {
  running: true,
  ok: true,
  fetch_error: true,
  extract_error: true,
  quarantined: true,
  needs_attention: true,
  interrupted: true,
};

const RUN_STATUS_MAP: Record<RunStatus, true> = {
  ok: true,
  fetch_error: true,
  extract_error: true,
  quarantined: true,
  needs_attention: true,
  interrupted: true,
};

const RECORD_STATUS_MAP: Record<RecordStatus, true> = {
  active: true,
  gone: true,
};

const CHANGE_KIND_MAP: Record<ChangeKind, true> = {
  new: true,
  changed: true,
  gone: true,
  bulk_summary: true,
  incident: true,
};

const FIELD_TYPE_MAP: Record<FieldType, true> = {
  str: true,
  int: true,
  float: true,
  bool: true,
  date: true,
  url: true,
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonBlankString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isNullableNonBlankString(value: unknown): value is string | null {
  return value === null || isNonBlankString(value);
}

function isNonNegativeSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isPositiveSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

function isFiniteNonNegativeNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isGraduationState(value: unknown): value is GraduationState {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(GRADUATION_STATE_MAP, value)
  );
}

function isHealthState(value: unknown): value is HealthState {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(HEALTH_STATE_MAP, value)
  );
}

function isRunRowStatus(value: unknown): value is RunRowStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(RUN_ROW_STATUS_MAP, value)
  );
}

function isRunStatus(value: unknown): value is RunStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(RUN_STATUS_MAP, value)
  );
}

function isRecordStatus(value: unknown): value is RecordStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(RECORD_STATUS_MAP, value)
  );
}

function isChangeKind(value: unknown): value is ChangeKind {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(CHANGE_KIND_MAP, value)
  );
}

function isFieldType(value: unknown): value is FieldType {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(FIELD_TYPE_MAP, value)
  );
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

function parseFieldDef(raw: unknown): FieldDef | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const name = raw["name"];
  const type = raw["type"];
  const rawRequired = raw["required"];
  const rawTrackChanges = raw["track_changes"];

  const required = rawRequired === undefined ? true : rawRequired;
  const trackChanges = rawTrackChanges === undefined ? true : rawTrackChanges;

  if (
    !isNonBlankString(name) ||
    !isFieldType(type) ||
    typeof required !== "boolean" ||
    typeof trackChanges !== "boolean"
  ) {
    return null;
  }

  return {
    name,
    type,
    required,
    track_changes: trackChanges,
  };
}

function parseRecordSchema(raw: unknown): RecordSchema | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const rawFields = raw["fields"];
  if (!Array.isArray(rawFields) || rawFields.length === 0) {
    return null;
  }

  const fields: FieldDef[] = [];
  const seenNames = new Set<string>();
  for (const item of rawFields) {
    const parsed = parseFieldDef(item);
    if (parsed === null || seenNames.has(parsed.name)) {
      return null;
    }
    seenNames.add(parsed.name);
    fields.push(parsed);
  }

  return { fields };
}

export function parseSourceSummary(raw: unknown): SourceSummaryDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const name = raw["name"];
  const seedUrl = raw["seed_url"];
  const activeSpecVersion = raw["active_spec_version"];
  const graduationState = raw["graduation_state"];
  const healthState = raw["health_state"];
  const isStale = raw["is_stale"];
  const baselineEstablished = raw["baseline_established"];
  const consecutiveSuspectRuns = raw["consecutive_suspect_runs"];
  const activeRecordCount = raw["active_record_count"];
  const rawLastRunAt = raw["last_run_at"];
  const rawLastHealthyAt = raw["last_healthy_at"];
  const rawLastRunStatus = raw["last_run_status"];

  const lastRunAt = rawLastRunAt === undefined ? null : rawLastRunAt;
  const lastHealthyAt = rawLastHealthyAt === undefined ? null : rawLastHealthyAt;
  const lastRunStatus = rawLastRunStatus === undefined ? null : rawLastRunStatus;

  if (
    !isNonBlankString(sourceId) ||
    !isNonBlankString(name) ||
    !isNonBlankString(seedUrl) ||
    !isPositiveSafeInt(activeSpecVersion) ||
    !isGraduationState(graduationState) ||
    !isHealthState(healthState) ||
    typeof isStale !== "boolean" ||
    typeof baselineEstablished !== "boolean" ||
    !isNonNegativeSafeInt(consecutiveSuspectRuns) ||
    !isNonNegativeSafeInt(activeRecordCount) ||
    !isNullableNonBlankString(lastRunAt) ||
    !isNullableNonBlankString(lastHealthyAt)
  ) {
    return null;
  }

  if (lastRunStatus !== null && !isRunRowStatus(lastRunStatus)) {
    return null;
  }

  return {
    source_id: sourceId,
    name,
    seed_url: seedUrl,
    active_spec_version: activeSpecVersion,
    graduation_state: graduationState,
    health_state: healthState,
    is_stale: isStale,
    baseline_established: baselineEstablished,
    consecutive_suspect_runs: consecutiveSuspectRuns,
    active_record_count: activeRecordCount,
    last_run_at: lastRunAt,
    last_healthy_at: lastHealthyAt,
    last_run_status: lastRunStatus,
  };
}

function parseSourceSummaryList(raw: unknown): SourceSummaryDTO[] | null {
  if (!Array.isArray(raw)) {
    return null;
  }

  const summaries: SourceSummaryDTO[] = [];
  for (const item of raw) {
    const parsed = parseSourceSummary(item);
    if (parsed === null) {
      return null;
    }
    summaries.push(parsed);
  }
  return summaries;
}

export function parseSourceDetail(raw: unknown): SourceDetailDTO | null {
  const summary = parseSourceSummary(raw);
  if (summary === null || !isPlainObject(raw)) {
    return null;
  }

  const recordSchema = parseRecordSchema(raw["record_schema"]);
  const rawRecordKey = raw["record_key"];
  const rawLastErrorMessage = raw["last_error_message"];
  const lastErrorMessage =
    rawLastErrorMessage === undefined ? null : rawLastErrorMessage;

  if (
    recordSchema === null ||
    !Array.isArray(rawRecordKey) ||
    rawRecordKey.length === 0 ||
    !isNullableNonBlankString(lastErrorMessage)
  ) {
    return null;
  }

  const recordKey: string[] = [];
  const seenKeys = new Set<string>();
  for (const item of rawRecordKey) {
    if (!isNonBlankString(item) || seenKeys.has(item)) {
      return null;
    }
    seenKeys.add(item);
    recordKey.push(item);
  }

  return {
    ...summary,
    record_schema: recordSchema,
    record_key: recordKey,
    last_error_message: lastErrorMessage,
  };
}

export function parseRecord(raw: unknown): RecordDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const recordKey = raw["record_key"];
  const data = raw["data"];
  const status = raw["status"];
  const firstSeen = raw["first_seen"];
  const lastSeen = raw["last_seen"];

  if (
    !isNonBlankString(recordKey) ||
    !isPlainObject(data) ||
    !isRecordStatus(status) ||
    !isNonBlankString(firstSeen) ||
    !isNonBlankString(lastSeen)
  ) {
    return null;
  }

  return {
    record_key: recordKey,
    data: { ...data },
    status,
    first_seen: firstSeen,
    last_seen: lastSeen,
  };
}

export function parseRecordsListResponse(raw: unknown): RecordsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const isStale = raw["is_stale"];
  const rawRecords = raw["records"];
  const totalCount = raw["total_count"];
  const rawNextCursor = raw["next_cursor"];
  const nextCursor = rawNextCursor === undefined ? null : rawNextCursor;

  if (
    !isNonBlankString(sourceId) ||
    typeof isStale !== "boolean" ||
    !Array.isArray(rawRecords) ||
    !isNonNegativeSafeInt(totalCount) ||
    !isNullableNonBlankString(nextCursor)
  ) {
    return null;
  }

  const records: RecordDTO[] = [];
  for (const item of rawRecords) {
    const parsed = parseRecord(item);
    if (parsed === null) {
      return null;
    }
    records.push(parsed);
  }

  return {
    source_id: sourceId,
    is_stale: isStale,
    records,
    total_count: totalCount,
    next_cursor: nextCursor,
  };
}

export function parseChangeEvent(raw: unknown): ChangeEventDTO | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const eventId = raw["event_id"];
  const sourceId = raw["source_id"];
  const runId = raw["run_id"];
  const rawRecordKey = raw["record_key"];
  const kind = raw["kind"];
  const rawChangedFields = raw["changed_fields"];
  const rawBefore = raw["before"];
  const rawAfter = raw["after"];
  const rawQuarantined = raw["quarantined"];
  const createdAt = raw["created_at"];

  const recordKey = rawRecordKey === undefined ? null : rawRecordKey;
  const before = rawBefore === undefined ? null : rawBefore;
  const after = rawAfter === undefined ? null : rawAfter;
  const quarantined = rawQuarantined === undefined ? false : rawQuarantined;

  if (
    !isNonBlankString(eventId) ||
    !isNonBlankString(sourceId) ||
    !isNonBlankString(runId) ||
    !isNullableNonBlankString(recordKey) ||
    !isChangeKind(kind) ||
    !Array.isArray(rawChangedFields) ||
    typeof quarantined !== "boolean" ||
    !isNonBlankString(createdAt)
  ) {
    return null;
  }

  if (before !== null && !isPlainObject(before)) {
    return null;
  }
  if (after !== null && !isPlainObject(after)) {
    return null;
  }

  const changedFields: string[] = [];
  const seenFields = new Set<string>();
  for (const field of rawChangedFields) {
    if (!isNonBlankString(field) || seenFields.has(field)) {
      return null;
    }
    seenFields.add(field);
    changedFields.push(field);
  }

  return {
    event_id: eventId,
    source_id: sourceId,
    run_id: runId,
    record_key: recordKey,
    kind,
    changed_fields: changedFields,
    before: before === null ? null : { ...before },
    after: after === null ? null : { ...after },
    quarantined,
    created_at: createdAt,
  };
}

export function parseChangeEventsListResponse(
  raw: unknown,
): ChangeEventsListResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const sourceId = raw["source_id"];
  const rawEvents = raw["events"];
  const totalCount = raw["total_count"];
  const rawNextCursor = raw["next_cursor"];
  const nextCursor = rawNextCursor === undefined ? null : rawNextCursor;

  if (
    !isNonBlankString(sourceId) ||
    !Array.isArray(rawEvents) ||
    !isNonNegativeSafeInt(totalCount) ||
    !isNullableNonBlankString(nextCursor)
  ) {
    return null;
  }

  const events: ChangeEventDTO[] = [];
  for (const item of rawEvents) {
    const parsed = parseChangeEvent(item);
    if (parsed === null) {
      return null;
    }
    events.push(parsed);
  }

  return {
    source_id: sourceId,
    events,
    total_count: totalCount,
    next_cursor: nextCursor,
  };
}

export function parseRunTriggerResponse(raw: unknown): RunTriggerResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const runId = raw["run_id"];
  const sourceId = raw["source_id"];
  const status = raw["status"];
  const recordsExtracted = raw["records_extracted"];
  const changesDetected = raw["changes_detected"];
  const healthState = raw["health_state"];
  const isStale = raw["is_stale"];
  const durationMs = raw["duration_ms"];

  if (
    !isNonBlankString(runId) ||
    !isNonBlankString(sourceId) ||
    !isRunStatus(status) ||
    !isNonNegativeSafeInt(recordsExtracted) ||
    !isNonNegativeSafeInt(changesDetected) ||
    !isHealthState(healthState) ||
    typeof isStale !== "boolean" ||
    !isFiniteNonNegativeNumber(durationMs)
  ) {
    return null;
  }

  return {
    run_id: runId,
    source_id: sourceId,
    status,
    records_extracted: recordsExtracted,
    changes_detected: changesDetected,
    health_state: healthState,
    is_stale: isStale,
    duration_ms: durationMs,
  };
}

function encodeSourceId(sourceId: string): string {
  if (!isNonBlankString(sourceId)) {
    throw new Error("sourceId must be a non-empty string");
  }
  return encodeURIComponent(sourceId);
}

function formatPositiveLimit(limit: number): string {
  if (!isPositiveSafeInt(limit)) {
    throw new RangeError("limit must be a positive safe integer");
  }
  return String(limit);
}

async function extractErrorDetail(response: Response): Promise<string> {
  const fallback =
    response.statusText.trim().length > 0
      ? response.statusText.trim()
      : `HTTP ${response.status}`;

  let text: string;
  try {
    text = await response.text();
  } catch (error: unknown) {
    if (isAbortError(error)) {
      throw error;
    }
    return fallback;
  }

  if (text.trim().length === 0) {
    return fallback;
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(text) as unknown;
  } catch {
    return fallback;
  }

  if (!isPlainObject(parsed)) {
    return fallback;
  }

  const detail = parsed["detail"];
  if (typeof detail === "string" && detail.trim().length > 0) {
    return detail.trim();
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .filter(isPlainObject)
      .map((entry) => entry["msg"])
      .filter((msg): msg is string => typeof msg === "string" && msg.trim().length > 0)
      .map((msg) => msg.trim());
    if (messages.length > 0) {
      return messages.join("; ");
    }
  }

  return fallback;
}

async function readJsonPayload(
  response: Response,
  endpointLabel: string,
): Promise<unknown> {
  const text = await response.text();
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new ApiError(
      response.status,
      `Malformed JSON response from ${endpointLabel}`,
    );
  }
}

async function requestJson<T>(
  url: string,
  init: RequestInit,
  parse: (raw: unknown) => T | null,
  endpointLabel: string,
): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const detail = await extractErrorDetail(response);
    throw new ApiError(response.status, detail);
  }

  const rawPayload = await readJsonPayload(response, endpointLabel);
  const parsed = parse(rawPayload);
  if (parsed === null) {
    throw new ApiError(response.status, `Invalid ${endpointLabel} response payload`);
  }
  return parsed;
}

function buildGetInit(signal?: AbortSignal): RequestInit {
  return signal === undefined
    ? {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
      }
    : {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal,
      };
}

export async function fetchSources(signal?: AbortSignal): Promise<SourceSummaryDTO[]> {
  return requestJson(
    "/api/sources",
    buildGetInit(signal),
    parseSourceSummaryList,
    "GET /api/sources",
  );
}

export async function fetchSourceDetail(
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourceDetailDTO> {
  const encodedId = encodeSourceId(sourceId);
  return requestJson(
    `/api/sources/${encodedId}`,
    buildGetInit(signal),
    parseSourceDetail,
    "GET /api/sources/{source_id}",
  );
}

export async function fetchSourceRecords(
  sourceId: string,
  options?: FetchSourceRecordsOptions,
): Promise<RecordsListResponse> {
  const encodedId = encodeSourceId(sourceId);
  const params = new URLSearchParams();
  if (options?.status !== undefined) {
    params.set("status", options.status);
  }
  if (options?.limit !== undefined) {
    params.set("limit", formatPositiveLimit(options.limit));
  }
  if (
    options?.cursor !== undefined &&
    options.cursor !== null &&
    options.cursor.length > 0
  ) {
    params.set("cursor", options.cursor);
  }

  const query = params.toString();
  const url =
    query.length > 0
      ? `/api/sources/${encodedId}/records?${query}`
      : `/api/sources/${encodedId}/records`;

  return requestJson(
    url,
    buildGetInit(options?.signal),
    parseRecordsListResponse,
    "GET /api/sources/{source_id}/records",
  );
}

export async function fetchSourceChangeEvents(
  sourceId: string,
  options?: FetchSourceChangeEventsOptions,
): Promise<ChangeEventsListResponse> {
  const encodedId = encodeSourceId(sourceId);
  const params = new URLSearchParams();
  if (options?.limit !== undefined) {
    params.set("limit", formatPositiveLimit(options.limit));
  }
  if (
    options?.cursor !== undefined &&
    options.cursor !== null &&
    options.cursor.length > 0
  ) {
    params.set("cursor", options.cursor);
  }

  const query = params.toString();
  const url =
    query.length > 0
      ? `/api/sources/${encodedId}/change-events?${query}`
      : `/api/sources/${encodedId}/change-events`;

  return requestJson(
    url,
    buildGetInit(options?.signal),
    parseChangeEventsListResponse,
    "GET /api/sources/{source_id}/change-events",
  );
}

export async function triggerSourceRun(
  sourceId: string,
  signal?: AbortSignal,
): Promise<RunTriggerResponse> {
  const encodedId = encodeSourceId(sourceId);
  const init: RequestInit =
    signal === undefined
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
          },
          body: "{}",
          cache: "no-store",
        }
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/json",
          },
          body: "{}",
          cache: "no-store",
          signal,
        };

  return requestJson(
    `/api/sources/${encodedId}/run`,
    init,
    parseRunTriggerResponse,
    "POST /api/sources/{source_id}/run",
  );
}
