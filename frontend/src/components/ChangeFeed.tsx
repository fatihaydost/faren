import type { ReactNode } from "react";

import type {
  FeedbackCreateRequest,
  FeedbackDTO,
} from "../api/sourcesClient";
import { makeFeedbackKey } from "../hooks/useRadarsAndAlerts";
import { formatFieldValue, formatTimestampTr } from "../lib/format";
import {
  DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
  deriveTableColumns,
  getFieldLabel,
  getIncidentReason,
  getRecordTitle,
  groupEventsByRun,
  parseBulkSummaryCounts,
  parseManualRebaselineCounts,
  type ChangeEventDTO,
  type DerivedTableColumns,
  type FieldDef,
  type RecordDTO,
  type RunEventGroup,
  type SourceDetailDTO,
} from "../lib/recordView";
import { FeedbackControls } from "./FeedbackControls";
import {
  AlertOctagonIcon,
  ArrowRightIcon,
  FlagIcon,
  InboxIcon,
  LayersIcon,
  MinusCircleIcon,
} from "./Icons";

export interface ChangeFeedProps {
  readonly detail: SourceDetailDTO;
  readonly events: readonly ChangeEventDTO[];
  readonly records?: readonly RecordDTO[];
  readonly onOpenRecords: () => void;
  readonly hasMore?: boolean;
  readonly isLoadingMore?: boolean;
  readonly onLoadMore?: () => void;
  readonly sourceRadarId?: string | null;
  readonly feedbackByKey?: Readonly<Record<string, FeedbackDTO>>;
  readonly feedbackBusy?: boolean;
  readonly onSubmitFeedback?: (
    body: FeedbackCreateRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteFeedback?: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
  readonly now?: Date;
}

interface ChangeFeedFeedbackContext {
  readonly sourceRadarId: string | null;
  readonly feedbackByKey: Readonly<Record<string, FeedbackDTO>>;
  readonly feedbackBusy: boolean;
  readonly onSubmitFeedback: (
    body: FeedbackCreateRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteFeedback: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
}

const MAX_INCIDENT_DETAIL_LENGTH = 240;

const TR_COUNT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

function formatCountTr(count: number): string {
  return TR_COUNT_FORMATTER.format(count);
}

function formatRunHeadingTimestamp(isoTimestamp: string, now?: Date): string {
  const formatted = formatTimestampTr(isoTimestamp, now);
  if (formatted.length === 0) {
    return formatted;
  }
  const firstChar = formatted.charAt(0).toLocaleUpperCase("tr-TR");
  return `${firstChar}${formatted.slice(1)}`;
}

function sanitizeSingleLineDetail(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }

