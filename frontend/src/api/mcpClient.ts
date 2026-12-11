import type { components } from "./generated";
import { ApiError, buildJsonMutationInit } from "./sourcesClient";

export type McpDiscoveredToolDTO = components["schemas"]["McpDiscoveredToolDTO"];
export type McpServerDTO = components["schemas"]["McpServerDTO"];
export type McpServersListResponse =
  components["schemas"]["McpServersListResponse"];
export type McpServerCreateRequest =
  components["schemas"]["McpServerCreateRequest"];
export type McpServerUpdateRequest =
  components["schemas"]["McpServerUpdateRequest"];
export type McpServerDeleteResponse =
  components["schemas"]["McpServerDeleteResponse"];
export type McpToolTestRequest = components["schemas"]["McpToolTestRequest"];
export type McpToolCallDTO = components["schemas"]["McpToolCallDTO"];
export type McpToolCallsListResponse =
  components["schemas"]["McpToolCallsListResponse"];
export type McpToolPolicy = NonNullable<
  McpServerDTO["tool_policies"]
>[string];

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

export async function fetchMcpServers(
  signal?: AbortSignal,
): Promise<McpServersListResponse> {
  return requestTypedJson<McpServersListResponse>(
    "/api/mcp-servers",
    buildGetRequestInit(signal),
  );
}

export async function createMcpServer(
  payload: McpServerCreateRequest,
  signal?: AbortSignal,
): Promise<McpServerDTO> {
  return requestTypedJson<McpServerDTO>(
    "/api/mcp-servers",
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function updateMcpServer(
  serverId: string,
  payload: McpServerUpdateRequest,
  signal?: AbortSignal,
): Promise<McpServerDTO> {
  return requestTypedJson<McpServerDTO>(
    `/api/mcp-servers/${encodeURIComponent(serverId.trim())}`,
    buildJsonMutationInit("PUT", JSON.stringify(payload), signal),
  );
}

export async function deleteMcpServer(
  serverId: string,
  signal?: AbortSignal,
): Promise<McpServerDeleteResponse> {
  return requestTypedJson<McpServerDeleteResponse>(
    `/api/mcp-servers/${encodeURIComponent(serverId.trim())}`,
    buildJsonMutationInit("DELETE", "{}", signal),
  );
}

export async function discoverMcpServerTools(
  serverId: string,
  signal?: AbortSignal,
): Promise<McpServerDTO> {
  return requestTypedJson<McpServerDTO>(
    `/api/mcp-servers/${encodeURIComponent(serverId.trim())}/discover`,
    buildJsonMutationInit("POST", "{}", signal),
  );
}

export async function testMcpTool(
  serverId: string,
  toolName: string,
  payload: McpToolTestRequest,
  signal?: AbortSignal,
): Promise<McpToolCallDTO> {
  return requestTypedJson<McpToolCallDTO>(
    `/api/mcp-servers/${encodeURIComponent(serverId.trim())}/tools/${encodeURIComponent(toolName.trim())}/test`,
    buildJsonMutationInit("POST", JSON.stringify(payload), signal),
  );
}

export async function fetchMcpToolCalls(
  serverId: string,
  limit = 25,
  signal?: AbortSignal,
): Promise<McpToolCallsListResponse> {
  const safeLimit = Math.min(100, Math.max(1, Math.trunc(limit)));
  return requestTypedJson<McpToolCallsListResponse>(
    `/api/mcp-servers/${encodeURIComponent(serverId.trim())}/calls?limit=${safeLimit}`,
    buildGetRequestInit(signal),
  );
}
