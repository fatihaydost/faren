import {
  useEffect,
  useId,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import type {
  CanaryDiffRowDTO,
  CanaryDiffStatus,
  ExploreCandidateSpecSummaryDTO,
  ExploreRejectRequest,
  ExploreSessionDTO,
  FieldDef,
  ProbationStatusResponse,
  ProbationVerificationDTO,
  ReExploreRequest,
  RecordDTO,
  SourceDetailDTO,
} from "../api/sourcesClient";
import {
  formatFieldValue,
  formatTimestampTr,
  isSafeHttpUrl,
} from "../lib/format";
import {
  deriveTableColumns,
  getFieldLabel,
  getRecordTitle,
  getRecordUrl,
  type DerivedTableColumns,
  type TableColumn,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  CompassIcon,
  ExternalLinkIcon,
  RefreshIcon,
  ShieldCheckIcon,
} from "./Icons";

export interface ExploreWorkspaceProps {
  readonly detail: SourceDetailDTO;
  readonly session: ExploreSessionDTO | null;
  readonly probation?: ProbationStatusResponse | null;
  readonly isMutating?: boolean;
  readonly onApprove: (sessionId: string) => void | Promise<unknown>;
  readonly onReject: (
    sessionId: string,
    payload: ExploreRejectRequest,
  ) => void | Promise<unknown>;
  readonly onReExplore: (
    sourceId: string,
    payload: ReExploreRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteSource?: (sourceId: string) => void | Promise<unknown>;
  readonly now?: Date;
}

const MAX_PREVIEW_ROWS = 10;
const MAX_FEEDBACK_NOTE_LENGTH = 500;
const MAX_SUMMARY_LENGTH = 500;
const MAX_ERROR_DETAIL_LENGTH = 240;
const MAX_EXPLORE_TURNS = 8;

const TR_INT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

const TR_FLOAT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 4,
});

function sanitizeSingleLineMessage(
  message: string | null | undefined,
  maxLength: number,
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

  const codePoints = Array.from(normalized);
  if (codePoints.length <= maxLength) {
    return normalized;
  }

  return `${codePoints.slice(0, maxLength - 1).join("")}…`;
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function buildPreviewRecordKey(
  raw: Readonly<Record<string, unknown>>,
  recordKeyFields: readonly string[],
  index: number,
): string {
  const parts: string[] = [];
  for (const keyField of recordKeyFields) {
    const val = raw[keyField];
    if (val !== null && val !== undefined) {
      const text = typeof val === "string" ? val.trim() : String(val);
      if (text.length > 0) {
        parts.push(text);
      }
    }
  }
  return parts.length > 0 ? parts.join(" · ") : `Kayıt ${index + 1}`;
}

interface PreviewRowPresentation {
  readonly rowKey: string;
  readonly recordKey: string;
  readonly record: RecordDTO;
  readonly title: string;
  readonly safeUrl: string | null;
}

function buildPreviewRows(
  previewRecords: readonly Readonly<Record<string, unknown>>[],
  spec: ExploreCandidateSpecSummaryDTO,
  columns: DerivedTableColumns,
): PreviewRowPresentation[] {
  return previewRecords.slice(0, MAX_PREVIEW_ROWS).map((raw, index) => {
    const recordKey = buildPreviewRecordKey(raw, spec.record_key, index);
    const record: RecordDTO = {
      record_key: recordKey,
      data: { ...raw },
      status: "active",
      first_seen: "",
      last_seen: "",
    };
    const title = getRecordTitle(record, columns.titleField);
    const safeUrl = getRecordUrl(record, columns.urlField);
    return {
      rowKey: `${recordKey}-${index}`,
      recordKey,
      record,
      title,
      safeUrl,
    };
  });
}

function renderPreviewColumnCell(
  record: RecordDTO,
  column: TableColumn,
): ReactNode {
  const rawValue = record.data[column.name];
  if (column.field.type === "url" && isSafeHttpUrl(rawValue)) {
    return (
      <a href={rawValue} target="_blank" rel="noopener noreferrer">
        {formatFieldValue(rawValue, column.field)}
      </a>
    );
  }
  return formatFieldValue(rawValue, column.field);
}

function renderPreviewExternalLink(row: PreviewRowPresentation): ReactNode | null {
  if (row.safeUrl === null) {
    return null;
  }

  return (
    <a
      className="icon-link"
      href={row.safeUrl}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`${row.title} bağlantısını yeni sekmede aç`}
    >
      <ExternalLinkIcon />
    </a>
  );
}