  const normalized = value
    .replace(/[\r\n\t\u000B\u000C\u0085\u2028\u2029]+/g, " ")
    .replace(/[\u0000-\u001F\u007F-\u009F]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  if (normalized.length === 0) {
    return null;
  }

  const codePoints = Array.from(normalized);
  if (codePoints.length <= MAX_INCIDENT_DETAIL_LENGTH) {
    return normalized;
  }

  return `${codePoints.slice(0, MAX_INCIDENT_DETAIL_LENGTH - 1).join("")}…`;
}

function getPositiveSafeInt(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0
    ? value
    : null;
}

function extractTitleFromData(
  data: Readonly<Record<string, unknown>> | null | undefined,
  titleField: FieldDef | null,
): string | null {
  if (data === null || data === undefined || titleField === null) {
    return null;
  }
  const rawTitle = data[titleField.name];
  if (typeof rawTitle === "string" && rawTitle.trim().length > 0) {
    return rawTitle.trim();
  }
  return null;
}

function getEventRecordTitle(
  event: ChangeEventDTO,
  titleField: FieldDef | null,
  recordsByKey: ReadonlyMap<string, RecordDTO>,
): string {
  const recordKey =
    typeof event.record_key === "string" && event.record_key.trim().length > 0
      ? event.record_key.trim()
      : null;
  const matchedRecord =
    recordKey !== null ? recordsByKey.get(recordKey) : undefined;

  if (event.kind === "gone") {
    const fromBefore = extractTitleFromData(event.before, titleField);
    if (fromBefore !== null) {
      return fromBefore;
    }
    if (matchedRecord !== undefined) {
      const fromRecord = extractTitleFromData(matchedRecord.data, titleField);
      if (fromRecord !== null) {
        return fromRecord;
      }
    }
    const fromAfter = extractTitleFromData(event.after, titleField);
    if (fromAfter !== null) {
      return fromAfter;
    }
    return matchedRecord !== undefined
      ? getRecordTitle(matchedRecord, titleField)
      : (recordKey ?? "Kayıt");
  }

  const fromAfter = extractTitleFromData(event.after, titleField);
  if (fromAfter !== null) {
    return fromAfter;
  }
  const fromBefore = extractTitleFromData(event.before, titleField);
  if (fromBefore !== null) {
    return fromBefore;
  }
  if (matchedRecord !== undefined) {
    return getRecordTitle(matchedRecord, titleField);
  }
  return recordKey ?? "Kayıt";
}

function getGroupMetaLabel(group: RunEventGroup): string {
  if (group.events.length === 1) {
    const onlyEvent = group.events[0];
    if (onlyEvent?.kind === "bulk_summary") {
      return "Toplu yenileme";
    }
    if (onlyEvent?.kind === "incident") {
      return getIncidentReason(onlyEvent) === "manual_rebaseline"
        ? "Başlangıç yenileme"
        : "Olay";
    }
  }
  return `${formatCountTr(group.events.length)} değişiklik`;
}

function renderNewEventFields(
  event: ChangeEventDTO,
  columns: DerivedTableColumns,
): ReactNode | null {
  const data = event.after;
  if (data === null || data === undefined || columns.columns.length === 0) {
    return null;
  }

  const entries: Array<{
    readonly name: string;
    readonly label: string;
    readonly value: string;
    readonly isTabular: boolean;
  }> = [];

  for (const column of columns.columns) {
    const rawValue = data[column.name];
    if (rawValue === null || rawValue === undefined) {
      continue;
    }
    const formatted = formatFieldValue(rawValue, column.field);
    if (formatted === "—") {
      continue;
    }
    entries.push({
      name: column.name,
      label: column.label,
      value: formatted,
      isTabular:
        column.align === "right" || column.field.type === "date",
    });
  }

  if (entries.length === 0) {
    return null;
  }

  return (
    <span className="feed-fields">
      {entries.map((entry) => (
        <span key={entry.name} className="feed-field">
          <span className="feed-field-label">{entry.label}</span>{" "}
          <span
            className={
              entry.isTabular ? "feed-field-val num" : "feed-field-val"
            }
          >
            {entry.value}
          </span>
        </span>
      ))}
    </span>
  );
}

function renderChangedFieldDiffs(
  event: ChangeEventDTO,
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
): ReactNode {
  const seen = new Set<string>();
  const fieldsToRender: string[] = [];

  for (const fieldName of event.changed_fields) {
    if (seen.has(fieldName)) {
      continue;
    }
    const schemaDef = schemaFieldMap.get(fieldName);
    if (schemaDef !== undefined && !schemaDef.track_changes) {
      continue;
    }
    seen.add(fieldName);
    fieldsToRender.push(fieldName);
  }

  if (fieldsToRender.length === 0) {
    return <p className="feed-note">Kayıt güncellendi</p>;
  }

  return (
    <div className="feed-diffs">
      {fieldsToRender.map((fieldName) => {
        const fieldDef: FieldDef = schemaFieldMap.get(fieldName) ?? {
          name: fieldName,
          type: "str",
          required: false,
          track_changes: true,
        };
        const label = getFieldLabel(fieldDef);
        const isTabular =
          fieldDef.type === "int" ||
          fieldDef.type === "float" ||
          fieldDef.type === "date";
        const afterFormatted = formatFieldValue(
          event.after?.[fieldName],
          fieldDef,
        );

        if (event.before === null || event.before === undefined) {
          return (
            <div
              key={fieldName}
              className="feed-diff-item"
              data-field-diff={fieldName}
            >
              <span className="feed-field-label">{label}</span>{" "}
              <strong className={isTabular ? "diff-new num" : "diff-new"}>
                {afterFormatted}
              </strong>
            </div>
          );
        }

        const beforeFormatted = formatFieldValue(
          event.before[fieldName],
          fieldDef,
        );

        return (
          <div
            key={fieldName}
            className="feed-diff-item"
            data-field-diff={fieldName}
          >
            <span className="feed-field-label">{label}</span>{" "}
            <span className={isTabular ? "diff-inline num" : "diff-inline"}>
              <del className="diff-old">{beforeFormatted}</del>{" "}
              <span className="diff-arrow" aria-hidden="true">
                →
              </span>{" "}
              <strong className="diff-new">{afterFormatted}</strong>
            </span>
          </div>
        );
      })}
    </div>
  );
}

function renderRecordEvent(
  event: ChangeEventDTO,
  columns: DerivedTableColumns,
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
  recordsByKey: ReadonlyMap<string, RecordDTO>,
  feedbackContext: ChangeFeedFeedbackContext | null,
  now?: Date,
): ReactNode {
  const title = getEventRecordTitle(event, columns.titleField, recordsByKey);
  const rawRecordKey =
    typeof event.record_key === "string" && event.record_key.trim().length > 0
      ? event.record_key
      : null;
  const recordKey = rawRecordKey !== null ? rawRecordKey.trim() : null;
  const showRecordKey = recordKey !== null && recordKey !== title;

  let kindGlyph: ReactNode;
  let kindLabel: string;
  let kindClass: string;
  let itemModifier: string;

  switch (event.kind) {
    case "new":
      kindGlyph = <span className="diff-dot" aria-hidden="true" />;
      kindLabel = "Yeni";
      kindClass = "feed-kind feed-kind--new";
      itemModifier = "feed-item--new";
      break;
    case "changed":
      kindGlyph = <ArrowRightIcon />;
      kindLabel = "Değişti";
      kindClass = "feed-kind feed-kind--changed";
      itemModifier = "feed-item--changed";
      break;
    case "gone":
      kindGlyph = <MinusCircleIcon />;
      kindLabel = "Kalktı";
      kindClass = "feed-kind feed-kind--gone";
      itemModifier = "feed-item--gone";
      break;
    default:
      return null;
  }

  const newEventFields =
    event.kind === "new" ? renderNewEventFields(event, columns) : null;

  return (
    <li
      key={event.event_id}
      className={`feed-item ${itemModifier}`}
      data-event-id={event.event_id}
      data-event-kind={event.kind}
      data-record-key={recordKey ?? undefined}
    >
      <div className="feed-row">
        <span className={kindClass}>
          {kindGlyph}
          <span>{kindLabel}</span>
        </span>

        <div className="feed-body">
          <div className="feed-title-row">
            {event.kind === "gone" ? (
              <s className="feed-title feed-title--gone">{title}</s>
            ) : (
              <strong className="feed-title">{title}</strong>
            )}
          </div>

          {event.kind === "new" && (showRecordKey || newEventFields !== null) ? (
            <div className="feed-meta">
              {showRecordKey ? (
                <span className="feed-key num">{recordKey}</span>
              ) : null}
              {newEventFields}
            </div>
          ) : null}

          {event.kind === "changed" ? (
            <>
              {showRecordKey ? (
                <div className="feed-meta">
                  <span className="feed-key num">{recordKey}</span>
                </div>
              ) : null}
              {renderChangedFieldDiffs(event, schemaFieldMap)}
            </>
          ) : null}

          {event.kind === "gone" ? (
            <div className="feed-meta">
              {showRecordKey ? (
                <span className="feed-key num">{recordKey}</span>
              ) : null}
              <span className="feed-note">Sayfada artık yok</span>
            </div>
          ) : null}

          {feedbackContext !== null && rawRecordKey !== null ? (
            <div className="feed-item-feedback">
              <FeedbackControls
                sourceId={event.source_id}
                recordKey={rawRecordKey}
                radarId={feedbackContext.sourceRadarId}
                eventId={event.event_id}
                briefId={null}
                feedback={
                  feedbackContext.feedbackByKey[
                    makeFeedbackKey(event.source_id, rawRecordKey)
                  ] ?? null
                }
                busy={feedbackContext.feedbackBusy}
                onSubmit={feedbackContext.onSubmitFeedback}
                onDelete={feedbackContext.onDeleteFeedback}
              />
            </div>
          ) : null}
        </div>

        <time className="feed-time num" dateTime={event.created_at}>
          {formatTimestampTr(event.created_at, now)}
        </time>
      </div>
    </li>
  );
}

function renderBulkSummaryEvent(
  event: ChangeEventDTO,
  onOpenRecords: () => void,
  now?: Date,
): ReactNode {
  const counts = parseBulkSummaryCounts(event);
  const parts = [
    `${formatCountTr(counts.goneCount)} kayıt kalktı`,
    `${formatCountTr(counts.newCount)} yeni kayıt geldi`,
  ];
  if (counts.changedCount > 0) {
    parts.push(`${formatCountTr(counts.changedCount)} kayıt değişti`);
  }
  const summaryLine = `${parts.join(", ")}. Tek değişiklik olarak bildirildi.`;

  return (
    <li
      key={event.event_id}
      className="feed-item feed-item--bulk"
      data-event-id={event.event_id}
      data-event-kind="bulk_summary"
    >
      <div className="feed-bulk-card">
        <span className="feed-kind feed-kind--bulk">
          <LayersIcon />
          <span>Toplu</span>
        </span>

        <div className="feed-body">
          <strong className="feed-title">Dönem listesi yenilendi</strong>
          <p className="feed-detail num">{summaryLine}</p>
          <time className="feed-time num" dateTime={event.created_at}>
            {formatTimestampTr(event.created_at, now)}
          </time>
        </div>

        <div className="feed-actions">
          <button
            type="button"
            className="btn quiet"
            onClick={onOpenRecords}
          >
            Kayıtları gör
          </button>
        </div>
      </div>
    </li>
  );
}

function renderManualRebaselineEvent(
  event: ChangeEventDTO,
  now?: Date,
): ReactNode {
  const { archivedCount, newBaselineCount } =
    parseManualRebaselineCounts(event);
  const summaryLine = `${formatCountTr(archivedCount)} eski kayıt arşivlendi, ${formatCountTr(newBaselineCount)} kayıt yeni başlangıç noktası olarak kaydedildi.`;

  return (
    <li
      key={event.event_id}
      className="feed-item feed-item--rebaseline"
      data-event-id={event.event_id}
      data-event-kind="manual-rebaseline"
    >
      <div className="feed-row feed-rebaseline-row">
        <span className="feed-kind feed-kind--info">
          <FlagIcon />
          <span>Bilgi</span>
        </span>

        <div className="feed-body">
          <strong className="feed-title">Başlangıç listesi yenilendi</strong>
          <p className="feed-detail num">{summaryLine}</p>
        </div>

        <time className="feed-time num" dateTime={event.created_at}>
          {formatTimestampTr(event.created_at, now)}
        </time>
      </div>
    </li>
  );
}

function renderIncidentEvent(
  event: ChangeEventDTO,
  now?: Date,
): ReactNode {
  const reason = getIncidentReason(event);
  if (reason === "manual_rebaseline") {
    return renderManualRebaselineEvent(event, now);
  }

  // p6 / D1: Never render raw English/LLM diagnostic `after.detail` for repair incidents.
  const isRepairIncident =
    reason === "repair_exhausted" || reason === "repair_budget_exhausted";
  const detailText = isRepairIncident
    ? null
    : sanitizeSingleLineDetail(event.after?.["detail"]);

  let heading: string;
  let description: string;

  switch (reason) {
    case "key_drift":
      heading = "Sitedeki tüm kayıt kimlikleri birden değişti.";
      description =
        "İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık; değişiklikler uygulanmadı ve bildirim gitmedi. Önceki kayıtlar korunuyor. Site eski kimliklere döndüğünde bir sonraki kontrol kaynağı yeniden sağlıklı yapar; kimlikler kalıcı olarak değiştiyse güncel listeyi yeni başlangıç noktası olarak kaydedebilirsiniz.";
      break;
    case "consecutive_suspect_escalation": {
      const escalationCount =
        getPositiveSafeInt(event.after?.["consecutive_suspect_runs"]) ??
        DEFAULT_SUSPECT_ESCALATION_THRESHOLD;
      heading = `Üst üste ${formatCountTr(escalationCount)} şüpheli kontrolde geçerli kayıt alınamadı.`;
      description =
        'Kaynak "İlgilenmeniz gerekiyor" durumuna geçti. Fark hesaplaması atlandı ve bildirim gönderilmedi; önceki kayıtlar korunuyor. Sayfa beklenen yapıya döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar.';
      break;
    }
    case "repair_exhausted":
      heading = "Otomatik onarım tamamlanamadı.";
      description =
        'Çıkarıcı otomatik onarım denemelerinde düzeltilemediği için kaynak "İlgilenmeniz gerekiyor" durumuna geçti. Fark hesaplaması atlandı ve bildirim gönderilmedi; önceki kayıtlar korunuyor.';
      break;
    case "repair_budget_exhausted":
      heading = "Günlük otomatik onarım sınırına ulaşıldı.";
      description =
        'Günlük onarım hakkı dolduğu için yeni otomatik onarım başlatılmadı ve kaynak "İlgilenmeniz gerekiyor" durumuna geçti. Önceki kayıtlar korunuyor.';
      break;
    case "unknown":
      heading = "Bu kaynak ilgilenmenizi gerektiriyor.";
      description =
        "Son kontrolde beklenen kayıtlar doğrulanamadığı için değişiklikler uygulanmadı; önceki kayıtlar korunuyor. Sayfa beklenen yapıya döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar.";
      break;
  }

  return (
    <li
      key={event.event_id}
      className="feed-item feed-item--incident"
      data-event-id={event.event_id}
      data-event-kind="incident"
      data-incident-reason={reason}
    >
      <div className="feed-row feed-incident-row">
        <span className="feed-kind feed-kind--incident">
          <AlertOctagonIcon />
          <span>Olay</span>
        </span>

        <div className="feed-body">
          <p className="feed-incident-copy">
            <strong className="feed-title">{heading}</strong> {description}
          </p>
          {detailText !== null ? (
            <code className="feed-incident-detail">{detailText}</code>
          ) : null}
        </div>

        <time className="feed-time num" dateTime={event.created_at}>
          {formatTimestampTr(event.created_at, now)}
        </time>
      </div>
    </li>
  );
}

function renderLoadMoreControl(
  hasMore: boolean,
  isLoadingMore: boolean,
  onLoadMore: (() => void) | undefined,
): ReactNode | null {
  if (!hasMore || onLoadMore === undefined) {
    return null;
  }

  return (
    <div className="feed-footer">
      <div className="load-more">
        <button
          type="button"
          className="btn quiet"
          onClick={onLoadMore}
          disabled={isLoadingMore}
          aria-busy={isLoadingMore}
        >
          {isLoadingMore ? "Yükleniyor…" : "Daha fazla yükle"}
        </button>
      </div>
    </div>
  );
}

export function ChangeFeed({
  detail,
  events,
  records,
  onOpenRecords,
  hasMore = false,
  isLoadingMore = false,
  onLoadMore,
  sourceRadarId,
  feedbackByKey,
  feedbackBusy = false,
  onSubmitFeedback,
  onDeleteFeedback,
  now,
}: ChangeFeedProps) {
  const feedbackContext: ChangeFeedFeedbackContext | null =
    feedbackByKey !== undefined &&
    onSubmitFeedback !== undefined &&
    onDeleteFeedback !== undefined
      ? {
          sourceRadarId: sourceRadarId ?? detail.radar_id ?? null,
          feedbackByKey,
          feedbackBusy,
          onSubmitFeedback,
          onDeleteFeedback,
        }
      : null;
  const loadMoreControl = renderLoadMoreControl(
    hasMore,
    isLoadingMore,
    onLoadMore,
  );

  if (events.length === 0) {
    if (detail.baseline_established) {
      return (
        <section className="feed" aria-label="Değişiklik akışı">
          <div className="empty-state feed-empty" data-empty="silent-baseline">
            <span className="empty-state-icon">
              <FlagIcon />
            </span>
            <p className="empty-state-body">
              <strong>Henüz değişiklik yok.</strong> İlk kontrolde{" "}
              <span className="num">
                {formatCountTr(detail.active_record_count)}
              </span>{" "}
              kayıt başlangıç listesi olarak kaydedildi ve bildirim gönderilmedi.
              Bundan sonra değişen her şey burada görünür.
            </p>
          </div>
          {loadMoreControl}
        </section>
      );
    }

    const hasRunBefore =
      typeof detail.last_run_at === "string" &&
      detail.last_run_at.trim().length > 0;

    return (
      <section className="feed" aria-label="Değişiklik akışı">
        <div className="empty-state feed-empty" data-empty="pre-first-run">
          <span className="empty-state-icon">
            <InboxIcon />
          </span>
          <p className="empty-state-body">
            {hasRunBefore ? (
              <>
                <strong>Başlangıç listesi henüz oluşmadı.</strong> İlk başarılı
                kontrol başlangıç listesini sessizce kaydeder; değişiklikler
                sonraki kontrollerden itibaren burada görünür.
              </>
            ) : (
              <>
                <strong>Henüz kontrol yapılmadı.</strong> İlk kontrol başlangıç
                listesini sessizce kaydeder; değişiklikler ilk kontrolden sonra
                burada görünür.
              </>
            )}
          </p>
        </div>
        {loadMoreControl}
      </section>
    );
  }

  const columns = deriveTableColumns(detail.record_schema, detail.record_key);
  const schemaFieldMap = new Map<string, FieldDef>();
  for (const field of detail.record_schema?.fields ?? []) {
    schemaFieldMap.set(field.name, field);
  }

  const recordsByKey = new Map<string, RecordDTO>();
  if (records !== undefined) {
    for (const record of records) {
      recordsByKey.set(record.record_key, record);
    }
  }

  const groups = groupEventsByRun(events);

  return (
    <section className="feed" aria-label="Değişiklik akışı">
      {groups.map((group) => (
        <div
          key={group.runId}
          className="feed-group"
          data-run-id={group.runId}
        >
          <div className="feed-group-head">
            <time className="feed-group-time num" dateTime={group.createdAt}>
              {formatRunHeadingTimestamp(group.createdAt, now)}
            </time>
            <span className="feed-group-meta num">
              {getGroupMetaLabel(group)}
            </span>
          </div>

          <ul className="feed-list">
            {group.events.map((event) => {
              switch (event.kind) {
                case "new":
                case "changed":
                case "gone":
                  return renderRecordEvent(
                    event,
                    columns,
                    schemaFieldMap,
                    recordsByKey,
                    feedbackContext,
                    now,
                  );
                case "bulk_summary":
                  return renderBulkSummaryEvent(event, onOpenRecords, now);
                case "incident":
                  return renderIncidentEvent(event, now);
              }
            })}
          </ul>
        </div>
      ))}

      {loadMoreControl}
    </section>
  );
}
