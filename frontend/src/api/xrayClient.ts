import type { components } from "./generated";
import { ApiError, buildJsonMutationInit } from "./sourcesClient";

export type DailyTokenUsagePointDTO =
  components["schemas"]["DailyTokenUsagePointDTO"];
export type SourceUsageSummaryDTO =
  components["schemas"]["SourceUsageSummaryDTO"];
export type RunEventDTO = components["schemas"]["RunEventDTO"];
export type SourceXRayResponse = components["schemas"]["SourceXRayResponse"];
export type SourceSpecVersionSummaryDTO =
  components["schemas"]["SourceSpecVersionSummaryDTO"];
export type SourceSpecListResponse =
  components["schemas"]["SourceSpecListResponse"];
export type SourceSpecDetailDTO = components["schemas"]["SourceSpecDetailDTO"];
export type SourceSpecDiffResponse =
  components["schemas"]["SourceSpecDiffResponse"];
export type DryRunResultDTO = components["schemas"]["DryRunResultDTO"];
export type ManualSpecEditPayloadDTO =
  components["schemas"]["ManualSpecEditPayloadDTO"];
export type ManualSpecEditResponse =
  components["schemas"]["ManualSpecEditResponse"];
export type SpecRollbackRequest = components["schemas"]["SpecRollbackRequest"];
export type SpecRollbackResponse =
  components["schemas"]["SpecRollbackResponse"];
export type SnapshotDocMetaDTO = components["schemas"]["SnapshotDocMetaDTO"];
export type SnapshotBundleSummaryDTO =
  components["schemas"]["SnapshotBundleSummaryDTO"];
export type SnapshotsListResponse =
  components["schemas"]["SnapshotsListResponse"];
export type SnapshotPreviewResponse =
  components["schemas"]["SnapshotPreviewResponse"];

export interface FetchSourceXRayOptions {
  readonly afterEventId?: string | null;
  readonly cursor?: string | null;
  readonly limit?: number;
  readonly eventType?: string | null;
  readonly signal?: AbortSignal;
}

export interface FetchSnapshotPreviewOptions {
  readonly docIndex?: number;
  readonly xhrIndex?: number | null;
  readonly signal?: AbortSignal;
}

function encodeSegment(raw: string): string {
  return encodeURIComponent(raw.trim());
}

async function parseErrorDetail(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as unknown;
    if (
      typeof payload === "object" &&
      payload !== null &&
      "detail" in payload
    ) {
      const detail = (payload as { detail?: unknown }).detail;
      if (typeof detail === "string" && detail.trim().length > 0) {
        return detail.trim();
      }
      if (Array.isArray(detail) && detail.length > 0) {
        const messages = detail
          .map((item) => {
            if (typeof item === "string") {
              return item;
            }
            if (
              typeof item === "object" &&
              item !== null &&
              "msg" in item &&
              typeof (item as { msg?: unknown }).msg === "string"
            ) {
              return (item as { msg: string }).msg;
            }
            return "";
          })
          .filter((msg) => msg.length > 0);
        if (messages.length > 0) {
          return messages.join("; ");
        }
      }
    }
  } catch {
    // Fall back to HTTP status text when response body is not JSON.
  }
  return response.statusText || `HTTP ${response.status}`;
}

async function requestTypedJson<T>(
  url: string,
  init: RequestInit,
): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const detail = await parseErrorDetail(response);
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

function buildGetRequestInit(signal?: AbortSignal): RequestInit {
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

export async function fetchSourceXRay(
  sourceId: string,
  options: FetchSourceXRayOptions = {},
): Promise<SourceXRayResponse> {
  const params = new URLSearchParams();
  if (
    typeof options.afterEventId === "string" &&
    options.afterEventId.trim().length > 0
  ) {
    params.set("after_event_id", options.afterEventId.trim());
  }
  if (typeof options.cursor === "string" && options.cursor.trim().length > 0) {
    params.set("cursor", options.cursor.trim());
  }
  if (typeof options.limit === "number" && Number.isFinite(options.limit)) {
    params.set("limit", String(Math.max(1, Math.trunc(options.limit))));
  }
  if (
    typeof options.eventType === "string" &&
    options.eventType.trim().length > 0
  ) {
    params.set("event_type", options.eventType.trim());
  }
  const qs = params.toString();
  const url = `/api/sources/${encodeSegment(sourceId)}/xray${qs ? `?${qs}` : ""}`;
  return requestTypedJson<SourceXRayResponse>(
    url,
    buildGetRequestInit(options.signal),
  );
}

export async function fetchSourceSpecs(
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourceSpecListResponse> {
  return requestTypedJson<SourceSpecListResponse>(
    `/api/sources/${encodeSegment(sourceId)}/specs`,
    buildGetRequestInit(signal),
  );
}

export async function fetchSourceSpecDetail(
  sourceId: string,
  version: number,
  signal?: AbortSignal,
): Promise<SourceSpecDetailDTO> {
  return requestTypedJson<SourceSpecDetailDTO>(
    `/api/sources/${encodeSegment(sourceId)}/specs/${Math.trunc(version)}`,
    buildGetRequestInit(signal),
  );
}

export async function fetchSourceSpecDiff(
  sourceId: string,
  fromVersion: number,
  toVersion: number,
  signal?: AbortSignal,
): Promise<SourceSpecDiffResponse> {
  const params = new URLSearchParams({
    from_version: String(Math.trunc(fromVersion)),
    to_version: String(Math.trunc(toVersion)),
  });
  return requestTypedJson<SourceSpecDiffResponse>(
    `/api/sources/${encodeSegment(sourceId)}/specs/diff?${params.toString()}`,
    buildGetRequestInit(signal),
  );
}

export async function submitManualSpecEdit(
  sourceId: string,
  payload: ManualSpecEditPayloadDTO,
  signal?: AbortSignal,
): Promise<ManualSpecEditResponse> {
  return requestTypedJson<ManualSpecEditResponse>(
    `/api/sources/${encodeSegment(sourceId)}/specs/manual`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function rollbackSourceSpec(
  sourceId: string,
  payload: SpecRollbackRequest,
  signal?: AbortSignal,
): Promise<SpecRollbackResponse> {
  return requestTypedJson<SpecRollbackResponse>(
    `/api/sources/${encodeSegment(sourceId)}/specs/rollback`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function fetchSourceSnapshots(
  sourceId: string,
  signal?: AbortSignal,
): Promise<SnapshotsListResponse> {
  return requestTypedJson<SnapshotsListResponse>(
    `/api/sources/${encodeSegment(sourceId)}/snapshots`,
    buildGetRequestInit(signal),
  );
}

export async function fetchSnapshotPreview(
  sourceId: string,
  bundleId: string,
  options: FetchSnapshotPreviewOptions = {},
): Promise<SnapshotPreviewResponse> {
  const params = new URLSearchParams();
  if (typeof options.docIndex === "number" && Number.isFinite(options.docIndex)) {
    params.set("doc_index", String(Math.max(0, Math.trunc(options.docIndex))));
  }
  if (typeof options.xhrIndex === "number" && Number.isFinite(options.xhrIndex)) {
    params.set("xhr_index", String(Math.max(0, Math.trunc(options.xhrIndex))));
  }
  const qs = params.toString();
  const url = `/api/sources/${encodeSegment(sourceId)}/snapshots/${encodeSegment(bundleId)}/preview${qs ? `?${qs}` : ""}`;
  return requestTypedJson<SnapshotPreviewResponse>(
    url,
    buildGetRequestInit(options.signal),
  );
}
