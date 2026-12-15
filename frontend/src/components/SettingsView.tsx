import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";

import type { components } from "../api/generated";
import {
  createSecret,
  deleteSecret,
  fetchModelConfigs,
  fetchSecrets,
  fetchWorkspaceUsage,
  updateRoleModelConfig,
  updateSecret,
  type ModelConfigsListResponse,
  type ModelTargetDTO,
  type RoleName,
  type SecretKind,
  type SecretMetadataDTO,
  type WorkspaceUsageResponse,
} from "../api/settingsClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { formatSettingsErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  BellIcon,
  CheckCircleIcon,
  FileTextIcon,
  KeyIcon,
  PlugIcon,
  PlusIcon,
  ShieldCheckIcon,
  SlidersIcon,
} from "./Icons";
import { LanguageSetting } from "./LanguageSetting";
import { McpServersTab } from "./McpServersTab";
import { PreferencesTab } from "./PreferencesTab";
import { SkillsTab } from "./SkillsTab";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

type SettingsTab = "secrets" | "models" | "mcp" | "skills" | "preferences";

const SETTINGS_TAB_ORDER: readonly SettingsTab[] = [
  "secrets",
  "models",
  "mcp",
  "skills",
  "preferences",
];

export interface SettingsViewProps {
  readonly radars?: readonly RadarSummaryDTO[];
  readonly now?: Date;
  readonly onLocaleChange?: (next: Locale) => void;
}

const ROLE_ORDER: readonly RoleName[] = [
  "explorer",
  "canary",
  "repairer",
  "analyst",
];

function getRoleLabel(role: RoleName, locale: Locale): string {
  switch (role) {
    case "explorer":
      return locale === "en" ? "Discovery" : "Keşif";
    case "canary":
      return locale === "en" ? "Verification" : "Doğrulama";
    case "repairer":
      return locale === "en" ? "Auto-repair" : "Otomatik onarım";
    case "analyst":
      return locale === "en" ? "Summaries" : "Özetleme";
  }
}

function getSecretKindLabel(kind: SecretKind, locale: Locale): string {
  switch (kind) {
    case "cookie":
      return locale === "en" ? "Cookie" : "Çerez (Cookie)";
    case "mcp_token":
      return locale === "en" ? "MCP Token" : "MCP Belirteci";
    case "header":
      return locale === "en" ? "HTTP Header" : "HTTP Başlığı";
  }
}

