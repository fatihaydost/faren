import type { components } from "./generated";

export type SSEEvent = components["schemas"]["SSEEvent"];
export type FarenSSEEvent = SSEEvent;
export type SSEEventType = SSEEvent["type"];
export type HeartbeatPayload = components["schemas"]["HeartbeatPayload"];
export type RunStartedPayload = components["schemas"]["RunStartedPayload"];
export type RunTriggerKind = RunStartedPayload["trigger"];
export type FetchCompletedPayload = components["schemas"]["FetchCompletedPayload"];
export type ExtractCompletedPayload = components["schemas"]["ExtractCompletedPayload"];
export type DiffComputedPayload = components["schemas"]["DiffComputedPayload"];
export type HealthChangedPayload = components["schemas"]["HealthChangedPayload"];
export type ExploreUpdatedPayload = components["schemas"]["ExploreUpdatedPayload"];
export type GraduationChangedPayload =
  components["schemas"]["GraduationChangedPayload"];
export type RepairStartedPayload =
  components["schemas"]["RepairStartedPayload"];
export type RepairTriggerEventReason = RepairStartedPayload["trigger_reason"];
export type RepairCompletedPayload =
  components["schemas"]["RepairCompletedPayload"];
export type RepairCompletedStatus = RepairCompletedPayload["status"];
export type AnalystCompletedPayload =
  components["schemas"]["AnalystCompletedPayload"];
export type AnalystCompletedStatus = AnalystCompletedPayload["status"];
export type SpecUpdatedPayload = components["schemas"]["SpecUpdatedPayload"];
export type SpecAuthor = SpecUpdatedPayload["author"];
export type ActionPendingPayload =
  components["schemas"]["ActionPendingPayload"];
export type RunFinishedPayload = components["schemas"]["RunFinishedPayload"];
export type HealthResponse = components["schemas"]["HealthResponse"];

type HealthState = HealthChangedPayload["new_state"];
type RunStatus = RunFinishedPayload["status"];
type FetchEventStatus = FetchCompletedPayload["status"];
type ExtractEventStatus = ExtractCompletedPayload["status"];
type ExploreSessionState = ExploreUpdatedPayload["state"];
type GraduationState = GraduationChangedPayload["new_state"];
type SandboxImagePinSource = HealthResponse["sandbox_image_pin_source"];
export type BrowserSandboxMode = HealthResponse["browser_sandbox_mode"];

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
  radarId?: string | null;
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
  "explore.updated": true,
  "graduation.changed": true,
  "repair.started": true,
  "repair.completed": true,
  "analyst.completed": true,
  "spec.updated": true,
  "action.pending": true,
  "run.finished": true,
};

const SPEC_AUTHOR_MAP: Record<SpecAuthor, true> = {
  explore: true,
  repair: true,
  manual: true,
  rollback: true,
};

const REPAIR_TRIGGER_REASON_MAP: Record<RepairTriggerEventReason, true> = {
  extract_error: true,
  empty_drift: true,
  key_drift: true,
  manual: true,
};

const REPAIR_COMPLETED_STATUS_MAP: Record<RepairCompletedStatus, true> = {
  succeeded: true,
  failed: true,
  rejected_shadow: true,
  exhausted: true,
};

const RUN_TRIGGER_KIND_MAP: Record<RunTriggerKind, true> = {
  manual: true,
  scheduled: true,
};

const ANALYST_COMPLETED_STATUS_MAP: Record<AnalystCompletedStatus, true> = {
  ok: true,
  fallback_host: true,
};

const HEALTH_STATE_MAP: Record<HealthState, true> = {
  healthy: true,
  suspect: true,
  confirmed_drift: true,
  repairing: true,
  probation: true,
  needs_attention: true,
};

const RUN_STATUS_MAP: Record<RunStatus, true> = {
  ok: true,
  fetch_error: true,
  extract_error: true,
  quarantined: true,
  needs_attention: true,
  interrupted: true,
  sandbox_unavailable: true,
};

const EXPLORE_SESSION_STATE_MAP: Record<ExploreSessionState, true> = {
  running: true,
  awaiting_approval: true,
  approved: true,
  rejected: true,
  failed: true,
};

const GRADUATION_STATE_MAP: Record<GraduationState, true> = {
  exploring: true,
  probation: true,
  scripted: true,
};

const SANDBOX_IMAGE_PIN_SOURCE_MAP: Record<SandboxImagePinSource, true> = {
  env: true,
  file: true,
  none: true,
};

