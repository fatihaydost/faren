import type { components } from "./generated";
import { ApiError, buildJsonMutationInit } from "./sourcesClient";

export type SkillDTO = components["schemas"]["SkillDTO"];
export type SkillsListResponse = components["schemas"]["SkillsListResponse"];
export type SkillCreateRequest = components["schemas"]["SkillCreateRequest"];
export type SkillUpdateRequest = components["schemas"]["SkillUpdateRequest"];
export type SkillDeleteResponse = components["schemas"]["SkillDeleteResponse"];
export type SkillExportResponse = components["schemas"]["SkillExportResponse"];
export type SkillImportRequest = components["schemas"]["SkillImportRequest"];

export interface FetchSkillsOptions {
  readonly enabled?: boolean;
  readonly scopeRadarId?: string;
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

export async function fetchSkills(
  options: FetchSkillsOptions = {},
  signal?: AbortSignal,
): Promise<SkillsListResponse> {
  const params = new URLSearchParams();
  if (options.enabled !== undefined) {
    params.set("enabled", options.enabled ? "true" : "false");
  }
  if (
    options.scopeRadarId !== undefined &&
    options.scopeRadarId.trim().length > 0
  ) {
    params.set("scope_radar_id", options.scopeRadarId.trim());
  }
  const qs = params.toString();
  const url = qs.length > 0 ? `/api/skills?${qs}` : "/api/skills";
  return requestTypedJson<SkillsListResponse>(url, buildGetRequestInit(signal));
}

export async function createSkill(
  payload: SkillCreateRequest,
  signal?: AbortSignal,
): Promise<SkillDTO> {
  return requestTypedJson<SkillDTO>(
    "/api/skills",
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function updateSkill(
  skillId: string,
  payload: SkillUpdateRequest,
  signal?: AbortSignal,
): Promise<SkillDTO> {
  return requestTypedJson<SkillDTO>(
    `/api/skills/${encodeURIComponent(skillId.trim())}`,
    buildJsonMutationInit("PUT", JSON.stringify(payload), signal),
  );
}

export async function deleteSkill(
  skillId: string,
  signal?: AbortSignal,
): Promise<SkillDeleteResponse> {
  return requestTypedJson<SkillDeleteResponse>(
    `/api/skills/${encodeURIComponent(skillId.trim())}`,
    buildJsonMutationInit("DELETE", "{}", signal),
  );
}

export async function exportSkillMarkdown(
  skillId: string,
  signal?: AbortSignal,
): Promise<SkillExportResponse> {
  return requestTypedJson<SkillExportResponse>(
    `/api/skills/${encodeURIComponent(skillId.trim())}/export`,
    buildGetRequestInit(signal),
  );
}

export async function importSkillMarkdown(
  payload: SkillImportRequest,
  signal?: AbortSignal,
): Promise<SkillDTO> {
  return requestTypedJson<SkillDTO>(
    "/api/skills/import",
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}
