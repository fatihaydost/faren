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

const SYNTHETIC_DIFF_KEY_RE = /^canary\[(\d+)\]$/i;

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

function truncateCodePoints(text: string, maxLength: number): string {
  const codePoints = Array.from(text);
  if (codePoints.length <= maxLength) {
    return text;
  }
  return `${codePoints.slice(0, maxLength - 1).join("")}…`;
}

function replaceArchitectureTermsTr(text: string): string {
  return text
    .replace(/\bschema\s+lock\b/gi, "şema kilidi")
    .replace(/\bprobation\b/gi, "doğrulama")
    .replace(/\bcanary\b/gi, "bağımsız doğrulama")
    .replace(/\bexplorer\b/gi, "sayfa inceleme");
}

function localizeDiagnosticMessageTr(
  message: string | null | undefined,
  maxLength: number,
): string | null {
  const sanitized = sanitizeSingleLineMessage(message, maxLength * 2);
  if (sanitized === null) {
    return null;
  }

  const canaryMismatch = /^canary_mismatch:\s*(.*)$/i.exec(sanitized);
  if (canaryMismatch !== null) {
    const rest = replaceArchitectureTermsTr((canaryMismatch[1] ?? "").trim());
    return truncateCodePoints(
      rest.length > 0
        ? `Bağımsız doğrulama uyuşmadı: ${rest}`
        : "Bağımsız doğrulama uyuşmadı.",
      maxLength,
    );
  }

  const canaryFallbackUnavailable =
    /^canary unavailable after fallback:\s*(.*)$/i.exec(sanitized);
  if (canaryFallbackUnavailable !== null) {
    const rest = replaceArchitectureTermsTr(
      (canaryFallbackUnavailable[1] ?? "").trim(),
    );
    return truncateCodePoints(
      rest.length > 0
        ? `Bağımsız doğrulama yedek modelle de tamamlanamadı: ${rest}`
        : "Bağımsız doğrulama yedek modelle de tamamlanamadı.",
      maxLength,
    );
  }

  const canaryUnavailable = /^canary unavailable:\s*(.*)$/i.exec(sanitized);
  if (canaryUnavailable !== null) {
    const rest = replaceArchitectureTermsTr(
      (canaryUnavailable[1] ?? "").trim(),
    );
    return truncateCodePoints(
      rest.length > 0
        ? `Bağımsız doğrulama geçici olarak kullanılamıyor: ${rest}`
        : "Bağımsız doğrulama geçici olarak kullanılamıyor.",
      maxLength,
    );
  }

  if (/^canary llm is not configured$/i.test(sanitized)) {
    return truncateCodePoints(
      "Bağımsız doğrulama için dil modeli yapılandırılmamış.",
      maxLength,
    );
  }

  const turnLimit =
    /^explorer session reached maximum turn limit \((\d+) turns?\)/i.exec(
      sanitized,
    );
  if (turnLimit !== null) {
    return truncateCodePoints(
      `Sayfa incelemesi en fazla ${turnLimit[1]} tur sınırına ulaştı.`,
      maxLength,
    );
  }

  if (/^explorer session exceeded total token budget/i.test(sanitized)) {
    return truncateCodePoints(
      "Sayfa incelemesi token bütçesi sınırını aştı.",
      maxLength,
    );
  }

  const deadlineLimit =
    /^explorer session exceeded wall-clock deadline \((\d+)s\)/i.exec(
      sanitized,
    );
  if (deadlineLimit !== null) {
    return truncateCodePoints(
      `Sayfa incelemesi süre sınırını (${deadlineLimit[1]} sn) aştı.`,
      maxLength,
    );
  }

  const gaveUp = /^explorer gave up:\s*(.*)$/i.exec(sanitized);
  if (gaveUp !== null) {
    const rest = replaceArchitectureTermsTr((gaveUp[1] ?? "").trim());
    return truncateCodePoints(
      rest.length > 0
        ? `Sayfa incelemesi tamamlanamadı: ${rest}`
        : "Sayfa incelemesi tamamlanamadı.",
      maxLength,
    );
  }

  return truncateCodePoints(replaceArchitectureTermsTr(sanitized), maxLength);
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function serializeComplexValue(value: unknown): string {
  try {
    const serialized = JSON.stringify(value);
    if (typeof serialized === "string") {
      const trimmed = serialized.trim();
      if (trimmed.length > 0) {
        return trimmed;
      }
    }
  } catch {
    // Fall back safely on circular references, BigInt fields, or throwing toJSON.
  }
  return "—";
}

function formatSafeValue(value: unknown, fieldDef?: FieldDef): string {
  if (value === null || value === undefined) {
    return "—";
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      return "—";
    }
    if (fieldDef !== undefined) {
      return formatFieldValue(value, fieldDef);
    }
    return Number.isInteger(value)
      ? TR_INT_FORMATTER.format(value)
      : TR_FLOAT_FORMATTER.format(value);
  }
  if (typeof value === "object") {
    return serializeComplexValue(value);
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  if (typeof value === "symbol" || typeof value === "function") {
    return "—";
  }
  if (fieldDef !== undefined) {
    return formatFieldValue(value, fieldDef);
  }
  if (typeof value === "boolean") {
    return value ? "Evet" : "Hayır";
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length === 0 ? "—" : trimmed;
  }
  return "—";
}

function serializeRecordKeyPart(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : null;
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? String(value) : null;
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  if (typeof value === "object") {
    const serialized = serializeComplexValue(value);
    return serialized === "—" ? null : serialized;
  }
  return null;
}

function buildPreviewRecordKey(
  raw: Readonly<Record<string, unknown>>,
  recordKeyFields: readonly string[],
  index: number,
): string {
  const parts: string[] = [];
  for (const keyField of recordKeyFields) {
    const text = serializeRecordKeyPart(raw[keyField]);
    if (text !== null) {
      parts.push(text);
    }
  }
  return parts.length > 0 ? parts.join(" · ") : `Kayıt ${index + 1}`;
}

interface PreviewColumn extends TableColumn {
  readonly tracked: boolean;
}

interface PreviewTableLayout {
  readonly derived: DerivedTableColumns;
  readonly columns: readonly PreviewColumn[];
}

function buildPreviewColumns(
  spec: ExploreCandidateSpecSummaryDTO,
): PreviewTableLayout {
  const derived = deriveTableColumns(spec.record_schema, spec.record_key);
  const keySet = new Set(spec.record_key);
  const usedNames = new Set<string>([
    ...derived.columns.map((column) => column.name),
    ...(derived.titleField !== null ? [derived.titleField.name] : []),
    ...(derived.urlField !== null ? [derived.urlField.name] : []),
  ]);

  const columns: PreviewColumn[] = derived.columns.map((column) => ({
    ...column,
    tracked: true,
  }));

  for (const field of spec.record_schema.fields) {
    if (
      field.track_changes ||
      keySet.has(field.name) ||
      usedNames.has(field.name)
    ) {
      continue;
    }
    usedNames.add(field.name);
    columns.push({
      name: field.name,
      label: getFieldLabel(field),
      field,
      align: field.type === "int" || field.type === "float" ? "right" : "left",
      tracked: false,
    });
  }

  return { derived, columns };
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
  derived: DerivedTableColumns,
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
    const title = getRecordTitle(record, derived.titleField);
    const safeUrl = getRecordUrl(record, derived.urlField);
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
  column: PreviewColumn,
): ReactNode {
  const rawValue = record.data[column.name];
  if (column.field.type === "url" && isSafeHttpUrl(rawValue)) {
    return (
      <a href={rawValue} target="_blank" rel="noopener noreferrer">
        {formatFieldValue(rawValue, column.field)}
      </a>
    );
  }
  return formatSafeValue(rawValue, column.field);
}

function renderPreviewExternalLink(
  row: PreviewRowPresentation,
): ReactNode | null {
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
  return formatSafeValue(value, fieldDef);
}

interface DiffRowPresentation {
  readonly rowKey: string;
  readonly status: CanaryDiffStatus;
  readonly fieldLabel: string;
  readonly displayKey: string;
  readonly showKeySubline: boolean;
  readonly isTabular: boolean;
  readonly canaryText: string;
  readonly extractorText: string;
}

function buildDiffRows(
  diffRows: readonly CanaryDiffRowDTO[],
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
): DiffRowPresentation[] {
  return diffRows.map((row, index) => {
    const fieldDef = schemaFieldMap.get(row.field);
    const displayKey = formatDiffRowKey(row.key);
    const resolvedFieldLabel = formatDiffFieldLabel(row.field, schemaFieldMap);
    const fieldLabel =
      resolvedFieldLabel.length > 0 ? resolvedFieldLabel : displayKey;
    const showKeySubline = displayKey.length > 0 && displayKey !== fieldLabel;
    const isTabular =
      fieldDef?.type === "int" ||
      fieldDef?.type === "float" ||
      fieldDef?.type === "date";

    return {
      rowKey: `${row.key}-${row.field}-${index}`,
      status: row.status,
      fieldLabel,
      displayKey,
      showKeySubline,
      isTabular,
      canaryText: formatDiffValue(row.canary_value, fieldDef),
      extractorText: formatDiffValue(row.extractor_value, fieldDef),
    };
  });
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

  const rows = buildDiffRows(diffRows, schemaFieldMap);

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
            {rows.map((row) => (
              <tr key={row.rowKey} data-diff-status={row.status}>
                <td>
                  <div className="row-primary">
                    <span className="explore-diff-field">{row.fieldLabel}</span>
                    {row.showKeySubline ? (
                      <span className="explore-diff-key num">
                        {row.displayKey}
                      </span>
                    ) : null}
                  </div>
                </td>
                <td
                  className={
                    row.isTabular
                      ? "explore-diff-val num"
                      : "explore-diff-val"
                  }
                >
                  {row.canaryText}
                </td>
                <td
                  className={
                    row.isTabular
                      ? "explore-diff-val num"
                      : "explore-diff-val"
                  }
                >
                  {row.extractorText}
                </td>
                <td>{renderDiffStatusBadge(row.status)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <ul
        className="cards explore-diff-cards"
        aria-label="Bağımsız doğrulama karşılaştırması (mobil)"
      >
        {rows.map((row) => (
          <li key={row.rowKey} className="card" data-diff-status={row.status}>
            <div className="card-head">
              <div className="card-title-block">
                <div className="row-primary">
                  <span className="explore-diff-field">{row.fieldLabel}</span>
                  {row.showKeySubline ? (
                    <span className="explore-diff-key num">
                      {row.displayKey}
                    </span>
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
                    row.isTabular
                      ? "card-field-value num"
                      : "card-field-value"
                  }
                >
                  {row.canaryText}
                </dd>
              </div>
              <div className="card-field">
                <dt className="card-field-label">Çıkarıcı çıktısı</dt>
                <dd
                  className={
                    row.isTabular
                      ? "card-field-value num"
                      : "card-field-value"
                  }
                >
                  {row.extractorText}
                </dd>
              </div>
            </dl>
          </li>
        ))}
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
  const rejectFeedbackErrorId = useId();
  const retryFeedbackId = useId();
  const retryFeedbackErrorId = useId();
  const reExploreFeedbackId = useId();
  const reExploreFeedbackErrorId = useId();
  const confirmResetId = useId();

  const [showRejectFeedback, setShowRejectFeedback] = useState(false);
  const [rejectFeedback, setRejectFeedback] = useState("");
  const [retryFeedback, setRetryFeedback] = useState("");
  const [reExploreFeedback, setReExploreFeedback] = useState("");
  const [confirmReset, setConfirmReset] = useState(false);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);

  const scopedProbationFailure: ProbationVerificationDTO | null =
    probation !== null &&
    probation !== undefined &&
    probation.source_id === detail.source_id
      ? (probation.latest_failure ?? null)
      : null;

  const latestFailure: ProbationVerificationDTO | null =
    detail.latest_probation_failure ?? scopedProbationFailure;

  const sessionId = session?.session_id ?? null;
  const sessionState = session?.state ?? null;
  const latestFailureId = latestFailure?.verification_id ?? null;

  // Reset all local confirmation/feedback state across source, session, state, or failure transitions.
  useEffect(() => {
    setConfirmReset(false);
    setReExploreFeedback("");
    setRetryFeedback("");
    setShowRejectFeedback(false);
    setRejectFeedback("");
    setFeedbackError(null);
  }, [detail.source_id, sessionId, sessionState, latestFailureId]);

  const canDeleteUnapproved =
    detail.active_spec_version === null && onDeleteSource !== undefined;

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
    const { derived, columns: previewColumns } = buildPreviewColumns(spec);
    const previewRows = buildPreviewRows(
      session.preview_records,
      spec,
      derived,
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
      if (isMutating) {
        return;
      }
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
                      <th scope="col">{derived.titleLabel}</th>
                      {previewColumns.map((column) => {
                        const headerClasses = [
                          column.align === "right" ? "col-num num" : "",
                          !column.tracked ? "col-untracked" : "",
                        ]
                          .filter((cls) => cls.length > 0)
                          .join(" ");

                        return (
                          <th
                            key={column.name}
                            scope="col"
                            className={
                              headerClasses.length > 0
                                ? headerClasses
                                : undefined
                            }
                            data-untracked={!column.tracked ? "true" : undefined}
                          >
                            <span>{column.label}</span>
                            {!column.tracked ? (
                              <>
                                {" "}
                                <span className="explore-col-hint">
                                  İzlenmez
                                </span>
                              </>
                            ) : null}
                          </th>
                        );
                      })}
                      {derived.urlField !== null ? (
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

                          {previewColumns.map((column) => {
                            const isNumeric = column.align === "right";
                            const isTabular =
                              isNumeric || column.field.type === "date";
                            const cellClasses = [
                              isNumeric ? "col-num" : "",
                              isTabular ? "num" : "",
                              !column.tracked ? "col-untracked" : "",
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
                                data-untracked={
                                  !column.tracked ? "true" : undefined
                                }
                              >
                                {renderPreviewColumnCell(row.record, column)}
                              </td>
                            );
                          })}

                          {derived.urlField !== null ? (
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
                        {derived.urlField !== null
                          ? renderPreviewExternalLink(row)
                          : null}
                      </div>

                      {previewColumns.length > 0 ? (
                        <dl className="card-fields">
                          {previewColumns.map((column) => {
                            const isNumeric = column.align === "right";
                            const isTabular =
                              isNumeric || column.field.type === "date";
                            const fieldClasses = [
                              "card-field",
                              isNumeric ? "card-field--num" : "",
                              !column.tracked ? "card-field--untracked" : "",
                            ]
                              .filter((cls) => cls.length > 0)
                              .join(" ");

                            return (
                              <div
                                key={column.name}
                                className={fieldClasses}
                                data-untracked={
                                  !column.tracked ? "true" : undefined
                                }
                              >
                                <dt className="card-field-label">
                                  <span>{column.label}</span>
                                  {!column.tracked ? (
                                    <>
                                      {" "}
                                      <span className="explore-col-hint">
                                        İzlenmez
                                      </span>
                                    </>
                                  ) : null}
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
                id={rejectFeedbackErrorId}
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
                aria-invalid={feedbackError !== null ? true : undefined}
                aria-describedby={
                  feedbackError !== null ? rejectFeedbackErrorId : undefined
                }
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
  if (latestFailure !== null) {
    const schemaFieldMap = new Map<string, FieldDef>();
    for (const field of detail.record_schema?.fields ?? []) {
      schemaFieldMap.set(field.name, field);
    }

    const sanitizedFailureDetail = localizeDiagnosticMessageTr(
      latestFailure.detail,
      MAX_ERROR_DETAIL_LENGTH,
    );
    const subsequentFailureReason =
      session?.state === "failed"
        ? localizeDiagnosticMessageTr(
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
      if (isMutating) {
        return;
      }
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
            <div
              id={reExploreFeedbackErrorId}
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
              aria-invalid={feedbackError !== null ? true : undefined}
              aria-describedby={
                feedbackError !== null ? reExploreFeedbackErrorId : undefined
              }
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
      ? localizeDiagnosticMessageTr(
          session.failure_reason,
          MAX_ERROR_DETAIL_LENGTH,
        )
      : null;

  const handleRetrySubmit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    if (isMutating) {
      return;
    }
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
          <div
            id={retryFeedbackErrorId}
            className="explore-alert explore-alert--danger"
            role="alert"
          >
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
            aria-invalid={feedbackError !== null ? true : undefined}
            aria-describedby={
              feedbackError !== null ? retryFeedbackErrorId : undefined
            }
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
