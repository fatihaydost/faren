import type { components } from "./generated";
import { ApiError, buildJsonMutationInit } from "./sourcesClient";

export type PendingActionDTO = components["schemas"]["PendingActionDTO"];
export type PendingActionStatus = PendingActionDTO["status"];
export type PendingActionsListResponse =
  components["schemas"]["PendingActionsListResponse"];
export type ActionApproveRequest =
  components["schemas"]["ActionApproveRequest"];
export type ActionRejectRequest = components["schemas"]["ActionRejectRequest"];

export interface FetchActionsOptions {
  readonly status?: PendingActionStatus;
  readonly radarId?: string;
  readonly limit?: number;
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
    // Ignore non-JSON error bodies.
  }
  return response.statusText || `HTTP ${response.status}`;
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

export async function fetchActions(
  options: FetchActionsOptions = {},
  signal?: AbortSignal,
): Promise<PendingActionsListResponse> {
  const params = new URLSearchParams();
  if (options.status !== undefined) {
    params.set("status", options.status);
  }
  if (options.radarId !== undefined && options.radarId.trim().length > 0) {
    params.set("radar_id", options.radarId.trim());
  }
  if (options.limit !== undefined) {
    params.set("limit", String(options.limit));
  }
  const qs = params.toString();
  const url = qs.length > 0 ? `/api/actions?${qs}` : "/api/actions";
  return requestTypedJson<PendingActionsListResponse>(
    url,
    buildGetRequestInit(signal),
  );
}

export async function fetchAction(
  actionId: string,
  signal?: AbortSignal,
): Promise<PendingActionDTO> {
  return requestTypedJson<PendingActionDTO>(
    `/api/actions/${encodeURIComponent(actionId.trim())}`,
    buildGetRequestInit(signal),
  );
}

export async function approveAction(
  actionId: string,
  payload: ActionApproveRequest = {},
  signal?: AbortSignal,
): Promise<PendingActionDTO> {
  return requestTypedJson<PendingActionDTO>(
    `/api/actions/${encodeURIComponent(actionId.trim())}/approve`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function rejectAction(
  actionId: string,
  payload: ActionRejectRequest = {},
  signal?: AbortSignal,
): Promise<PendingActionDTO> {
  return requestTypedJson<PendingActionDTO>(
    `/api/actions/${encodeURIComponent(actionId.trim())}/reject`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}