const BROWSER_SANDBOX_MODE_MAP: Record<BrowserSandboxMode, true> = {
  sandboxed: true,
  no_sandbox_fallback: true,
  unavailable: true,
};

const FETCH_STATUS_MAP: Record<FetchEventStatus, true> = {
  ok: true,
  fetch_error: true,
};

const EXTRACT_STATUS_MAP: Record<ExtractEventStatus, true> = {
  ok: true,
  extractor_error: true,
  validation_error: true,
  timeout: true,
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

function isNonNegativeSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isPositiveSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

function isFiniteNonNegativeNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isHealthState(value: unknown): value is HealthState {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(HEALTH_STATE_MAP, value)
  );
}

function isRunStatus(value: unknown): value is RunStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(RUN_STATUS_MAP, value)
  );
}

function isFetchEventStatus(value: unknown): value is FetchEventStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(FETCH_STATUS_MAP, value)
  );
}

function isExtractEventStatus(value: unknown): value is ExtractEventStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(EXTRACT_STATUS_MAP, value)
  );
}

function isSSEEventType(value: unknown): value is SSEEventType {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(SSE_EVENT_TYPE_MAP, value)
  );
}

function isExploreSessionState(value: unknown): value is ExploreSessionState {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(EXPLORE_SESSION_STATE_MAP, value)
  );
}

function isGraduationState(value: unknown): value is GraduationState {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(GRADUATION_STATE_MAP, value)
  );
}

function isRepairTriggerReason(
  value: unknown,
): value is RepairTriggerEventReason {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(REPAIR_TRIGGER_REASON_MAP, value)
  );
}

function isRepairCompletedStatus(
  value: unknown,
): value is RepairCompletedStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(REPAIR_COMPLETED_STATUS_MAP, value)
  );
}

function isNullableUnitIntervalNumber(value: unknown): value is number | null {
  return (
    value === null ||
    (typeof value === "number" &&
      Number.isFinite(value) &&
      value >= 0 &&
      value <= 1)
  );
}

function isSandboxImagePinSource(
  value: unknown,
): value is SandboxImagePinSource {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(SANDBOX_IMAGE_PIN_SOURCE_MAP, value)
  );
}

function isRunTriggerKind(value: unknown): value is RunTriggerKind {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(RUN_TRIGGER_KIND_MAP, value)
  );
}

function isAnalystCompletedStatus(
  value: unknown,
): value is AnalystCompletedStatus {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(ANALYST_COMPLETED_STATUS_MAP, value)
  );
}

export function buildSSEStreamUrl(
  baseUrl = "/api/events",
  options?: { readonly radarId?: string | null },
): string {
  const radarId = options?.radarId;
  if (radarId === undefined || radarId === null) {
    return baseUrl;
  }
  if (!isNonBlankString(radarId)) {
    throw new Error("radarId must be a non-empty string");
  }
  const separator = baseUrl.includes("?") ? "&" : "?";
  return `${baseUrl}${separator}radar_id=${encodeURIComponent(radarId)}`;
}

export function parseHeartbeatPayload(payload: unknown): HeartbeatPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const seq = payload["seq"];
  const serverTime = payload["server_time"];

  if (!isPositiveSafeInt(seq)) {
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

function parseRunStartedPayload(payload: unknown): RunStartedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const specVersion = payload["spec_version"];
  const rawTrigger = payload["trigger"];
  const trigger = rawTrigger === undefined ? "manual" : rawTrigger;

  if (!isPositiveSafeInt(specVersion)) {
    return null;
  }
  if (!isRunTriggerKind(trigger)) {
    return null;
  }

  return {
    spec_version: specVersion,
    trigger,
  };
}

function parseFetchCompletedPayload(payload: unknown): FetchCompletedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const rawBundleId = payload["bundle_id"];
  const documentCount = payload["document_count"];
  const status = payload["status"];
  const rawErrorCode = payload["error_code"];

  const bundleId = rawBundleId === undefined ? null : rawBundleId;
  const errorCode = rawErrorCode === undefined ? null : rawErrorCode;

  if (!isNullableNonBlankString(bundleId) || !isNullableNonBlankString(errorCode)) {
    return null;
  }
  if (!isNonNegativeSafeInt(documentCount) || !isFetchEventStatus(status)) {
    return null;
  }

  return {
    bundle_id: bundleId,
    document_count: documentCount,
    status,
    error_code: errorCode,
  };
}

