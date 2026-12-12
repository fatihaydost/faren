/**
 * M7 REST client for Preference Rules, Telegram Push Alerts, and Horizontal Starter Templates.
 */

import type { components } from "./generated";
import { ApiError } from "./sourcesClient";

export type PreferenceRuleDTO = components["schemas"]["PreferenceRuleDTO"];
export type PreferenceRuleListResponse =
  components["schemas"]["PreferenceRuleListResponse"];
export type PreferenceRuleCreateRequest =
  components["schemas"]["PreferenceRuleCreateRequest"];
export type PreferenceRuleUpdateRequest =
  components["schemas"]["PreferenceRuleUpdateRequest"];
export type PreferenceDistillRequest =
  components["schemas"]["PreferenceDistillRequest"];
export type PreferenceDistillResponse =
  components["schemas"]["PreferenceDistillResponse"];
export type TelegramStatusDTO = components["schemas"]["TelegramStatusDTO"];
export type TelegramTestResponse = components["schemas"]["TelegramTestResponse"];
export type TemplateCardDTO = components["schemas"]["TemplateCardDTO"];
export type TemplateListResponse = components["schemas"]["TemplateListResponse"];
export type SkillDTO = components["schemas"]["SkillDTO"];

async function requestJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(url, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init.headers ?? {}),
    },
  });
  if (!response.ok) {
    let detail: string | null = null;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      if (typeof parsed.detail === "string") {
        detail = parsed.detail;
      } else if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
        const first = parsed.detail[0] as { msg?: unknown };
        if (typeof first?.msg === "string") {
          detail = first.msg;
        }
      }
    } catch {
      detail = null;
    }
    throw new ApiError(
      response.status,
      detail ?? `HTTP ${response.status}`,
    );
  }
  return (await response.json()) as T;
}

export async function fetchPreferenceRules(
  signal?: AbortSignal,
): Promise<PreferenceRuleListResponse> {
  return requestJson<PreferenceRuleListResponse>("/api/preference-rules", {
    method: "GET",
    signal,
  });
}

export async function createPreferenceRule(
  payload: PreferenceRuleCreateRequest,
): Promise<PreferenceRuleDTO> {
  return requestJson<PreferenceRuleDTO>("/api/preference-rules", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function updatePreferenceRule(
  ruleId: string,
  payload: PreferenceRuleUpdateRequest,
): Promise<PreferenceRuleDTO> {
  return requestJson<PreferenceRuleDTO>(
    `/api/preference-rules/${encodeURIComponent(ruleId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
}

export async function deletePreferenceRule(ruleId: string): Promise<void> {
  await requestJson<{ deleted: boolean; rule_id: string }>(
    `/api/preference-rules/${encodeURIComponent(ruleId)}`,
    {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    },
  );
}

export async function distillPreferenceRules(
  payload: Partial<PreferenceDistillRequest> = {},
): Promise<PreferenceDistillResponse> {
  return requestJson<PreferenceDistillResponse>("/api/preference-rules/distill", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function fetchTelegramStatus(
  signal?: AbortSignal,
): Promise<TelegramStatusDTO> {
  return requestJson<TelegramStatusDTO>("/api/telegram/status", {
    method: "GET",
    signal,
  });
}

export async function updateTelegramSettings(
  enabled: boolean,
): Promise<TelegramStatusDTO> {
  return requestJson<TelegramStatusDTO>("/api/telegram/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
}

export async function sendTelegramTest(): Promise<TelegramTestResponse> {
  return requestJson<TelegramTestResponse>("/api/telegram/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
}

export async function fetchTemplates(
  signal?: AbortSignal,
): Promise<TemplateListResponse> {
  return requestJson<TemplateListResponse>("/api/templates", {
    method: "GET",
    signal,
  });
}

export async function installTemplateSkill(
  templateId: string,
  scopeRadarId: string | null = null,
): Promise<SkillDTO> {
  return requestJson<SkillDTO>(
    `/api/templates/${encodeURIComponent(templateId)}/install-skill`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scope_radar_id: scopeRadarId }),
    },
  );
}