const SYNTHETIC_DIFF_KEY_RE = /^canary\[(\d+)\]$/i;

function formatDiffRowKey(rawKey: string): string {
  const trimmed = rawKey.trim();
  if (trimmed.length === 0) {
    return "";
  }
  const syntheticMatch = SYNTHETIC_DIFF_KEY_RE.exec(trimmed);
  if (syntheticMatch !== null) {
    const idx = Number(syntheticMatch[1]);
    return Number.isSafeInteger(idx) ? `Kayıt ${idx + 1}` : "Kayıt";
  }
  return trimmed;
}

function formatDiffFieldLabel(
  rawField: string,
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
): string {
  const trimmed = rawField.trim();
  if (trimmed.length === 0) {
    return "";
  }
  const directDef = schemaFieldMap.get(trimmed);
  if (directDef !== undefined) {
    return getFieldLabel(directDef);
  }
  if (trimmed === "record") {
    return "Kayıt";
  }
  if (trimmed.includes(",")) {
    const parts = trimmed
      .split(",")
      .map((part) => part.trim())
      .filter((part) => part.length > 0)
      .map((part) => getFieldLabel(schemaFieldMap.get(part) ?? part));
    if (parts.length > 0) {
      return parts.join(" · ");
    }
  }
  return getFieldLabel(trimmed);
}

function formatDiffValue(
  value: unknown,
  fieldDef: FieldDef | undefined,
): string {
  if (fieldDef !== undefined) {
    return formatFieldValue(value, fieldDef);
  }
  if (value === null || value === undefined) {
    return "—";
  }
  if (typeof value === "boolean") {
    return value ? "Evet" : "Hayır";
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      return "—";
    }
    return Number.isInteger(value)
      ? TR_INT_FORMATTER.format(value)
      : TR_FLOAT_FORMATTER.format(value);
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length === 0 ? "—" : trimmed;
  }
  return JSON.stringify(value);
}

function renderDiffStatusBadge(status: CanaryDiffStatus): ReactNode {
  switch (status) {
    case "matched":
      return (
        <span className="explore-diff-status explore-diff-status--matched">
          <CheckCircleIcon />
          <span>Eşleşti</span>
        </span>
      );
    case "mismatch":
      return (
        <span className="explore-diff-status explore-diff-status--mismatch">
          <AlertOctagonIcon />
          <span>Farklı</span>
        </span>
      );
    case "missing":
      return (
        <span className="explore-diff-status explore-diff-status--missing">
          <AlertTriangleIcon />
          <span>Eksik</span>
        </span>
      );
  }
}