function parseExtractCompletedPayload(payload: unknown): ExtractCompletedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const status = payload["status"];
  const recordCount = payload["record_count"];
  const fillRate = payload["fill_rate"];

  if (!isExtractEventStatus(status) || !isNonNegativeSafeInt(recordCount)) {
    return null;
  }
  if (typeof fillRate !== "number" || !Number.isFinite(fillRate) || fillRate < 0 || fillRate > 1) {
    return null;
  }

  return {
    status,
    record_count: recordCount,
    fill_rate: fillRate,
  };
}

function parseDiffComputedPayload(payload: unknown): DiffComputedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const baseline = payload["baseline"];
  const newCount = payload["new_count"];
  const changedCount = payload["changed_count"];
  const goneCount = payload["gone_count"];
  const bulkSummary = payload["bulk_summary"];
  const quarantined = payload["quarantined"];

  if (
    typeof baseline !== "boolean" ||
    typeof bulkSummary !== "boolean" ||
    typeof quarantined !== "boolean"
  ) {
    return null;
  }
  if (
    !isNonNegativeSafeInt(newCount) ||
    !isNonNegativeSafeInt(changedCount) ||
    !isNonNegativeSafeInt(goneCount)
  ) {
    return null;
  }

  return {
    baseline,
    new_count: newCount,
    changed_count: changedCount,
    gone_count: goneCount,
    bulk_summary: bulkSummary,
    quarantined,
  };
}

function parseHealthChangedPayload(payload: unknown): HealthChangedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const previousState = payload["previous_state"];
  const newState = payload["new_state"];
  const reason = payload["reason"];
  const consecutiveSuspectRuns = payload["consecutive_suspect_runs"];

  if (!isHealthState(previousState) || !isHealthState(newState)) {
    return null;
  }
  if (!isNonBlankString(reason) || !isNonNegativeSafeInt(consecutiveSuspectRuns)) {
    return null;
  }

  return {
    previous_state: previousState,
    new_state: newState,
    reason,
    consecutive_suspect_runs: consecutiveSuspectRuns,
  };
}

function parseExploreUpdatedPayload(
  payload: unknown,
): ExploreUpdatedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const sessionId = payload["session_id"];
  const state = payload["state"];
  const turnsUsed = payload["turns_used"];
  const totalTokens = payload["total_tokens"];
  const rawPreviewRecordCount = payload["preview_record_count"];
  const rawFailureReason = payload["failure_reason"];

  const previewRecordCount =
    rawPreviewRecordCount === undefined ? 0 : rawPreviewRecordCount;
  const failureReason =
    rawFailureReason === undefined ? null : rawFailureReason;

  if (
    !isNonBlankString(sessionId) ||
    !isExploreSessionState(state) ||
    !isNonNegativeSafeInt(turnsUsed) ||
    !isNonNegativeSafeInt(totalTokens) ||
    !isNonNegativeSafeInt(previewRecordCount) ||
    !isNullableNonBlankString(failureReason)
  ) {
    return null;
  }

  return {
    session_id: sessionId,
    state,
    turns_used: turnsUsed,
    total_tokens: totalTokens,
    preview_record_count: previewRecordCount,
    failure_reason: failureReason,
  };
}

function parseGraduationChangedPayload(
  payload: unknown,
): GraduationChangedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const previousState = payload["previous_state"];
  const newState = payload["new_state"];
  const probationVerifiedRuns = payload["probation_verified_runs"];
  const probationRequiredRuns = payload["probation_required_runs"];
  const reason = payload["reason"];

  if (
    !isGraduationState(previousState) ||
    !isGraduationState(newState) ||
    !isNonNegativeSafeInt(probationVerifiedRuns) ||
    !isPositiveSafeInt(probationRequiredRuns) ||
    !isNonBlankString(reason)
  ) {
    return null;
  }

  return {
    previous_state: previousState,
    new_state: newState,
    probation_verified_runs: probationVerifiedRuns,
    probation_required_runs: probationRequiredRuns,
    reason,
  };
}

function parseRepairStartedPayload(
  payload: unknown,
): RepairStartedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const attemptId = payload["attempt_id"];
  const attemptNumber = payload["attempt_number"];
  const fromSpecVersion = payload["from_spec_version"];
  const triggerReason = payload["trigger_reason"];

  if (
    !isNonBlankString(attemptId) ||
    !isPositiveSafeInt(attemptNumber) ||
    !isPositiveSafeInt(fromSpecVersion) ||
    !isRepairTriggerReason(triggerReason)
  ) {
    return null;
  }

  return {
    attempt_id: attemptId,
    attempt_number: attemptNumber,
    from_spec_version: fromSpecVersion,
    trigger_reason: triggerReason,
  };
}

