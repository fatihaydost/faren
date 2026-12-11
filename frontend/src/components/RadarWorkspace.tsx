import {
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import {
  ApiError,
  type FeedbackCreateRequest,
  type FeedbackDTO,
  type RadarCreateInput,
  type RadarDetailDTO,
  type RadarUpdateRequest,
  type SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  formatScheduleInterval,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
} from "../lib/recordView";
import { BriefCard } from "./BriefCard";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  PauseIcon,
  PlayIcon,
  RadarIcon,
  RefreshIcon,
  ShieldCheckIcon,
} from "./Icons";

export interface RadarCreateModeProps {
  readonly mode: "create";
  readonly sources: readonly SourceSummaryDTO[];
  readonly isMutating?: boolean;
  readonly error?: string | null;
  readonly onCreate: (payload: RadarCreateInput) => void | Promise<unknown>;
  readonly onCancel: () => void;
}

export interface RadarDetailModeProps {
  readonly mode: "detail";
  readonly radar: RadarDetailDTO;
  readonly allSources: readonly SourceSummaryDTO[];
  readonly isBatchRunning?: boolean;
  readonly isMutating?: boolean;
  readonly notice?: string | null;
  readonly error?: string | null;
  readonly feedbackByKey?: Readonly<Record<string, FeedbackDTO>>;
  readonly feedbackBusy?: boolean;
  readonly onTriggerRun: (radarId: string) => void | Promise<unknown>;
  readonly onUpdate: (
    radarId: string,
    payload: RadarUpdateRequest,
  ) => void | Promise<unknown>;
  readonly onDelete: (radarId: string) => void | Promise<unknown>;
  readonly onSelectSource: (sourceId: string) => void;
  readonly onSubmitFeedback?: (
    body: FeedbackCreateRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteFeedback?: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
  readonly onDismissNotice?: () => void;
  readonly now?: Date;
}

export type RadarWorkspaceProps = RadarCreateModeProps | RadarDetailModeProps;

const MAX_RADAR_NAME_LENGTH = 120;
const MAX_RADAR_DESCRIPTION_LENGTH = 500;
const MAX_ERROR_MESSAGE_LENGTH = 240;

const TR_INT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

function sanitizeSingleLine(
  message: string | null | undefined,
): string | null {
  if (typeof message !== "string") {
    return null;
  }
  const normalized = message
    .replace(/[\r\n\t\u000B\u000C\u0085\u2028\u2029]+/g, " ")
    .replace(/[\u0000-\u001F\u007F-\u009F]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (normalized.length === 0) {
    return null;
  }
  const chars = Array.from(normalized);
  if (chars.length <= MAX_ERROR_MESSAGE_LENGTH) {
    return normalized;
  }
  return `${chars.slice(0, MAX_ERROR_MESSAGE_LENGTH - 1).join("")}…`;
}

function extractErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    const clean = sanitizeSingleLine(error.detail);
    if (clean !== null) {
      return clean;
    }
  }
  if (error instanceof Error) {
    const clean = sanitizeSingleLine(error.message);
    if (clean !== null) {
      return clean;
    }
  }
  return fallback;
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function validateRadarFields(
  name: string,
  description: string,
): { readonly field: "name" | "description"; readonly message: string } | null {
  const trimmedName = name.trim();
  if (trimmedName.length === 0) {
    return { field: "name", message: "Radar adı boş bırakılamaz." };
  }
  if (Array.from(trimmedName).length > MAX_RADAR_NAME_LENGTH) {
    return {
      field: "name",
      message: `Radar adı en fazla ${MAX_RADAR_NAME_LENGTH} karakter olabilir.`,
    };
  }
  if (Array.from(description.trim()).length > MAX_RADAR_DESCRIPTION_LENGTH) {
    return {
      field: "description",
      message: `Açıklama en fazla ${MAX_RADAR_DESCRIPTION_LENGTH} karakter olabilir.`,
    };
  }
  return null;
}

function mergeMemberOptions(
  allSources: readonly SourceSummaryDTO[],
  radarSources: readonly SourceSummaryDTO[],
): SourceSummaryDTO[] {
  const seen = new Set<string>();
  const merged: SourceSummaryDTO[] = [];

  for (const source of allSources) {
    if (!seen.has(source.source_id)) {
      seen.add(source.source_id);
      merged.push(source);
    }
  }
  for (const source of radarSources) {
    if (!seen.has(source.source_id)) {
      seen.add(source.source_id);
      merged.push(source);
    }
  }
  return merged;
}

function renderMemberHealth(source: SourceSummaryDTO): ReactNode {
  const label = getHealthLabelTr(source.health_state);

  switch (source.health_state) {
    case "healthy":
      return (
        <span className="st ok">
          <CheckCircleIcon />
          <span>{label}</span>
        </span>
      );
    case "needs_attention":
      return (
        <span className="st bad">
          <AlertOctagonIcon />
          <span>{label}</span>
        </span>
      );
    case "suspect":
    case "confirmed_drift":
    case "repairing":
    case "probation":
      return (
        <span className="st warn">
          <AlertTriangleIcon />
          <span>{label}</span>
        </span>
      );
  }
}

function RadarCreateView({
  sources,
  isMutating = false,
  error = null,
  onCreate,
  onCancel,
}: RadarCreateModeProps) {
  const headingId = useId();
  const nameInputId = useId();
  const descInputId = useId();
  const errorId = useId();
  const checkboxPrefix = useId();

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [localError, setLocalError] = useState<string | null>(null);
  const [invalidField, setInvalidField] = useState<
    "name" | "description" | null
  >(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);

  const mountedRef = useRef(true);
  const submittingRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const busy = isMutating || localSubmitting;
  const visibleError = localError ?? sanitizeSingleLine(error);

  const toggleSource = (sourceId: string): void => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(sourceId)) {
        next.delete(sourceId);
      } else {
        next.add(sourceId);
      }
      return next;
    });
  };

  const handleSubmit = async (
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> => {
    event.preventDefault();
    if (busy || submittingRef.current) {
      return;
    }

    const validation = validateRadarFields(name, description);
    if (validation !== null) {
      setInvalidField(validation.field);
      setLocalError(validation.message);
      return;
    }

    setInvalidField(null);
    setLocalError(null);
    submittingRef.current = true;
    setLocalSubmitting(true);

    const orderedIds = sources
      .filter((item) => selectedIds.has(item.source_id))
      .map((item) => item.source_id);

    try {
      await onCreate({
        name: name.trim(),
        description: description.trim(),
        source_ids: orderedIds,
      });
    } catch (err: unknown) {
      if (mountedRef.current) {
        setLocalError(extractErrorMessage(err, "Radar oluşturulamadı."));
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  return (
    <section
      className="radar-panel radar-create-panel"
      aria-labelledby={headingId}
      data-radar-mode="create"
    >
      <h1 id={headingId} className="radar-panel-title">
        Yeni radar oluştur
      </h1>
      <p className="radar-panel-lead">
        İlgili kaynakları tek bir radar altında toplayın. Bağlı kaynaklarda
        değişiklik yakalandığında ortak özet ve uyarılar burada birleşir.
      </p>

      <form
        className="radar-form"
        onSubmit={(event) => {
          void handleSubmit(event);
        }}
        noValidate
      >
        {visibleError !== null ? (
          <div
            id={errorId}
            className="state-banner state-banner--danger"
            role="alert"
            data-error="radar-create"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>{visibleError}</p>
            </div>
          </div>
        ) : null}

        <div className="radar-field">
          <label className="radar-field-label" htmlFor={nameInputId}>
            Radar adı
          </label>
          <input
            id={nameInputId}
            name="radar-name"
            type="text"
            className="radar-input"
            required
            maxLength={MAX_RADAR_NAME_LENGTH}
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              if (invalidField === "name") {
                setInvalidField(null);
                setLocalError(null);
              }
            }}
            placeholder="Örn: Yüksek Lisans Bursları"
            disabled={busy}
            autoComplete="off"
            aria-invalid={invalidField === "name" ? true : undefined}
            aria-describedby={
              invalidField === "name" && visibleError !== null
                ? errorId
                : undefined
            }
          />
        </div>

        <div className="radar-field">
          <label className="radar-field-label" htmlFor={descInputId}>
            Kısa açıklama (isteğe bağlı)
          </label>
          <textarea
            id={descInputId}
            name="radar-description"
            className="radar-textarea"
            rows={3}
            maxLength={MAX_RADAR_DESCRIPTION_LENGTH}
            value={description}
            onChange={(event) => {
              setDescription(event.target.value);
              if (invalidField === "description") {
                setInvalidField(null);
                setLocalError(null);
              }
            }}
            placeholder="Örn: Doktora burs tutarları, son başvuru uzatmaları ve yeni açılan çağrılar öncelikli olsun."
            disabled={busy}
            aria-invalid={invalidField === "description" ? true : undefined}
            aria-describedby={
              invalidField === "description" && visibleError !== null
                ? errorId
                : undefined
            }
          />
        </div>

        <fieldset className="radar-member-fieldset">
          <legend className="radar-field-label">
            Bağlı kaynaklar (isteğe bağlı)
          </legend>
          {sources.length === 0 ? (
            <p className="radar-empty-note">
              Henüz eklenmiş kaynak yok; radarı oluşturduktan sonra kaynak
              bağlayabilirsiniz.
            </p>
          ) : (
            <ul className="radar-member-checklist">
              {sources.map((source) => {
                const checkboxId = `${checkboxPrefix}-${source.source_id}`;
                return (
                  <li key={source.source_id} className="radar-member-check-row">
                    <label
                      className="radar-member-check-label"
                      htmlFor={checkboxId}
                    >
                      <input
                        id={checkboxId}
                        name="radar-source-ids"
                        type="checkbox"
                        value={source.source_id}
                        checked={selectedIds.has(source.source_id)}
                        disabled={busy}
                        onChange={() => toggleSource(source.source_id)}
                      />
                      <span>{source.name}</span>
                    </label>
                    {source.radar_id !== null &&
                    source.radar_id !== undefined ? (
                      <span className="radar-member-hint">Başka radarda</span>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          )}
        </fieldset>

        <div className="radar-form-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={busy}
            aria-busy={busy}
          >
            {busy ? <RefreshIcon className="spin" /> : <RadarIcon />}
            <span>{busy ? "Oluşturuluyor…" : "Radarı oluştur"}</span>
          </button>

          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={onCancel}
          >
            Vazgeç
          </button>
        </div>
      </form>
    </section>
  );
}

function RadarDetailView({
  radar,
  allSources,
  isBatchRunning = false,
  isMutating = false,
  notice = null,
  error = null,
  feedbackByKey,
  feedbackBusy = false,
  onTriggerRun,
  onUpdate,
  onDelete,
  onSelectSource,
  onSubmitFeedback,
  onDeleteFeedback,
  onDismissNotice,
  now,
}: RadarDetailModeProps) {
  const editNameId = useId();
  const editDescId = useId();
  const editErrorId = useId();
  const editCheckboxPrefix = useId();
  const membersHeadingId = useId();
  const briefsHeadingId = useId();

  const [isEditing, setIsEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editName, setEditName] = useState(radar.name);
  const [editDescription, setEditDescription] = useState(radar.description);
  const [editSourceIds, setEditSourceIds] = useState<ReadonlySet<string>>(
    () => new Set(radar.sources.map((item) => item.source_id)),
  );
  const [editError, setEditError] = useState<string | null>(null);
  const [editInvalidField, setEditInvalidField] = useState<
    "name" | "description" | null
  >(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);

  const mountedRef = useRef(true);
  const submittingRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const busy = isMutating || localSubmitting;
  const batchRunning = isBatchRunning || radar.batch_running;
  const isActive = radar.status === "active" && radar.enabled;
  const memberOptions = mergeMemberOptions(allSources, radar.sources);

  const sourceNamesById: Record<string, string> = {};
  for (const source of memberOptions) {
    sourceNamesById[source.source_id] = source.name;
  }

  const normalizedError = sanitizeSingleLine(error);
  const normalizedNotice = sanitizeSingleLine(notice);
  const trimmedDescription = radar.description.trim();

  const openEditMode = (): void => {
    if (isEditing) {
      setIsEditing(false);
      setEditError(null);
      setEditInvalidField(null);
      return;
    }
    setConfirmDelete(false);
    setEditName(radar.name);
    setEditDescription(radar.description);
    setEditSourceIds(new Set(radar.sources.map((item) => item.source_id)));
    setEditError(null);
    setEditInvalidField(null);
    setIsEditing(true);
  };

  const toggleEditSource = (sourceId: string): void => {
    setEditSourceIds((prev) => {
      const next = new Set(prev);
      if (next.has(sourceId)) {
        next.delete(sourceId);
      } else {
        next.add(sourceId);
      }
      return next;
    });
  };

  const handleEditSubmit = async (
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> => {
    event.preventDefault();
    if (busy || submittingRef.current || batchRunning) {
      return;
    }

    const validation = validateRadarFields(editName, editDescription);
    if (validation !== null) {
      setEditInvalidField(validation.field);
      setEditError(validation.message);
      return;
    }

    setEditInvalidField(null);
    setEditError(null);
    submittingRef.current = true;
    setLocalSubmitting(true);

    const orderedIds = memberOptions
      .filter((item) => editSourceIds.has(item.source_id))
      .map((item) => item.source_id);

    try {
      const result = await onUpdate(radar.radar_id, {
        name: editName.trim(),
        description: editDescription.trim(),
        source_ids: orderedIds,
      });
      if (mountedRef.current && result !== null) {
        setIsEditing(false);
      }
    } catch (err: unknown) {
      if (mountedRef.current) {
        setEditError(extractErrorMessage(err, "Radar güncellenemedi."));
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  const handleTogglePause = (): void => {
    if (busy || submittingRef.current || batchRunning) {
      return;
    }
    const nextStatus = isActive ? "paused" : "active";
    invokeCallbackSafely(onUpdate(radar.radar_id, { status: nextStatus }));
  };

  const handleConfirmDelete = async (): Promise<void> => {
    if (busy || submittingRef.current || batchRunning) {
      return;
    }
    submittingRef.current = true;
    setLocalSubmitting(true);
    try {
      const result = await onDelete(radar.radar_id);
      if (mountedRef.current && result !== false) {
        setConfirmDelete(false);
      }
    } catch {
      // Errors are surfaced by parent state via `error` prop.
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  return (
    <div
      className="radar-workspace"
      data-radar-mode="detail"
      data-radar-id={radar.radar_id}
      data-radar-status={isActive ? "active" : "paused"}
    >
      <header className="page-head radar-head">
        <div className="grow">
          <div className="radar-title-row">
            <h1>{radar.name}</h1>
            <span
              className={
                isActive
                  ? "radar-status radar-status--active"
                  : "radar-status radar-status--paused"
              }
            >
              {isActive ? <PlayIcon /> : <PauseIcon />}
              <span>{isActive ? "Aktif" : "Duraklatıldı"}</span>
            </span>
          </div>

          {trimmedDescription.length > 0 ? (
            <p className="radar-description">{trimmedDescription}</p>
          ) : null}

          <div className="meta">
            <span className="num">
              {TR_INT_FORMATTER.format(radar.sources.length)} kaynak
            </span>
            {radar.unread_alert_count > 0 ? (
              <>
                <span className="sep" aria-hidden="true">
                  ·
                </span>
                <span className="num">
                  {TR_INT_FORMATTER.format(radar.unread_alert_count)} okunmamış
                  uyarı
                </span>
              </>
            ) : null}
          </div>
        </div>

        <div className="radar-actions">
          <button
            type="button"
            className="btn primary"
            disabled={batchRunning || busy}
            aria-busy={batchRunning}
            onClick={() => invokeCallbackSafely(onTriggerRun(radar.radar_id))}
          >
            <RefreshIcon className={batchRunning ? "spin" : undefined} />
            <span>{batchRunning ? "Kontrol sürüyor…" : "Şimdi kontrol et"}</span>
          </button>

          <button
            type="button"
            className="btn quiet"
            disabled={batchRunning || busy}
            onClick={handleTogglePause}
          >
            {isActive ? <PauseIcon /> : <PlayIcon />}
            <span>{isActive ? "Duraklat" : "Devam et"}</span>
          </button>

          <button
            type="button"
            className="btn quiet"
            aria-expanded={isEditing}
            disabled={busy}
            onClick={openEditMode}
          >
            Düzenle
          </button>

          <button
            type="button"
            className="btn quiet radar-btn-danger"
            aria-expanded={confirmDelete}
            disabled={batchRunning || busy}
            onClick={() => {
              setIsEditing(false);
              setConfirmDelete((prev) => !prev);
            }}
          >
            Sil
          </button>
        </div>
      </header>

      {normalizedError !== null || normalizedNotice !== null ? (
        <div className="state-banners">
          {normalizedError !== null ? (
            <div
              className="state-banner state-banner--danger"
              role="alert"
              data-banner="radar-error"
            >
              <AlertOctagonIcon />
              <div className="state-banner-body">
                <p>{normalizedError}</p>
              </div>
            </div>
          ) : null}

          {normalizedNotice !== null ? (
            <div
              className="state-banner state-banner--info"
              role="status"
              aria-live="polite"
              data-banner="radar-notice"
            >
              <ClockIcon />
              <div className="state-banner-body">
                <p>{normalizedNotice}</p>
              </div>
              {onDismissNotice !== undefined ? (
                <div className="state-banner-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={onDismissNotice}
                  >
                    Kapat
                  </button>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {confirmDelete ? (
        <div
          className="radar-confirm-delete"
          role="region"
          aria-label="Radar silme onayı"
          data-confirm-delete="true"
        >
          <div className="radar-confirm-body">
            <AlertTriangleIcon />
            <p className="radar-confirm-copy">
              Bu radar ve radara bağlı özetler ile uyarılar silinir. Bağlı
              kaynaklar ve kayıtlar korunur, yalnızca bağımsız kaynak hâline
              gelir.
            </p>
          </div>

          {batchRunning ? (
            <p className="radar-edit-notice" role="status">
              Toplu kontrol sürerken radar silinemez.
            </p>
          ) : null}

          <div className="radar-form-actions">
            <button
              type="button"
              className="btn quiet radar-btn-danger"
              disabled={busy || batchRunning}
              aria-busy={localSubmitting}
              onClick={() => {
                void handleConfirmDelete();
              }}
            >
              Radarı sil
            </button>
            <button
              type="button"
              className="btn quiet"
              disabled={busy}
              onClick={() => setConfirmDelete(false)}
            >
              Vazgeç
            </button>
          </div>
        </div>
      ) : null}

      {isEditing ? (
        <section
          className="radar-edit-card"
          aria-label="Radarı düzenle"
          data-radar-editing="true"
        >
          {batchRunning ? (
            <p className="radar-edit-notice" role="status">
              Toplu kontrol sürerken radar ayarları değiştirilemez.
            </p>
          ) : null}

          <form
            className="radar-form"
            onSubmit={(event) => {
              void handleEditSubmit(event);
            }}
            noValidate
          >
            {editError !== null ? (
              <div
                id={editErrorId}
                className="state-banner state-banner--danger"
                role="alert"
                data-error="radar-edit"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{editError}</p>
                </div>
              </div>
            ) : null}

            <div className="radar-field">
              <label className="radar-field-label" htmlFor={editNameId}>
                Radar adı
              </label>
              <input
                id={editNameId}
                name="radar-edit-name"
                type="text"
                className="radar-input"
                required
                maxLength={MAX_RADAR_NAME_LENGTH}
                value={editName}
                onChange={(event) => {
                  setEditName(event.target.value);
                  if (editInvalidField === "name") {
                    setEditInvalidField(null);
                    setEditError(null);
                  }
                }}
                disabled={busy || batchRunning}
                autoComplete="off"
                aria-invalid={editInvalidField === "name" ? true : undefined}
                aria-describedby={
                  editInvalidField === "name" && editError !== null
                    ? editErrorId
                    : undefined
                }
              />
            </div>

            <div className="radar-field">
              <label className="radar-field-label" htmlFor={editDescId}>
                Kısa açıklama (isteğe bağlı)
              </label>
              <textarea
                id={editDescId}
                name="radar-edit-description"
                className="radar-textarea"
                rows={3}
                maxLength={MAX_RADAR_DESCRIPTION_LENGTH}
                value={editDescription}
                onChange={(event) => {
                  setEditDescription(event.target.value);
                  if (editInvalidField === "description") {
                    setEditInvalidField(null);
                    setEditError(null);
                  }
                }}
                disabled={busy || batchRunning}
                aria-invalid={
                  editInvalidField === "description" ? true : undefined
                }
                aria-describedby={
                  editInvalidField === "description" && editError !== null
                    ? editErrorId
                    : undefined
                }
              />
            </div>

            <fieldset className="radar-member-fieldset">
              <legend className="radar-field-label">Bağlı kaynaklar</legend>
              {memberOptions.length === 0 ? (
                <p className="radar-empty-note">Henüz eklenmiş kaynak yok.</p>
              ) : (
                <ul className="radar-member-checklist">
                  {memberOptions.map((source) => {
                    const checkboxId = `${editCheckboxPrefix}-${source.source_id}`;
                    const inOtherRadar =
                      source.radar_id !== null &&
                      source.radar_id !== undefined &&
                      source.radar_id !== radar.radar_id;

                    return (
                      <li
                        key={source.source_id}
                        className="radar-member-check-row"
                      >
                        <label
                          className="radar-member-check-label"
                          htmlFor={checkboxId}
                        >
                          <input
                            id={checkboxId}
                            name="radar-edit-source-ids"
                            type="checkbox"
                            value={source.source_id}
                            checked={editSourceIds.has(source.source_id)}
                            disabled={busy || batchRunning}
                            onChange={() => toggleEditSource(source.source_id)}
                          />
                          <span>{source.name}</span>
                        </label>
                        {inOtherRadar ? (
                          <span className="radar-member-hint">
                            Başka radarda
                          </span>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}
            </fieldset>

            <div className="radar-form-actions">
              <button
                type="submit"
                className="btn primary"
                disabled={busy || batchRunning}
                aria-busy={localSubmitting}
              >
                Kaydet
              </button>
              <button
                type="button"
                className="btn quiet"
                disabled={busy}
                onClick={() => {
                  setIsEditing(false);
                  setEditError(null);
                  setEditInvalidField(null);
                }}
              >
                Vazgeç
              </button>
            </div>
          </form>
        </section>
      ) : null}

      <section className="radar-section" aria-labelledby={membersHeadingId}>
        <h2 id={membersHeadingId} className="radar-section-title">
          Bağlı Kaynaklar
        </h2>

        {radar.sources.length === 0 ? (
          <p className="radar-empty-note" data-empty="radar-members">
            Bu radara henüz kaynak bağlanmadı. Düzenle seçeneğiyle mevcut
            kaynakları ekleyebilirsiniz.
          </p>
        ) : (
          <ul className="radar-members-list">
            {radar.sources.map((source) => {
              const graduationLabel = getGraduationBadgeLabelTr(source);
              const scheduleLabel = source.schedule_enabled
                ? `Her ${formatScheduleInterval(source.schedule_interval_s)}`
                : "Otomatik kontrol kapalı";

              return (
                <li key={source.source_id} className="radar-member-item">
                  <button
                    type="button"
                    className="radar-member-card"
                    onClick={() => onSelectSource(source.source_id)}
                  >
                    <span className="radar-member-name">{source.name}</span>

                    <span className="radar-member-meta">
                      {renderMemberHealth(source)}

                      {graduationLabel !== null ? (
                        <>
                          <span className="sep" aria-hidden="true">
                            ·
                          </span>
                          <span className="st grad num">
                            <ShieldCheckIcon />
                            <span>{graduationLabel}</span>
                          </span>
                        </>
                      ) : null}

                      <span className="sep" aria-hidden="true">
                        ·
                      </span>
                      <span className="num">{scheduleLabel}</span>

                      <span className="sep" aria-hidden="true">
                        ·
                      </span>
                      <span className="num">
                        {TR_INT_FORMATTER.format(source.active_record_count)}{" "}
                        kayıt
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="radar-section" aria-labelledby={briefsHeadingId}>
        <h2 id={briefsHeadingId} className="radar-section-title">
          Radar Özetleri
        </h2>

        {radar.recent_briefs.length === 0 ? (
          <p className="radar-empty-note" data-empty="radar-briefs">
            Bu radar için henüz değişiklik özeti yok. Bağlı kaynaklarda
            değişiklik olmadıkça dil modeli çağrılmaz ($0).
          </p>
        ) : (
          <div className="radar-briefs-list">
            {radar.recent_briefs.map((brief) => (
              <BriefCard
                key={brief.brief_id}
                brief={brief}
                heading="Radar Özeti"
                sourceNamesById={sourceNamesById}
                feedbackByKey={feedbackByKey}
                feedbackBusy={feedbackBusy}
                onSubmitFeedback={onSubmitFeedback}
                onDeleteFeedback={onDeleteFeedback}
                onSelectSource={onSelectSource}
                now={now}
              />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

export function RadarWorkspace(props: RadarWorkspaceProps) {
  if (props.mode === "create") {
    return <RadarCreateView {...props} />;
  }
  return <RadarDetailView key={props.radar.radar_id} {...props} />;
}