function renderDiffTable(
  diffRows: readonly CanaryDiffRowDTO[],
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
): ReactNode {
  if (diffRows.length === 0) {
    return (
      <p className="explore-empty-note" data-empty="diff-table">
        Karşılaştırma satırı kaydedilmedi.
      </p>
    );
  }

  return (
    <>
      <div className="tbl-wrap">
        <table className="tbl explore-diff-tbl">
          <thead>
            <tr>
              <th scope="col">Alan / Anahtar</th>
              <th scope="col">Bağımsız doğrulama</th>
              <th scope="col">Çıkarıcı çıktısı</th>
              <th scope="col">Durum</th>
            </tr>
          </thead>
          <tbody>
            {diffRows.map((row, index) => {
              const fieldDef = schemaFieldMap.get(row.field);
              const displayKey = formatDiffRowKey(row.key);
              const resolvedFieldLabel = formatDiffFieldLabel(
                row.field,
                schemaFieldMap,
              );
              const fieldLabel =
                resolvedFieldLabel.length > 0 ? resolvedFieldLabel : displayKey;
              const showKeySubline =
                displayKey.length > 0 && displayKey !== fieldLabel;
              const isTabular =
                fieldDef?.type === "int" ||
                fieldDef?.type === "float" ||
                fieldDef?.type === "date";
              const canaryText = formatDiffValue(row.canary_value, fieldDef);
              const extractorText = formatDiffValue(
                row.extractor_value,
                fieldDef,
              );

              return (
                <tr
                  key={`${row.key}-${row.field}-${index}`}
                  data-diff-status={row.status}
                >
                  <td>
                    <div className="row-primary">
                      <span className="explore-diff-field">{fieldLabel}</span>
                      {showKeySubline ? (
                        <span className="explore-diff-key num">
                          {displayKey}
                        </span>
                      ) : null}
                    </div>
                  </td>
                  <td
                    className={
                      isTabular ? "explore-diff-val num" : "explore-diff-val"
                    }
                  >
                    {canaryText}
                  </td>
                  <td
                    className={
                      isTabular ? "explore-diff-val num" : "explore-diff-val"
                    }
                  >
                    {extractorText}
                  </td>
                  <td>{renderDiffStatusBadge(row.status)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <ul
        className="cards explore-diff-cards"
        aria-label="Bağımsız doğrulama karşılaştırması (mobil)"
      >
        {diffRows.map((row, index) => {
          const fieldDef = schemaFieldMap.get(row.field);
          const displayKey = formatDiffRowKey(row.key);
          const resolvedFieldLabel = formatDiffFieldLabel(
            row.field,
            schemaFieldMap,
          );
          const fieldLabel =
            resolvedFieldLabel.length > 0 ? resolvedFieldLabel : displayKey;
          const showKeySubline =
            displayKey.length > 0 && displayKey !== fieldLabel;
          const isTabular =
            fieldDef?.type === "int" ||
            fieldDef?.type === "float" ||
            fieldDef?.type === "date";
          const canaryText = formatDiffValue(row.canary_value, fieldDef);
          const extractorText = formatDiffValue(row.extractor_value, fieldDef);

          return (
            <li
              key={`${row.key}-${row.field}-${index}`}
              className="card"
              data-diff-status={row.status}
            >
              <div className="card-head">
                <div className="card-title-block">
                  <div className="row-primary">
                    <span className="explore-diff-field">{fieldLabel}</span>
                    {showKeySubline ? (
                      <span className="explore-diff-key num">{displayKey}</span>
                    ) : null}
                  </div>
                </div>
                {renderDiffStatusBadge(row.status)}
              </div>

              <dl className="card-fields">
                <div className="card-field">
                  <dt className="card-field-label">Bağımsız doğrulama</dt>
                  <dd
                    className={
                      isTabular
                        ? "card-field-value num"
                        : "card-field-value"
                    }
                  >
                    {canaryText}
                  </dd>
                </div>
                <div className="card-field">
                  <dt className="card-field-label">Çıkarıcı çıktısı</dt>
                  <dd
                    className={
                      isTabular
                        ? "card-field-value num"
                        : "card-field-value"
                    }
                  >
                    {extractorText}
                  </dd>
                </div>
              </dl>
            </li>
          );
        })}
      </ul>
    </>
  );
}

export function ExploreWorkspace({
  detail,
  session,
  probation = null,
  isMutating = false,
  onApprove,
  onReject,
  onReExplore,
  onDeleteSource,
  now,
}: ExploreWorkspaceProps) {
  const rejectFeedbackId = useId();
  const retryFeedbackId = useId();
  const reExploreFeedbackId = useId();
  const confirmResetId = useId();

  const [showRejectFeedback, setShowRejectFeedback] = useState(false);
  const [rejectFeedback, setRejectFeedback] = useState("");
  const [retryFeedback, setRetryFeedback] = useState("");
  const [reExploreFeedback, setReExploreFeedback] = useState("");
  const [confirmReset, setConfirmReset] = useState(false);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);

  // Reset confirmation and feedback states whenever the selected source changes.
  useEffect(() => {
    setConfirmReset(false);
    setReExploreFeedback("");
    setRetryFeedback("");
    setShowRejectFeedback(false);
    setRejectFeedback("");
    setFeedbackError(null);
  }, [detail.source_id]);

  // Collapse approval retry form whenever the active explore session transitions.
  useEffect(() => {
    setShowRejectFeedback(false);
    setRejectFeedback("");
    setFeedbackError(null);
  }, [session?.session_id]);

  const canDeleteUnapproved =
    (detail.active_spec_version === null ||
      detail.active_spec_version === undefined) &&
    onDeleteSource !== undefined;

  // Sub-state A: active running exploration (or awaiting_approval before candidate_spec arrives)
  if (
    session !== null &&
    (session.state === "running" ||
      (session.state === "awaiting_approval" &&
        (session.candidate_spec === null ||
          session.candidate_spec === undefined)))
  ) {
    const turnsText = TR_INT_FORMATTER.format(session.turns_used);
    const tokensText = TR_INT_FORMATTER.format(session.total_tokens);

    return (
      <section
        className="explore-card explore-card--running"
        role="status"
        aria-live="polite"
        data-explore-state="running"
      >
        <div className="explore-card-head">
          <span className="explore-heading-icon">
            <CompassIcon />
          </span>
          <h2 className="explore-heading">Sayfa inceleniyor</h2>
          <RefreshIcon className="spin" />
        </div>

        <p className="explore-progress-meta num">
          Tur {turnsText}/{MAX_EXPLORE_TURNS} · {tokensText} token
        </p>

        <p className="explore-copy">
          Sayfa yapısı çözümleniyor, çıkarıcı kod ağsız Docker sandbox içinde
          test ediliyor.
        </p>
      </section>
    );
  }

  // Sub-state B: candidate_spec ready for user preview approval & schema lock
  if (
    session !== null &&
    session.state === "awaiting_approval" &&
    session.candidate_spec !== null &&
    session.candidate_spec !== undefined
  ) {
    const spec = session.candidate_spec;
    const columns = deriveTableColumns(spec.record_schema, spec.record_key);
    const previewRows = buildPreviewRows(
      session.preview_records,
      spec,
      columns,
    );
    const exp = spec.expectations;
    const churnPct = Math.round(exp.max_churn_ratio * 100);
    const expectationsLine = `En az ${TR_INT_FORMATTER.format(exp.min_records)} kayıt · En fazla %${TR_INT_FORMATTER.format(churnPct)} değişim · ${exp.can_be_empty ? "Boş liste izinli" : "Boş liste yasak"}`;
    const sanitizedSummary = sanitizeSingleLineMessage(
      spec.summary,
      MAX_SUMMARY_LENGTH,
    );

    const handleRejectRetrySubmit = (
      event: FormEvent<HTMLFormElement>,
    ): void => {
      event.preventDefault();
      const trimmed = rejectFeedback.trim();
      if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
        setFeedbackError(
          `Geri bildirim notu en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
        );
        return;
      }
      setFeedbackError(null);
      invokeCallbackSafely(
        onReject(session.session_id, {
          retry: true,
          feedback_note: trimmed.length > 0 ? trimmed : null,
        }),
      );
    };

    return (
      <section
        className="explore-workspace explore-workspace--approval"
        data-explore-state="awaiting_approval"
        aria-label="Önizleme onayı"
      >
        <div className="explore-banner explore-banner--info" role="status">
          <ShieldCheckIcon />
          <div className="explore-banner-body">
            <p>
              <strong>Önizleme onayınızı bekliyor.</strong> Onayladığınızda şema
              ve kayıt kimliği kilitlenir (şema kilidi); kaynak Doğrulama (0/
              {TR_INT_FORMATTER.format(detail.probation_required_runs)})
              aşamasına geçer.
            </p>
          </div>
        </div>

        <div className="explore-section" data-section="preview-records">
          <div className="explore-section-head">
            <h2 className="explore-section-title">Çıkarılan Örnek Kayıtlar</h2>
            <p className="explore-meta num">
              {TR_INT_FORMATTER.format(session.preview_record_count)} örnek kayıt
              {" · "}
              {TR_INT_FORMATTER.format(session.turns_used)} tur
              {" · "}
              {TR_INT_FORMATTER.format(session.total_tokens)} token
            </p>
          </div>

          {previewRows.length === 0 ? (
            <p className="explore-empty-note" data-empty="preview-records">
              Önizleme için örnek kayıt bulunamadı.
            </p>
          ) : (
            <>
              <div className="tbl-wrap">
                <table className="tbl explore-preview-tbl">
                  <thead>
                    <tr>
                      <th scope="col">{columns.titleLabel}</th>
                      {columns.columns.map((column) => (
                        <th
                          key={column.name}
                          scope="col"
                          className={
                            column.align === "right" ? "col-num num" : undefined
                          }
                        >
                          {column.label}
                        </th>
                      ))}
                      {columns.urlField !== null ? (
                        <th scope="col" className="col-action">
                          <span className="sr-only">Bağlantı</span>
                        </th>
                      ) : null}
                    </tr>
                  </thead>
                  <tbody>
                    {previewRows.map((row) => {
                      const showKey = row.title !== row.recordKey;
                      return (
                        <tr key={row.rowKey}>
                          <td className="col-title">
                            <div className="row-primary">
                              <span className="row-title">{row.title}</span>
                              {showKey ? (
                                <div className="row-meta">
                                  <span className="row-key num">
                                    {row.recordKey}
                                  </span>
                                </div>
                              ) : null}
                            </div>
                          </td>

                          {columns.columns.map((column) => {
                            const isNumeric = column.align === "right";
                            const isTabular =
                              isNumeric || column.field.type === "date";
                            const cellClasses = [
                              isNumeric ? "col-num" : "",
                              isTabular ? "num" : "",
                            ]
                              .filter((cls) => cls.length > 0)
                              .join(" ");

                            return (
                              <td
                                key={column.name}
                                className={
                                  cellClasses.length > 0
                                    ? cellClasses
                                    : undefined
                                }
                              >
                                {renderPreviewColumnCell(row.record, column)}
                              </td>
                            );
                          })}

                          {columns.urlField !== null ? (
                            <td className="col-action">
                              {renderPreviewExternalLink(row)}
                            </td>
                          ) : null}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              <ul
                className="cards explore-preview-cards"
                aria-label="Örnek kayıtlar (mobil)"
              >
                {previewRows.map((row) => {
                  const showKey = row.title !== row.recordKey;
                  return (
                    <li key={row.rowKey} className="card">
                      <div className="card-head">
                        <div className="card-title-block">
                          <div className="row-primary">
                            <span className="row-title">{row.title}</span>
                            {showKey ? (
                              <div className="row-meta">
                                <span className="row-key num">
                                  {row.recordKey}
                                </span>
                              </div>
                            ) : null}
                          </div>
                        </div>
                        {columns.urlField !== null
                          ? renderPreviewExternalLink(row)
                          : null}
                      </div>

                      {columns.columns.length > 0 ? (
                        <dl className="card-fields">
                          {columns.columns.map((column) => {
                            const isNumeric = column.align === "right";
                            const isTabular =
                              isNumeric || column.field.type === "date";
                            return (
                              <div
                                key={column.name}
                                className={
                                  isNumeric
                                    ? "card-field card-field--num"
                                    : "card-field"
                                }
                              >
                                <dt className="card-field-label">
                                  {column.label}
                                </dt>
                                <dd
                                  className={
                                    isTabular
                                      ? "card-field-value num"
                                      : "card-field-value"
                                  }
                                >
                                  {renderPreviewColumnCell(row.record, column)}
                                </dd>
                              </div>
                            );
                          })}
                        </dl>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </>
          )}
        </div>

        <div
          className="explore-section explore-schema-box"
          data-section="schema-lock"
        >
          <h2 className="explore-section-title">
            Kilitlenecek Şema ve Beklentiler
          </h2>

          <div className="explore-schema-row">
            <span className="explore-schema-label">Kayıt kimliği:</span>
            <div className="explore-key-list">
              {spec.record_key.map((keyName) => (
                <code key={keyName} className="explore-key-badge">
                  {keyName}
                </code>
              ))}
            </div>
          </div>

          <div className="explore-schema-row explore-schema-row--fields">
            <span className="explore-schema-label">Alanlar:</span>
            <ul className="explore-field-list">
              {spec.record_schema.fields.map((field) => (
                <li
                  key={field.name}
                  className={
                    field.track_changes
                      ? "explore-field-item"
                      : "explore-field-item explore-field-item--untracked"
                  }
                  data-field-name={field.name}
                >
                  <span className="explore-field-name">
                    {getFieldLabel(field)}
                  </span>
                  <span className="explore-tag explore-tag--type">
                    {field.type}
                  </span>
                  {field.required ? (
                    <span className="explore-tag explore-tag--required">
                      Zorunlu
                    </span>
                  ) : null}
                  <span
                    className={
                      field.track_changes
                        ? "explore-tag explore-tag--tracked"
                        : "explore-tag explore-tag--untracked"
                    }
                  >
                    {field.track_changes ? "Değişiklik izlenir" : "İzlenmez"}
                  </span>
                </li>
              ))}
            </ul>
          </div>

          <div className="explore-schema-row">
            <span className="explore-schema-label">Güvenlik beklentileri:</span>
            <p className="explore-expectations num">{expectationsLine}</p>
          </div>

          <details className="explore-model-note">
            <summary>Model notu</summary>
            <p>{sanitizedSummary ?? "Model notu eklenmedi."}</p>
          </details>
        </div>

        <div className="explore-actions">
          <button
            type="button"
            className="btn primary"
            onClick={() => {
              invokeCallbackSafely(onApprove(session.session_id));
            }}
            disabled={isMutating}
            aria-busy={isMutating}
          >
            <CheckCircleIcon />
            <span>Onayla ve izlemeyi başlat</span>
          </button>

          <button
            type="button"
            className="btn quiet"
            aria-expanded={showRejectFeedback}
            onClick={() => {
              setFeedbackError(null);
              setShowRejectFeedback((open) => !open);
            }}
            disabled={isMutating}
          >
            Geri bildirimle yeniden dene
          </button>

          <button
            type="button"
            className="btn quiet"
            onClick={() => {
              invokeCallbackSafely(
                onReject(session.session_id, {
                  retry: false,
                  feedback_note: null,
                }),
              );
            }}
            disabled={isMutating}
          >
            İptal et
          </button>

          {canDeleteUnapproved ? (
            <button
              type="button"
              className="btn quiet explore-btn-danger"
              onClick={() => {
                invokeCallbackSafely(onDeleteSource(detail.source_id));
              }}
              disabled={isMutating}
            >
              Kaynağı sil
            </button>
          ) : null}
        </div>

        {showRejectFeedback ? (
          <form
            className="explore-feedback-form"
            onSubmit={handleRejectRetrySubmit}
            noValidate
          >
            {feedbackError !== null ? (
              <div
                className="explore-alert explore-alert--danger"
                role="alert"
              >
                <AlertOctagonIcon />
                <p className="explore-alert-text">{feedbackError}</p>
              </div>
            ) : null}

            <div className="explore-field">
              <label
                className="explore-field-label"
                htmlFor={rejectFeedbackId}
              >
                Geri bildirim notu (isteğe bağlı)
              </label>
              <input
                id={rejectFeedbackId}
                name="reject-feedback-note"
                type="text"
                className="explore-input"
                maxLength={MAX_FEEDBACK_NOTE_LENGTH}
                value={rejectFeedback}
                onChange={(event) => setRejectFeedback(event.target.value)}
                placeholder="Örn: Başlık yerine burs adını al, görüntülenme sayısını izleme"
                disabled={isMutating}
              />
            </div>

            <div className="explore-actions">
              <button
                type="submit"
                className="btn primary"
                disabled={isMutating}
                aria-busy={isMutating}
              >
                <RefreshIcon className={isMutating ? "spin" : undefined} />
                <span>Yeniden incele</span>
              </button>

              <button
                type="button"
                className="btn quiet"
                onClick={() => {
                  setShowRejectFeedback(false);
                  setRejectFeedback("");
                  setFeedbackError(null);
                }}
                disabled={isMutating}
              >
                Vazgeç
              </button>
            </div>
          </form>
        ) : null}
      </section>
    );
  }

  // Sub-state D: independent verification failure return (while not running or awaiting_approval)
  const latestFailure: ProbationVerificationDTO | null =
    detail.latest_probation_failure ?? probation?.latest_failure ?? null;

  if (latestFailure !== null) {
    const schemaFieldMap = new Map<string, FieldDef>();
    for (const field of detail.record_schema?.fields ?? []) {
      schemaFieldMap.set(field.name, field);
    }

    const sanitizedFailureDetail = sanitizeSingleLineMessage(
      latestFailure.detail,
      MAX_ERROR_DETAIL_LENGTH,
    );
    const subsequentFailureReason =
      session?.state === "failed"
        ? sanitizeSingleLineMessage(
            session.failure_reason,
            MAX_ERROR_DETAIL_LENGTH,
          )
        : null;
    const failureTimestamp =
      typeof latestFailure.created_at === "string" &&
      latestFailure.created_at.trim().length > 0
        ? latestFailure.created_at
        : null;

    const triggerReExplore = (resetSchema: boolean): void => {
      if (resetSchema && !confirmReset) {
        return;
      }
      const trimmed = reExploreFeedback.trim();
      if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
        setFeedbackError(
          `Geri bildirim notu en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
        );
        return;
      }
      setFeedbackError(null);
      invokeCallbackSafely(
        onReExplore(detail.source_id, {
          feedback_note: trimmed.length > 0 ? trimmed : null,
          confirm_schema_reset: resetSchema,
        }),
      );
    };

    const handleKeepSchemaSubmit = (
      event: FormEvent<HTMLFormElement>,
    ): void => {
      event.preventDefault();
      triggerReExplore(false);
    };

    return (
      <section
        className="explore-workspace explore-workspace--canary-failed"
        data-explore-state="canary_failed"
        aria-label="Bağımsız doğrulama başarısızlığı"
      >
        <div className="explore-banner explore-banner--danger" role="alert">
          <AlertOctagonIcon />
          <div className="explore-banner-body">
            <p>
              <strong>
                Bağımsız doğrulama, çıkarıcı çıktısıyla uyuşmadı.
              </strong>{" "}
              Kaynak yeniden incelemeye döndü; şema kilidi ve mevcut
              kayıtlarınız korundu.
            </p>
            {failureTimestamp !== null ? (
              <p className="explore-banner-meta">
                Son doğrulama:{" "}
                <time dateTime={failureTimestamp}>
                  {formatTimestampTr(failureTimestamp, now)}
                </time>
              </p>
            ) : null}
            {sanitizedFailureDetail !== null ? (
              <code className="state-banner-detail">
                {sanitizedFailureDetail}
              </code>
            ) : null}
            {subsequentFailureReason !== null ? (
              <p
                className="explore-subsequent-error"
                data-subsequent-explore-error="true"
              >
                <strong>Son yeniden inceleme başarısız oldu:</strong>{" "}
                <code className="state-banner-detail">
                  {subsequentFailureReason}
                </code>
              </p>
            ) : null}
          </div>
        </div>

        <div className="explore-section" data-section="verification-diff">
          <h2 className="explore-section-title">
            Bağımsız Doğrulama Karşılaştırma Tablosu
          </h2>
          {renderDiffTable(latestFailure.diff_table, schemaFieldMap)}
        </div>

        <form
          className="explore-feedback-form"
          onSubmit={handleKeepSchemaSubmit}
          noValidate
        >
          {feedbackError !== null ? (
            <div className="explore-alert explore-alert--danger" role="alert">
              <AlertOctagonIcon />
              <p className="explore-alert-text">{feedbackError}</p>
            </div>
          ) : null}

          <div className="explore-field">
            <label
              className="explore-field-label"
              htmlFor={reExploreFeedbackId}
            >
              Yeniden inceleme notu (isteğe bağlı)
            </label>
            <input
              id={reExploreFeedbackId}
              name="reexplore-feedback-note"
              type="text"
              className="explore-input"
              maxLength={MAX_FEEDBACK_NOTE_LENGTH}
              value={reExploreFeedback}
              onChange={(event) => setReExploreFeedback(event.target.value)}
              placeholder="Örn: Tutar bilgisini üçüncü sütundan al, başlık etiketini koru"
              disabled={isMutating}
            />
          </div>

          <div className="explore-actions">
            <button
              type="submit"
              className="btn primary"
              disabled={isMutating}
              aria-busy={isMutating}
            >
              <RefreshIcon className={isMutating ? "spin" : undefined} />
              <span>Şemayı koruyarak yeniden incele</span>
            </button>
          </div>
        </form>

        <div className="explore-reset-box">
          <h3 className="explore-reset-title">Şema kilidini sıfırla</h3>
          <p className="explore-reset-copy">
            Onayladığınızda mevcut kayıtlar ve başlangıç durumu sıfırlanır;
            geçmiş değişiklik akışı korunur.
          </p>

          <div className="explore-checkbox-row">
            <input
              id={confirmResetId}
              name="confirm-schema-reset"
              type="checkbox"
              className="explore-checkbox"
              checked={confirmReset}
              onChange={(event) => setConfirmReset(event.target.checked)}
              disabled={isMutating}
            />
            <label className="explore-checkbox-label" htmlFor={confirmResetId}>
              Mevcut kayıtların ve başlangıç durumunun sıfırlanacağını
              onaylıyorum
            </label>
          </div>

          <div className="explore-actions">
            <button
              type="button"
              className="btn quiet explore-btn-danger"
              disabled={!confirmReset || isMutating}
              aria-busy={isMutating}
              onClick={() => triggerReExplore(true)}
            >
              Şema kilidini sıfırlayarak baştan incele
            </button>
          </div>
        </div>
      </section>
    );
  }

  // Sub-state C: failed, rejected, or idle exploring without independent verification failure
  const isRejected = session?.state === "rejected";
  const recoveryState = isRejected ? "rejected" : "failed";
  const sanitizedFailureReason =
    session?.state === "failed"
      ? sanitizeSingleLineMessage(
          session.failure_reason,
          MAX_ERROR_DETAIL_LENGTH,
        )
      : null;

  const handleRetrySubmit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    const trimmed = retryFeedback.trim();
    if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
      setFeedbackError(
        `Geri bildirim notu en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
      );
      return;
    }
    setFeedbackError(null);
    invokeCallbackSafely(
      onReExplore(detail.source_id, {
        feedback_note: trimmed.length > 0 ? trimmed : null,
        confirm_schema_reset: false,
      }),
    );
  };

  return (
    <section
      className="explore-workspace explore-workspace--recovery"
      data-explore-state={recoveryState}
      aria-label="İnceleme durumu"
    >
      <div
        className={
          isRejected
            ? "explore-banner explore-banner--warn"
            : "explore-banner explore-banner--danger"
        }
        role="alert"
      >
        {isRejected ? <AlertTriangleIcon /> : <AlertOctagonIcon />}
        <div className="explore-banner-body">
          {isRejected ? (
            <p>
              <strong>İnceleme iptal edildi.</strong> İsterseniz geri bildirim
              ekleyerek sayfayı yeniden inceleyebilirsiniz.
            </p>
          ) : session?.state === "failed" ? (
            <>
              <p>
                <strong>Sayfa incelemesi tamamlanamadı.</strong> Geri bildirim
                ekleyerek yeniden deneyebilirsiniz.
              </p>
              {sanitizedFailureReason !== null ? (
                <code className="state-banner-detail">
                  {sanitizedFailureReason}
                </code>
              ) : null}
            </>
          ) : (
            <p>
              <strong>Aktif bir sayfa incelemesi bulunmuyor.</strong> Sayfayı
              yeniden inceleyerek örnek kayıtları oluşturabilirsiniz.
            </p>
          )}
        </div>
      </div>

      <form
        className="explore-feedback-form"
        onSubmit={handleRetrySubmit}
        noValidate
      >
        {feedbackError !== null ? (
          <div className="explore-alert explore-alert--danger" role="alert">
            <AlertOctagonIcon />
            <p className="explore-alert-text">{feedbackError}</p>
          </div>
        ) : null}

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={retryFeedbackId}>
            Geri bildirim notu (isteğe bağlı)
          </label>
          <input
            id={retryFeedbackId}
            name="retry-feedback-note"
            type="text"
            className="explore-input"
            maxLength={MAX_FEEDBACK_NOTE_LENGTH}
            value={retryFeedback}
            onChange={(event) => setRetryFeedback(event.target.value)}
            placeholder="Örn: Yalnızca ana listedeki güncel duyuruları çıkar"
            disabled={isMutating}
          />
        </div>

        <div className="explore-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={isMutating}
            aria-busy={isMutating}
          >
            <RefreshIcon className={isMutating ? "spin" : undefined} />
            <span>Yeniden incele</span>
          </button>

          {canDeleteUnapproved ? (
            <button
              type="button"
              className="btn quiet explore-btn-danger"
              onClick={() => {
                invokeCallbackSafely(onDeleteSource(detail.source_id));
              }}
              disabled={isMutating}
            >
              Kaynağı sil
            </button>
          ) : null}
        </div>
      </form>
    </section>
  );
}