function parseRepairCompletedPayload(
  payload: unknown,
): RepairCompletedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const attemptId = payload["attempt_id"];
  const attemptNumber = payload["attempt_number"];
  const fromSpecVersion = payload["from_spec_version"];
  const toSpecVersion =
    payload["to_spec_version"] === undefined ? null : payload["to_spec_version"];
  const status = payload["status"];
  const shadowOverlapScore =
    payload["shadow_overlap_score"] === undefined
      ? null
      : payload["shadow_overlap_score"];
  const shadowFillRate =
    payload["shadow_fill_rate"] === undefined ? null : payload["shadow_fill_rate"];
  const llmCalls = payload["llm_calls"] === undefined ? 0 : payload["llm_calls"];
  const totalTokens =
    payload["total_tokens"] === undefined ? 0 : payload["total_tokens"];
  const detail = payload["detail"] === undefined ? "" : payload["detail"];

  if (
    !isNonBlankString(attemptId) ||
    !isPositiveSafeInt(attemptNumber) ||
    !isPositiveSafeInt(fromSpecVersion) ||
    !(toSpecVersion === null || isPositiveSafeInt(toSpecVersion)) ||
    !isRepairCompletedStatus(status) ||
    !isNullableUnitIntervalNumber(shadowOverlapScore) ||
    !isNullableUnitIntervalNumber(shadowFillRate) ||
    !isNonNegativeSafeInt(llmCalls) ||
    !isNonNegativeSafeInt(totalTokens) ||
    typeof detail !== "string"
  ) {
    return null;
  }

  return {
    attempt_id: attemptId,
    attempt_number: attemptNumber,
    from_spec_version: fromSpecVersion,
    to_spec_version: toSpecVersion,
    status,
    shadow_overlap_score: shadowOverlapScore,
    shadow_fill_rate: shadowFillRate,
    llm_calls: llmCalls,
    total_tokens: totalTokens,
    detail,
  };
}

function parseAnalystCompletedPayload(
  payload: unknown,
): AnalystCompletedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const briefId = payload["brief_id"];
  const alertId = payload["alert_id"] === undefined ? null : payload["alert_id"];
  const status = payload["status"];
  const headline = payload["headline"];
  const itemCount = payload["item_count"];
  const llmCalls = payload["llm_calls"] === undefined ? 0 : payload["llm_calls"];
  const totalTokens =
    payload["total_tokens"] === undefined ? 0 : payload["total_tokens"];

  if (
    !isNonBlankString(briefId) ||
    !isNullableNonBlankString(alertId) ||
    !isAnalystCompletedStatus(status) ||
    !isNonBlankString(headline) ||
    !isNonNegativeSafeInt(itemCount) ||
    !isNonNegativeSafeInt(llmCalls) ||
    !isNonNegativeSafeInt(totalTokens)
  ) {
    return null;
  }

  return {
    brief_id: briefId,
    alert_id: alertId,
    status,
    headline,
    item_count: itemCount,
    llm_calls: llmCalls,
    total_tokens: totalTokens,
  };
}

function isSpecAuthor(value: unknown): value is SpecAuthor {
  return typeof value === "string" && Object.prototype.hasOwnProperty.call(SPEC_AUTHOR_MAP, value);
}

function parseSpecUpdatedPayload(payload: unknown): SpecUpdatedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const fromVersion = payload["from_version"];
  const toVersion = payload["to_version"];
  const author = payload["author"];
  const rolledBackToVersion =
    payload["rolled_back_to_version"] === undefined ? null : payload["rolled_back_to_version"];
  const summary = payload["summary"];
  const healthState = payload["health_state"];

  if (
    !isPositiveSafeInt(fromVersion) ||
    !isPositiveSafeInt(toVersion) ||
    toVersion < 2 ||
    !isSpecAuthor(author) ||
    !(rolledBackToVersion === null || isPositiveSafeInt(rolledBackToVersion)) ||
    !isNonBlankString(summary) ||
    !isHealthState(healthState)
  ) {
    return null;
  }

  return {
    from_version: fromVersion,
    to_version: toVersion,
    author,
    rolled_back_to_version: rolledBackToVersion,
    summary,
    health_state: healthState,
  };
}