function parseDomainsInput(raw: string): string[] {
  return raw
    .split(/[,\s]+/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

export function SettingsView({ radars = [], now, onLocaleChange }: SettingsViewProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const headingId = useId();
  const secretNameId = useId();
  const secretKindId = useId();
  const secretDomainsId = useId();
  const secretValueId = useId();
  const roleSelectId = useId();
  const tabSecretsRef = useRef<HTMLButtonElement | null>(null);
  const tabModelsRef = useRef<HTMLButtonElement | null>(null);
  const tabMcpRef = useRef<HTMLButtonElement | null>(null);
  const tabSkillsRef = useRef<HTMLButtonElement | null>(null);
  const tabPreferencesRef = useRef<HTMLButtonElement | null>(null);

  const [activeTab, setActiveTab] = useState<SettingsTab>("secrets");

  // Secrets state
  const [secrets, setSecrets] = useState<readonly SecretMetadataDTO[]>([]);
  const [secretsLoading, setSecretsLoading] = useState(false);
  const [secretsError, setSecretsError] = useState<string | null>(null);
  const [secretsNotice, setSecretsNotice] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState<SecretKind>("header");
  const [newDomains, setNewDomains] = useState("");
  const [newValue, setNewValue] = useState("");
  const [creatingSecret, setCreatingSecret] = useState(false);

  // Rotate secret inline form
  const [rotatingName, setRotatingName] = useState<string | null>(null);
  const [rotateKind, setRotateKind] = useState<SecretKind>("header");
  const [rotateDomains, setRotateDomains] = useState("");
  const [rotateValue, setRotateValue] = useState("");
  const [savingRotate, setSavingRotate] = useState(false);

  // Delete secret two-step confirm
  const [confirmDeleteName, setConfirmDeleteName] = useState<string | null>(
    null,
  );
  const [deletingName, setDeletingName] = useState<string | null>(null);

  // Models & Workspace usage state
  const [modelConfigs, setModelConfigs] =
    useState<ModelConfigsListResponse | null>(null);
  const [workspaceUsage, setWorkspaceUsage] =
    useState<WorkspaceUsageResponse | null>(null);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [modelsNotice, setModelsNotice] = useState<string | null>(null);
  const [selectedRole, setSelectedRole] = useState<RoleName>("explorer");
  const selectedRoleRef = useRef<RoleName>(selectedRole);
  selectedRoleRef.current = selectedRole;
  const [draftTargets, setDraftTargets] = useState<ModelTargetDTO[]>([]);
  const [savingModels, setSavingModels] = useState(false);

  const loadSecrets = useCallback((signal?: AbortSignal): void => {
    setSecretsLoading(true);
    setSecretsError(null);
    void fetchSecrets(signal)
      .then((res) => {
        if (!signal?.aborted) {
          setSecrets(res.items);
          setSecretsLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(
          formatSettingsErrorMessage(status, msg, localeRef.current),
        );
        setSecretsLoading(false);
      });
  }, []);

  const loadModelsAndUsage = useCallback((signal?: AbortSignal): void => {
    setModelsLoading(true);
    setModelsError(null);
    void Promise.all([
      fetchModelConfigs(signal),
      fetchWorkspaceUsage(signal),
    ])
      .then(([cfg, usage]) => {
        if (signal?.aborted) {
          return;
        }
        setModelConfigs(cfg);
        setWorkspaceUsage(usage);
        const roleEntry = cfg.roles.find(
          (r) => r.role === selectedRoleRef.current,
        );
        setDraftTargets(
          roleEntry ? roleEntry.targets.map((t) => ({ ...t })) : [],
        );
        setModelsLoading(false);
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setModelsError(
          formatSettingsErrorMessage(status, msg, localeRef.current),
        );
        setModelsLoading(false);
      });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadSecrets(controller.signal);
    loadModelsAndUsage(controller.signal);
    return () => controller.abort();
  }, [loadSecrets, loadModelsAndUsage]);

  // Clear transient notices on live locale change (Public+i18n m2)
  useEffect(() => {
    setSecretsNotice(null);
    setModelsNotice(null);
  }, [locale]);

  const handleSelectRole = (nextRole: RoleName): void => {
    setSelectedRole(nextRole);
    setModelsError(null);
    setModelsNotice(null);
    const roleEntry = modelConfigs?.roles.find((r) => r.role === nextRole);
    setDraftTargets(roleEntry ? roleEntry.targets.map((t) => ({ ...t })) : []);
  };

  const handleCreateSecret = (event: FormEvent): void => {
    event.preventDefault();
    const trimmedName = newName.trim();
    const domains = parseDomainsInput(newDomains);
    const secretVal = newValue;
    // Always clear plaintext password input immediately on submit
    setNewValue("");
    if (
      trimmedName.length === 0 ||
      domains.length === 0 ||
      secretVal.length === 0
    ) {
      setSecretsError(
        tx(
          "Ad, en az bir alan adı ve gizli değer zorunludur.",
          "Name, at least one allowed domain, and a secret value are required.",
        ),
      );
      return;
    }
    setCreatingSecret(true);
    setSecretsError(null);
    setSecretsNotice(null);
    void createSecret({
      name: trimmedName,
      kind: newKind,
      allowed_domains: domains,
      value: secretVal,
    })
      .then((created) => {
        setNewName("");
        setNewDomains("");
        setCreatingSecret(false);
        setSecretsNotice(
          tx(
            `"${created.name}" şifreli olarak kaydedildi.`,
            `Saved encrypted secret "${created.name}".`,
          ),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setCreatingSecret(false);
      });
  };

  const handleStartRotate = (item: SecretMetadataDTO): void => {
    setRotatingName(item.name);
    setRotateKind(item.kind);
    setRotateDomains(item.allowed_domains.join(", "));
    setRotateValue("");
    setConfirmDeleteName(null);
    setSecretsError(null);
    setSecretsNotice(null);
  };

  const handleSaveRotate = (name: string): void => {
    const domains = parseDomainsInput(rotateDomains);
    const nextVal = rotateValue;
    setRotateValue("");
    if (domains.length === 0 && nextVal.length === 0) {
      setSecretsError(
        tx(
          "Güncellemek için yeni bir değer veya alan adı girin.",
          "Provide a new value or allowed domains to update.",
        ),
      );
      return;
    }
    setSavingRotate(true);
    setSecretsError(null);
    setSecretsNotice(null);
    void updateSecret(name, {
      kind: rotateKind,
      allowed_domains: domains.length > 0 ? domains : undefined,
      value: nextVal.length > 0 ? nextVal : undefined,
    })
      .then(() => {
        setRotatingName(null);
        setSavingRotate(false);
        setSecretsNotice(
          tx(
            `"${name}" güncellendi.`,
            `Updated secret "${name}".`,
          ),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setSavingRotate(false);
      });
  };

  const handleDeleteSecret = (name: string): void => {
    setDeletingName(name);
    setSecretsError(null);
    setSecretsNotice(null);
    void deleteSecret(name)
      .then(() => {
        setConfirmDeleteName(null);
        setDeletingName(null);
        setSecretsNotice(
          tx(`"${name}" silindi.`, `Deleted secret "${name}".`),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setDeletingName(null);
      });
  };

  const handleUpdateTargetField = <K extends keyof ModelTargetDTO>(
    index: number,
    key: K,
    value: ModelTargetDTO[K],
  ): void => {
    setDraftTargets((prev) =>
      prev.map((item, i) => (i === index ? { ...item, [key]: value } : item)),
    );
  };

  const handleAddTarget = (): void => {
    const nextPriority =
      draftTargets.length > 0
        ? Math.max(...draftTargets.map((t) => t.priority)) + 1
        : 1;
    setDraftTargets((prev) => [
      ...prev,
      {
        target_name: `${selectedRole}-${nextPriority}`,
        priority: nextPriority,
        provider: "openrouter",
        model: "",
        base_url: null,
        extra_body: {},
        supports_structured_output: true,
        response_format_mode: "json_object",
        timeout_s: 30,
        max_tokens: 4096,
        enabled: true,
      },
    ]);
  };

  const handleRemoveTarget = (index: number): void => {
    setDraftTargets((prev) => prev.filter((_, i) => i !== index));
  };

  const handleSaveModels = (): void => {
    setSavingModels(true);
    setModelsError(null);
    setModelsNotice(null);

    // Preserve extra_body, supports_structured_output, response_format_mode verbatim (C1)
    const sanitizedTargets: ModelTargetDTO[] = draftTargets.map((t, idx) => ({
      ...t,
      target_name: t.target_name.trim() || `${selectedRole}-${idx + 1}`,
      model: t.model.trim(),
      base_url:
        typeof t.base_url === "string" && t.base_url.trim().length > 0
          ? t.base_url.trim()
          : null,
    }));

    void updateRoleModelConfig(selectedRole, { targets: sanitizedTargets })
      .then((res) => {
        setSavingModels(false);
        setDraftTargets(res.targets.map((t) => ({ ...t })));
        setModelConfigs((prev) =>
          prev === null
            ? prev
            : {
                ...prev,
                roles: prev.roles.map((r) =>
                  r.role === res.role
                    ? { ...r, source: res.source, targets: res.targets }
                    : r,
                ),
              },
        );
        setModelsNotice(
          res.reloaded
            ? tx(
                `${getRoleLabel(selectedRole, locale)} model sırası kaydedildi ve hemen etkinleştirildi.`,
                `Saved ${getRoleLabel(selectedRole, locale)} model chain and hot-reloaded.`,
              )
            : tx(
                `${getRoleLabel(selectedRole, locale)} model sırası kaydedildi. Dil modeli başlangıçta kapalı olduğu için değişikliklerin etkinleşmesi için sunucuyu yeniden başlatın.`,
                `Saved ${getRoleLabel(selectedRole, locale)} model chain. Restart the server to activate because LLM started disabled.`,
              ),
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setModelsError(formatSettingsErrorMessage(status, msg, locale));
        setSavingModels(false);
      });
  };

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>): void => {
    if (
      event.key === "ArrowRight" ||
      event.key === "ArrowLeft" ||
      event.key === "Home" ||
      event.key === "End"
    ) {
      event.preventDefault();
      const currentIdx = SETTINGS_TAB_ORDER.indexOf(activeTab);
      const next: SettingsTab =
        event.key === "Home"
          ? SETTINGS_TAB_ORDER[0]!
          : event.key === "End"
            ? SETTINGS_TAB_ORDER[SETTINGS_TAB_ORDER.length - 1]!
            : event.key === "ArrowRight"
              ? SETTINGS_TAB_ORDER[(currentIdx + 1) % SETTINGS_TAB_ORDER.length]!
              : SETTINGS_TAB_ORDER[
                  (currentIdx - 1 + SETTINGS_TAB_ORDER.length) %
                    SETTINGS_TAB_ORDER.length
                ]!;
      setActiveTab(next);
      const refMap: Record<SettingsTab, RefObject<HTMLButtonElement | null>> = {
        secrets: tabSecretsRef,
        models: tabModelsRef,
        mcp: tabMcpRef,
        skills: tabSkillsRef,
        preferences: tabPreferencesRef,
      };
      refMap[next].current?.focus();
    }
  };

  return (
    <section
      className="settings-view"
      aria-labelledby={headingId}
      data-settings-view="true"
    >
      <header className="page-head">
        <div className="grow">
          <h1 id={headingId}>{tx("Ayarlar", "Settings")}</h1>
          <p className="settings-subtitle">
            {tx(
              "Şifreli kimlik bilgileri, model sırası, MCP sunucuları, yetenekler, tercihler ve Telegram bildirimleri.",
              "Encrypted credentials, model failover order, MCP servers, skills, preferences, and Telegram alerts.",
            )}
          </p>
        </div>
      </header>

      <LanguageSetting onLocaleChange={onLocaleChange} />

      <div
        className="tabs tabs--settings"
        role="tablist"
        aria-label={tx("Ayar sekmeleri", "Settings tabs")}
      >
        <button
          ref={tabSecretsRef}
          id="settings-tab-secrets"
          type="button"
          role="tab"
          className="tab"
          aria-selected={activeTab === "secrets"}
          aria-controls="settings-panel-secrets"
          tabIndex={activeTab === "secrets" ? 0 : -1}
          onClick={() => setActiveTab("secrets")}
          onKeyDown={handleTabKeyDown}
        >
          <KeyIcon />
          <span>{tx("Gizli Anahtarlar", "Secrets")}</span>
        </button>

        <button
          ref={tabModelsRef}
          id="settings-tab-models"
          type="button"
          role="tab"
          className="tab"
          aria-selected={activeTab === "models"}
          aria-controls="settings-panel-models"
          tabIndex={activeTab === "models" ? 0 : -1}
          onClick={() => setActiveTab("models")}
          onKeyDown={handleTabKeyDown}
        >
          <SlidersIcon />
          <span>{tx("Modeller", "Models")}</span>
        </button>

        <button
          ref={tabMcpRef}
          id="settings-tab-mcp"
          type="button"
          role="tab"
          className="tab"
          aria-selected={activeTab === "mcp"}
          aria-controls="settings-panel-mcp"
          tabIndex={activeTab === "mcp" ? 0 : -1}
          onClick={() => setActiveTab("mcp")}
          onKeyDown={handleTabKeyDown}
        >
          <PlugIcon />
          <span>{tx("MCP Sunucuları", "MCP Servers")}</span>
        </button>

        <button
          ref={tabSkillsRef}
          id="settings-tab-skills"
          type="button"
          role="tab"
          className="tab"
          aria-selected={activeTab === "skills"}
          aria-controls="settings-panel-skills"
          tabIndex={activeTab === "skills" ? 0 : -1}
          onClick={() => setActiveTab("skills")}
          onKeyDown={handleTabKeyDown}
        >
          <FileTextIcon />
          <span>{tx("Yetenekler", "Skills")}</span>
        </button>

        <button
          ref={tabPreferencesRef}
          id="settings-tab-preferences"
          type="button"
          role="tab"
          className="tab"
          aria-selected={activeTab === "preferences"}
          aria-controls="settings-panel-preferences"
          tabIndex={activeTab === "preferences" ? 0 : -1}
          onClick={() => setActiveTab("preferences")}
          onKeyDown={handleTabKeyDown}
        >
          <BellIcon />
          <span>{tx("Tercihler", "Preferences")}</span>
        </button>
      </div>

      <div
        id="settings-panel-secrets"
        role="tabpanel"
        aria-labelledby="settings-tab-secrets"
        tabIndex={activeTab === "secrets" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "secrets"}
      >
        {activeTab === "secrets" ? (
          <div className="settings-stack" data-settings-panel="secrets">
            <div className="xray-notice-bar" data-write-only-banner="true">
              <ShieldCheckIcon />
              <span>
                {tx(
                  "Değerler yerel olarak şifreli saklanır ve bir daha gösterilmez.",
                  "Values are encrypted at rest locally and never shown again.",
                )}
              </span>
            </div>

            {secretsError !== null ? (
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-settings-error="secrets"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{secretsError}</p>
                </div>
              </div>
            ) : null}

            {secretsNotice !== null ? (
              <div
                className="state-banner state-banner--ok"
                role="status"
                aria-live="polite"
                data-settings-notice="secrets"
              >
                <CheckCircleIcon />
                <div className="state-banner-body">
                  <p>{secretsNotice}</p>
                </div>
              </div>
            ) : null}

            <form
              className="xray-card settings-form"
              onSubmit={handleCreateSecret}
              data-secret-create-form="true"
            >
              <header className="xray-card-head">
                <h2>{tx("Yeni gizli anahtar", "Add secret")}</h2>
              </header>

              <div className="xray-field-grid">
                <div className="xray-field">
                  <label htmlFor={secretNameId}>
                    {tx("Anahtar adı", "Secret name")}
                  </label>
                  <input
                    id={secretNameId}
                    type="text"
                    className="xray-input"
                    placeholder="portal_token"
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    required
                  />
                </div>

                <div className="xray-field">
                  <label htmlFor={secretKindId}>{tx("Tür", "Kind")}</label>
                  <select
                    id={secretKindId}
                    className="xray-select"
                    value={newKind}
                    onChange={(e) => setNewKind(e.target.value as SecretKind)}
                  >
                    <option value="header">
                      {getSecretKindLabel("header", locale)}
                    </option>
                    <option value="cookie">
                      {getSecretKindLabel("cookie", locale)}
                    </option>
                    <option value="mcp_token">
                      {getSecretKindLabel("mcp_token", locale)}
                    </option>
                  </select>
                </div>

                <div className="xray-field">
                  <label htmlFor={secretDomainsId}>
                    {tx(
                      "İzin verilen alan adları (virgülle)",
                      "Allowed domains (comma-separated)",
                    )}
                  </label>
                  <input
                    id={secretDomainsId}
                    type="text"
                    className="xray-input"
                    placeholder="example.org, portal.example.org"
                    value={newDomains}
                    onChange={(e) => setNewDomains(e.target.value)}
                    required
                  />
                </div>

                <div className="xray-field">
                  <label htmlFor={secretValueId}>
                    {tx("Değer", "Secret value")}
                  </label>
                  <input
                    id={secretValueId}
                    type="password"
                    autoComplete="new-password"
                    className="xray-input"
                    value={newValue}
                    onChange={(e) => setNewValue(e.target.value)}
                    required
                  />
                </div>
              </div>

              <div className="xray-editor-actions">
                <button
                  type="submit"
                  className="btn primary"
                  disabled={creatingSecret}
                  aria-busy={creatingSecret}
                  data-action="create-secret"
                >
                  <PlusIcon />
                  <span>{tx("Gizli anahtar ekle", "Save secret")}</span>
                </button>
              </div>
            </form>

            <section
              className="xray-card"
              aria-label={tx("Kayıtlı gizli anahtarlar", "Saved secrets")}
            >
              <header className="xray-card-head">
                <h2>{tx("Kayıtlı anahtarlar", "Saved secrets")}</h2>
                <span className="xray-card-meta num">
                  {formatCount(secrets.length, locale)}
                </span>
              </header>

              {secretsLoading && secrets.length === 0 ? (
                <p className="xray-empty">
                  {tx("Yükleniyor…", "Loading…")}
                </p>
              ) : secrets.length === 0 ? (
                <p className="xray-empty">
                  {tx(
                    "Henüz kayıtlı gizli anahtar yok.",
                    "No secrets saved yet.",
                  )}
                </p>
              ) : (
                <ul className="settings-secret-list" data-secrets-list="true">
                  {secrets.map((item) => {
                    const isRotating = rotatingName === item.name;
                    const isConfirmDelete = confirmDeleteName === item.name;
                    return (
                      <li
                        key={item.secret_id}
                        className="settings-secret-item"
                        data-secret-name={item.name}
                      >
                        <div className="xray-spec-item-top">
                          <div className="xray-spec-item-badges">
                            <strong>{item.name}</strong>
                            <span className="xray-chip">
                              {getSecretKindLabel(item.kind, locale)}
                            </span>
                            <span className="xray-chip num">
                              {tx(
                                `${formatCount(item.referenced_by_source_ids?.length ?? 0, locale)} kaynak`,
                                `${formatCount(item.referenced_by_source_ids?.length ?? 0, locale)} ${(item.referenced_by_source_ids?.length ?? 0) === 1 ? "source" : "sources"}`,
                              )}
                            </span>
                            {(item.referenced_by_mcp_server_ids?.length ?? 0) >
                            0 ? (
                              <span
                                className="xray-chip num"
                                data-secret-mcp-refs={item.name}
                              >
                                {tx(
                                  `${formatCount(item.referenced_by_mcp_server_ids?.length ?? 0, locale)} MCP`,
                                  `${formatCount(item.referenced_by_mcp_server_ids?.length ?? 0, locale)} MCP`,
                                )}
                              </span>
                            ) : null}
                          </div>
                          <time
                            className="xray-time num"
                            dateTime={item.updated_at}
                          >
                            {formatTimestampTr(item.updated_at, now, locale)}
                          </time>
                        </div>

                        <p className="xray-helper-text">
                          {tx("Alan adları:", "Allowed domains:")}{" "}
                          <code>{item.allowed_domains.join(", ")}</code>
                        </p>

                        <div className="xray-spec-actions">
                          <button
                            type="button"
                            className="btn quiet"
                            data-rotate-secret={item.name}
                            onClick={() => handleStartRotate(item)}
                          >
                            {tx("Değiştir", "Rotate")}
                          </button>

                          {!isConfirmDelete ? (
                            <button
                              type="button"
                              className="btn quiet"
                              data-delete-secret={item.name}
                              onClick={() => {
                                setConfirmDeleteName(item.name);
                                setRotatingName(null);
                              }}
                            >
                              {tx("Sil", "Delete")}
                            </button>
                          ) : null}
                        </div>

                        {isRotating ? (
                          <div
                            className="xray-inline-confirm"
                            data-rotate-form={item.name}
                          >
                            <div className="xray-field-grid">
                              <div className="xray-field">
                                <label htmlFor={`rotate-val-${item.secret_id}`}>
                                  {tx("Yeni değer (isteğe bağlı)", "New value (optional)")}
                                </label>
                                <input
                                  id={`rotate-val-${item.secret_id}`}
                                  type="password"
                                  autoComplete="new-password"
                                  className="xray-input"
                                  value={rotateValue}
                                  onChange={(e) =>
                                    setRotateValue(e.target.value)
                                  }
                                />
                              </div>
                              <div className="xray-field">
                                <label htmlFor={`rotate-dom-${item.secret_id}`}>
                                  {tx("İzin verilen alan adları", "Allowed domains")}
                                </label>
                                <input
                                  id={`rotate-dom-${item.secret_id}`}
                                  type="text"
                                  className="xray-input"
                                  value={rotateDomains}
                                  onChange={(e) =>
                                    setRotateDomains(e.target.value)
                                  }
                                />
                              </div>
                            </div>
                            <div className="xray-inline-confirm-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={savingRotate}
                                onClick={() => handleSaveRotate(item.name)}
                              >
                                {tx("Güncelle", "Update")}
                              </button>
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={savingRotate}
                                onClick={() => setRotatingName(null)}
                              >
                                {tx("Vazgeç", "Cancel")}
                              </button>
                            </div>
                          </div>
                        ) : null}

                        {isConfirmDelete ? (
                          <div
                            className="xray-inline-confirm"
                            data-delete-confirm={item.name}
                          >
                            <p>
                              {tx(
                                `"${item.name}" kalıcı olarak silinsin mi?`,
                                `Permanently delete "${item.name}"?`,
                              )}
                            </p>
                            <div className="xray-inline-confirm-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={deletingName === item.name}
                                data-confirm-delete-secret={item.name}
                                onClick={() => handleDeleteSecret(item.name)}
                              >
                                {tx("Silmeyi onayla", "Confirm delete")}
                              </button>
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={deletingName === item.name}
                                onClick={() => setConfirmDeleteName(null)}
                              >
                                {tx("Vazgeç", "Cancel")}
                              </button>
                            </div>
                          </div>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </div>
        ) : null}
      </div>

      <div
        id="settings-panel-models"
        role="tabpanel"
        aria-labelledby="settings-tab-models"
        tabIndex={activeTab === "models" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "models"}
      >
        {activeTab === "models" ? (
          <div className="settings-stack" data-settings-panel="models">
            {modelConfigs !== null ? (
              <div
                className="xray-notice-bar"
                data-billing-guard={
                  modelConfigs.paid_models_allowed ? "paid-allowed" : "free-only"
                }
              >
                {modelConfigs.paid_models_allowed ? (
                  <AlertTriangleIcon />
                ) : (
                  <ShieldCheckIcon />
                )}
                <span>
                  {modelConfigs.paid_models_allowed
                    ? tx(
                        "Ücretli modeller etkinleştirildi — model maliyetlerini takip edin.",
                        "Paid models are enabled — monitor your provider usage.",
                      )
                    : tx(
                        "Ücretsiz model koruması etkin: yalnızca ':free' modelleri kabul edilir.",
                        "Free-model guard active: only ':free' models are permitted.",
                      )}
                </span>
              </div>
            ) : null}

            {workspaceUsage !== null ? (
              <section
                className="xray-card"
                aria-label={tx("Çalışma alanı kullanımı", "Workspace usage")}
                data-workspace-usage="true"
              >
                <header className="xray-card-head">
                  <h2>{tx("Çalışma alanı token kullanımı", "Workspace token usage")}</h2>
                </header>
                <div className="xray-kpi-row">
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Son 7 gün", "Last 7 days")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {formatCount(workspaceUsage.total_tokens_7d, locale)}{" "}
                      {tx("token", "tokens")}
                    </strong>
                  </div>
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Son 30 gün", "Last 30 days")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {formatCount(workspaceUsage.total_tokens_30d, locale)}{" "}
                      {tx("token", "tokens")}
                    </strong>
                  </div>
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("$0 otomatik oran (30g)", "$0 steady-state ratio (30d)")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {locale === "en"
                        ? `${Math.round(workspaceUsage.steady_state_zero_cost_ratio * 100)}%`
                        : `%${Math.round(workspaceUsage.steady_state_zero_cost_ratio * 100)}`}
                    </strong>
                  </div>
                </div>
              </section>
            ) : null}

            {modelsError !== null ? (
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-settings-error="models"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{modelsError}</p>
                </div>
              </div>
            ) : null}

            {modelsNotice !== null ? (
              <div
                className="state-banner state-banner--ok"
                role="status"
                aria-live="polite"
                data-settings-notice="models"
              >
                <CheckCircleIcon />
                <div className="state-banner-body">
                  <p>{modelsNotice}</p>
                </div>
              </div>
            ) : null}

            <section
              className="xray-card"
              aria-label={tx("Rol model yapılandırması", "Role model configuration")}
            >
              <header className="xray-card-head">
                <h2>{tx("Rol yedekleme zinciri", "Role failover chain")}</h2>
                <div className="settings-role-picker">
                  <label htmlFor={roleSelectId} className="sr-only">
                    {tx("Rol seçin", "Select role")}
                  </label>
                  <select
                    id={roleSelectId}
                    className="xray-select"
                    value={selectedRole}
                    onChange={(e) =>
                      handleSelectRole(e.target.value as RoleName)
                    }
                  >
                    {ROLE_ORDER.map((role) => (
                      <option key={role} value={role}>
                        {getRoleLabel(role, locale)}
                      </option>
                    ))}
                  </select>
                </div>
              </header>

              {modelsLoading && modelConfigs === null ? (
                <p className="xray-empty">
                  {tx("Model yapılandırması yükleniyor…", "Loading model configs…")}
                </p>
              ) : (
                <div className="settings-targets-list">
                  {draftTargets.map((target, index) => (
                    <div
                      key={`${selectedRole}-${index}`}
                      className="settings-target-card"
                      data-model-target={index}
                    >
                      <div className="xray-field-grid">
                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-name`}>
                            {tx("Hedef adı", "Target name")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-name`}
                            type="text"
                            className="xray-input"
                            value={target.target_name}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "target_name",
                                e.target.value,
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-prio`}>
                            {tx("Öncelik", "Priority")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-prio`}
                            type="number"
                            min={1}
                            max={1000}
                            className="xray-input num"
                            value={target.priority}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "priority",
                                Math.max(
                                  1,
                                  Number.parseInt(e.target.value, 10) || 1,
                                ),
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-prov`}>
                            {tx("Sağlayıcı", "Provider")}
                          </label>
                          <select
                            id={`mt-${selectedRole}-${index}-prov`}
                            className="xray-select"
                            value={target.provider}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "provider",
                                e.target.value as ModelTargetDTO["provider"],
                              )
                            }
                          >
                            <option value="openrouter">openrouter</option>
                            <option value="openai_compat">openai_compat</option>
                          </select>
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-model`}>
                            {tx("Model kimliği", "Model ID")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-model`}
                            type="text"
                            className="xray-input"
                            value={target.model}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "model",
                                e.target.value,
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-url`}>
                            {tx(
                              "Uç nokta (isteğe bağlı base_url)",
                              "Endpoint (optional base_url)",
                            )}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-url`}
                            type="url"
                            className="xray-input"
                            placeholder={tx(
                              "Varsayılan sağlayıcı uç noktası",
                              "Default provider endpoint",
                            )}
                            value={target.base_url ?? ""}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "base_url",
                                e.target.value.trim().length > 0
                                  ? e.target.value
                                  : null,
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-timeout`}>
                            {tx("Zaman aşımı (sn)", "Timeout (s)")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-timeout`}
                            type="number"
                            min={1}
                            max={300}
                            className="xray-input num"
                            value={target.timeout_s ?? 30}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "timeout_s",
                                Math.max(
                                  1,
                                  Number.parseFloat(e.target.value) || 30,
                                ),
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-maxtok`}>
                            {tx("Maks. token", "Max tokens")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-maxtok`}
                            type="number"
                            min={64}
                            max={65536}
                            className="xray-input num"
                            value={target.max_tokens ?? 4096}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "max_tokens",
                                Math.max(
                                  64,
                                  Number.parseInt(e.target.value, 10) || 4096,
                                ),
                              )
                            }
                          />
                        </div>

                        <div className="xray-field xray-field--checkbox">
                          <label className="xray-checkbox-label">
                            <input
                              type="checkbox"
                              checked={target.enabled ?? true}
                              onChange={(e) =>
                                handleUpdateTargetField(
                                  index,
                                  "enabled",
                                  e.target.checked,
                                )
                              }
                            />
                            <span>{tx("Etkin", "Enabled")}</span>
                          </label>
                        </div>
                      </div>

                      {draftTargets.length > 1 ? (
                        <div className="xray-spec-actions">
                          <button
                            type="button"
                            className="btn quiet"
                            onClick={() => handleRemoveTarget(index)}
                          >
                            {tx("Hedefi kaldır", "Remove target")}
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ))}

                  <div className="xray-editor-actions">
                    <button
                      type="button"
                      className="btn quiet"
                      onClick={handleAddTarget}
                    >
                      <PlusIcon />
                      <span>{tx("Yedek model ekle", "Add failover target")}</span>
                    </button>

                    <button
                      type="button"
                      className="btn primary"
                      disabled={savingModels || draftTargets.length === 0}
                      aria-busy={savingModels}
                      data-action="save-model-configs"
                      onClick={handleSaveModels}
                    >
                      <CheckCircleIcon />
                      <span>{tx("Değişiklikleri kaydet", "Save changes")}</span>
                    </button>
                  </div>
                </div>
              )}
            </section>
          </div>
        ) : null}
      </div>

      <div
        id="settings-panel-mcp"
        role="tabpanel"
        aria-labelledby="settings-tab-mcp"
        tabIndex={activeTab === "mcp" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "mcp"}
      >
        {activeTab === "mcp" ? (
          <McpServersTab
            secrets={secrets}
            onSecretsMutated={loadSecrets}
            now={now}
          />
        ) : null}
      </div>

      <div
        id="settings-panel-skills"
        role="tabpanel"
        aria-labelledby="settings-tab-skills"
        tabIndex={activeTab === "skills" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "skills"}
      >
        {activeTab === "skills" ? (
          <SkillsTab radars={radars} now={now} />
        ) : null}
      </div>

      <div
        id="settings-panel-preferences"
        role="tabpanel"
        aria-labelledby="settings-tab-preferences"
        tabIndex={activeTab === "preferences" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "preferences"}
      >
        {activeTab === "preferences" ? (
          <PreferencesTab radars={radars} now={now} />
        ) : null}
      </div>
    </section>
  );
}
