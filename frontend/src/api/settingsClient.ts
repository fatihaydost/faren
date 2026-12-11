import type { components } from "./generated";
import { ApiError, buildJsonMutationInit } from "./sourcesClient";

export type SecretMetadataDTO = components["schemas"]["SecretMetadataDTO"];
export type SecretsListResponse = components["schemas"]["SecretsListResponse"];
export type SecretCreateRequest = components["schemas"]["SecretCreateRequest"];
export type SecretUpdateRequest = components["schemas"]["SecretUpdateRequest"];
export type SecretDeleteResponse =
  components["schemas"]["SecretDeleteResponse"];
export type ModelTargetDTO = components["schemas"]["ModelTargetDTO"];
export type RoleModelConfigDTO = components["schemas"]["RoleModelConfigDTO"];
export type ModelConfigsListResponse =
  components["schemas"]["ModelConfigsListResponse"];
export type ModelConfigRoleUpdateRequest =
  components["schemas"]["ModelConfigRoleUpdateRequest"];
export type ModelConfigRoleUpdateResponse =
  components["schemas"]["ModelConfigRoleUpdateResponse"];
export type PreferencesDTO = components["schemas"]["PreferencesDTO"];
export type PreferencesUpdateRequest =
  components["schemas"]["PreferencesUpdateRequest"];
export type WorkspaceUsageResponse =
  components["schemas"]["WorkspaceUsageResponse"];
export type RoleName = RoleModelConfigDTO["role"];
export type SecretKind = SecretMetadataDTO["kind"];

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
    // Ignore JSON decode errors on non-JSON error bodies.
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

export async function fetchSecrets(
  signal?: AbortSignal,
): Promise<SecretsListResponse> {
  return requestTypedJson<SecretsListResponse>(
    "/api/secrets",
    buildGetRequestInit(signal),
  );
}

export async function createSecret(
  payload: SecretCreateRequest,
  signal?: AbortSignal,
): Promise<SecretMetadataDTO> {
  return requestTypedJson<SecretMetadataDTO>(
    "/api/secrets",
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function updateSecret(
  name: string,
  payload: SecretUpdateRequest,
  signal?: AbortSignal,
): Promise<SecretMetadataDTO> {
  return requestTypedJson<SecretMetadataDTO>(
    `/api/secrets/${encodeURIComponent(name.trim())}`,
    buildJsonMutationInit("PUT", JSON.stringify(payload), signal),
  );
}

export async function deleteSecret(
  name: string,
  signal?: AbortSignal,
): Promise<SecretDeleteResponse> {
  return requestTypedJson<SecretDeleteResponse>(
    `/api/secrets/${encodeURIComponent(name.trim())}`,
    buildJsonMutationInit("DELETE", "{}", signal),
  );
}

export async function fetchModelConfigs(
  signal?: AbortSignal,
): Promise<ModelConfigsListResponse> {
  return requestTypedJson<ModelConfigsListResponse>(
    "/api/model-configs",
    buildGetRequestInit(signal),
  );
}

export async function updateRoleModelConfig(
  role: RoleName,
  payload: ModelConfigRoleUpdateRequest,
  signal?: AbortSignal,
): Promise<ModelConfigRoleUpdateResponse> {
  return requestTypedJson<ModelConfigRoleUpdateResponse>(
    `/api/model-configs/${encodeURIComponent(role)}`,
    buildJsonMutationInit("PUT", JSON.stringify(payload), signal),
  );
}

export async function fetchPreferences(
  signal?: AbortSignal,
): Promise<PreferencesDTO> {
  return requestTypedJson<PreferencesDTO>(
    "/api/preferences",
    buildGetRequestInit(signal),
  );
}

export async function updatePreferences(
  payload: PreferencesUpdateRequest,
  signal?: AbortSignal,
): Promise<PreferencesDTO> {
  return requestTypedJson<PreferencesDTO>(
    "/api/preferences",
    buildJsonMutationInit("PUT", JSON.stringify(payload), signal),
  );
}

export async function fetchWorkspaceUsage(
  signal?: AbortSignal,
): Promise<WorkspaceUsageResponse> {
  return requestTypedJson<WorkspaceUsageResponse>(
    "/api/usage",
    buildGetRequestInit(signal),
  );
}