function parseActionPendingPayload(
  payload: unknown,
): ActionPendingPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const actionId = payload["action_id"];
  const briefId = payload["brief_id"] === undefined ? null : payload["brief_id"];
  const serverId =
    payload["server_id"] === undefined ? null : payload["server_id"];
  const serverName = payload["server_name"];
  const toolName = payload["tool_name"];
  const title = payload["title"];
  const expiresAt = payload["expires_at"];

  if (
    !isNonBlankString(actionId) ||
    !isNullableNonBlankString(briefId) ||
    !isNullableNonBlankString(serverId) ||
    !isNonBlankString(serverName) ||
    !isNonBlankString(toolName) ||
    !isNonBlankString(title) ||
    !isNonBlankString(expiresAt)
  ) {
    return null;
  }

  return {
    action_id: actionId,
    brief_id: briefId,
    server_id: serverId,
    server_name: serverName,
    tool_name: toolName,
    title,
    expires_at: expiresAt,
  };
}

function parseRunFinishedPayload(payload: unknown): RunFinishedPayload | null {
  if (!isPlainObject(payload)) {
    return null;
  }

  const status = payload["status"];
  const recordsExtracted = payload["records_extracted"];
  const changesDetected = payload["changes_detected"];
  const healthState = payload["health_state"];
  const isStale = payload["is_stale"];
  const durationMs = payload["duration_ms"];

  if (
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
    status,
    records_extracted: recordsExtracted,
    changes_detected: changesDetected,
    health_state: healthState,
    is_stale: isStale,
    duration_ms: durationMs,
  };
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
  if (!isSSEEventType(type) || !isPlainObject(payload)) {
    return null;
  }

  if (type === "system.heartbeat") {
    if (radarId !== null || sourceId !== null || runId !== null) {
      return null;
    }
    const parsedPayload = parseHeartbeatPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: null,
      source_id: null,
      run_id: null,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "analyst.completed") {
    const normalizedRadarId = radarId === undefined ? null : radarId;
    const normalizedSourceId = sourceId === undefined ? null : sourceId;
    const normalizedRunId = runId === undefined ? null : runId;
    if (
      !isNullableNonBlankString(normalizedRadarId) ||
      !isNullableNonBlankString(normalizedSourceId) ||
      !isNullableNonBlankString(normalizedRunId)
    ) {
      return null;
    }
    if (normalizedRadarId === null && normalizedSourceId === null) {
      return null;
    }
    const parsedPayload = parseAnalystCompletedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: normalizedRadarId,
      source_id: normalizedSourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "action.pending") {
    const normalizedRadarId = radarId === undefined ? null : radarId;
    const normalizedSourceId = sourceId === undefined ? null : sourceId;
    const normalizedRunId = runId === undefined ? null : runId;
    if (
      !isNullableNonBlankString(normalizedRadarId) ||
      !isNullableNonBlankString(normalizedSourceId) ||
      !isNullableNonBlankString(normalizedRunId)
    ) {
      return null;
    }
    if (normalizedRadarId === null && normalizedSourceId === null) {
      return null;
    }
    const parsedPayload = parseActionPendingPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: normalizedRadarId,
      source_id: normalizedSourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (!isNullableNonBlankString(radarId) || !isNonBlankString(sourceId)) {
    return null;
  }

  if (type === "explore.updated") {
    const normalizedRunId = runId === undefined ? null : runId;
    if (!isNullableNonBlankString(normalizedRunId)) {
      return null;
    }
    const parsedPayload = parseExploreUpdatedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: radarId,
      source_id: sourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "graduation.changed") {
    const normalizedRunId = runId === undefined ? null : runId;
    if (!isNullableNonBlankString(normalizedRunId)) {
      return null;
    }
    const parsedPayload = parseGraduationChangedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: radarId,
      source_id: sourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "health.changed") {
    const normalizedRunId = runId === undefined ? null : runId;
    if (!isNullableNonBlankString(normalizedRunId)) {
      return null;
    }
    const parsedPayload = parseHealthChangedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: radarId,
      source_id: sourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "repair.started") {
    const normalizedRunId = runId === undefined ? null : runId;
    if (!isNullableNonBlankString(normalizedRunId)) {
      return null;
    }
    const parsedPayload = parseRepairStartedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: radarId,
      source_id: sourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "repair.completed") {
    const normalizedRunId = runId === undefined ? null : runId;
    if (!isNullableNonBlankString(normalizedRunId)) {
      return null;
    }
    const parsedPayload = parseRepairCompletedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: radarId,
      source_id: sourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (type === "spec.updated") {
    const normalizedRunId = runId === undefined ? null : runId;
    if (!isNullableNonBlankString(normalizedRunId)) {
      return null;
    }
    const parsedPayload = parseSpecUpdatedPayload(payload);
    if (parsedPayload === null) {
      return null;
    }
    return {
      v: 1,
      event_id: eventId,
      ts,
      radar_id: radarId,
      source_id: sourceId,
      run_id: normalizedRunId,
      type,
      payload: parsedPayload,
    };
  }

  if (!isNonBlankString(runId)) {
    return null;
  }

  switch (type) {
    case "run.started": {
      const parsedPayload = parseRunStartedPayload(payload);
      if (parsedPayload === null) {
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
        payload: parsedPayload,
      };
    }
    case "fetch.completed": {
      const parsedPayload = parseFetchCompletedPayload(payload);
      if (parsedPayload === null) {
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
        payload: parsedPayload,
      };
    }
    case "extract.completed": {
      const parsedPayload = parseExtractCompletedPayload(payload);
      if (parsedPayload === null) {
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
        payload: parsedPayload,
      };
    }
    case "diff.computed": {
      const parsedPayload = parseDiffComputedPayload(payload);
      if (parsedPayload === null) {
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
        payload: parsedPayload,
      };
    }
    case "run.finished": {
      const parsedPayload = parseRunFinishedPayload(payload);
      if (parsedPayload === null) {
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
        payload: parsedPayload,
      };
    }
  }
}

export function parseHealthResponse(raw: unknown): HealthResponse | null {
  if (!isPlainObject(raw)) {
    return null;
  }

  const status = raw["status"];
  const version = raw["version"];
  const dbJournalMode = raw["db_journal_mode"];
  const schemaVersion = raw["schema_version"];
  const rawDevLoopbackAllow = raw["dev_loopback_allow"];
  const rawPinSource = raw["sandbox_image_pin_source"];
  const rawLlmConfigured = raw["llm_configured"];
  const rawBrowserAvailable = raw["browser_available"];
  const rawBrowserSandboxMode = raw["browser_sandbox_mode"];

  if (status !== "ok") {
    return null;
  }
  if (typeof version !== "string" || typeof dbJournalMode !== "string") {
    return null;
  }
  if (schemaVersion !== null && typeof schemaVersion !== "string") {
    return null;
  }

  let devLoopbackAllow: string[] = [];
  if (rawDevLoopbackAllow !== undefined) {
    if (
      !Array.isArray(rawDevLoopbackAllow) ||
      !rawDevLoopbackAllow.every((entry): entry is string => typeof entry === "string")
    ) {
      return null;
    }
    devLoopbackAllow = [...rawDevLoopbackAllow];
  }

  const sandboxImagePinSource =
    rawPinSource === undefined ? "none" : rawPinSource;
  if (!isSandboxImagePinSource(sandboxImagePinSource)) {
    return null;
  }

  const llmConfigured =
    rawLlmConfigured === undefined ? false : rawLlmConfigured;
  if (typeof llmConfigured !== "boolean") {
    return null;
  }

  const browserAvailable =
    rawBrowserAvailable === undefined ? false : rawBrowserAvailable;
  if (typeof browserAvailable !== "boolean") {
    return null;
  }

  const browserSandboxMode =
    rawBrowserSandboxMode === undefined ? "unavailable" : rawBrowserSandboxMode;
  if (
    typeof browserSandboxMode !== "string" ||
    !Object.prototype.hasOwnProperty.call(
      BROWSER_SANDBOX_MODE_MAP,
      browserSandboxMode,
    )
  ) {
    return null;
  }

  return {
    status,
    version,
    db_journal_mode: dbJournalMode,
    schema_version: schemaVersion,
    dev_loopback_allow: devLoopbackAllow,
    sandbox_image_pin_source: sandboxImagePinSource,
    llm_configured: llmConfigured,
    browser_available: browserAvailable,
    browser_sandbox_mode: browserSandboxMode as BrowserSandboxMode,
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
  const streamUrl = buildSSEStreamUrl(url, { radarId: options?.radarId });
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

    const source = eventSourceFactory(streamUrl);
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
        resetHeartbeatTimer(source);
        setStatus("connected");
        handlers.onEvent?.(parsed);
        handlers.onHeartbeat?.(parsed.payload, parsed);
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
