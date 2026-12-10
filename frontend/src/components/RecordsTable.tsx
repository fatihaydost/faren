import type { ReactNode } from "react";

import {
  formatDateTr,
  formatFieldValue,
  formatTimestampTr,
} from "../lib/format";
import {
  deriveTableColumns,
  getRecordTitle,
  getRecordUrl,
  type DerivedTableColumns,
  type FieldDef,
  type LatestRunDiffs,
  type RecordDTO,
  type RecordLatestDiff,
  type RecordsFilterMode,
  type SourceDetailDTO,
  type SourceOperationalState,
  type TableColumn,
} from "../lib/recordView";
import {
  ArrowRightIcon,
  ClockIcon,
  ExternalLinkIcon,
  InboxIcon,
  MinusCircleIcon,
  RefreshIcon,
  SearchIcon,
} from "./Icons";

export interface RecordsTableProps {
  readonly detail: SourceDetailDTO;
  readonly records: readonly RecordDTO[];
  readonly latestRunDiffs: LatestRunDiffs;
  readonly operationalState: SourceOperationalState;
  readonly isStale?: boolean;
  readonly hasActiveFilter?: boolean;
  readonly filterMode?: RecordsFilterMode;
  readonly searchQuery?: string;
  readonly onClearFilters?: () => void;
  readonly hasMore?: boolean;
  readonly isLoadingMore?: boolean;
  readonly onLoadMore?: () => void;
  readonly isRunning?: boolean;
  readonly onTriggerRun?: () => void;
  readonly now?: Date;
}

interface RowPresentation {
  readonly record: RecordDTO;
  readonly title: string;
  readonly safeUrl: string | null;
  readonly latestDiff: RecordLatestDiff | null;
  readonly isGone: boolean;
  readonly hasMarkAccent: boolean;
  readonly urlChanged: boolean;
}

function deriveRowPresentation(
  record: RecordDTO,
  columns: DerivedTableColumns,
  showLatestDiffs: boolean,
  latestRunDiffs: LatestRunDiffs,
): RowPresentation {
  const title = getRecordTitle(record, columns.titleField);
  const safeUrl = getRecordUrl(record, columns.urlField);
  const latestDiff = showLatestDiffs
    ? (latestRunDiffs.byRecordKey[record.record_key] ?? null)
    : null;
  const isGone = record.status === "gone" || latestDiff?.kind === "gone";
  const hasMarkAccent =
    !isGone && (latestDiff?.kind === "new" || latestDiff?.kind === "changed");
  const urlChanged =
    !isGone &&
    latestDiff?.kind === "changed" &&
    columns.urlField !== null &&
    latestDiff.changedFields.includes(columns.urlField.name);

  return {
    record,
    title,
    safeUrl,
    latestDiff,
    isGone,
    hasMarkAccent,
    urlChanged,
  };
}

function getFieldAfterValue(
  fieldName: string,
  latestDiff: RecordLatestDiff,
  fallbackValue: unknown,
): unknown {
  if (
    latestDiff.after !== null &&
    Object.prototype.hasOwnProperty.call(latestDiff.after, fieldName)
  ) {
    return latestDiff.after[fieldName];
  }
  return fallbackValue;
}

function renderFieldDiffValue(
  field: FieldDef,
  latestDiff: RecordLatestDiff,
  currentValue: unknown,
): ReactNode {
  const afterRaw = getFieldAfterValue(field.name, latestDiff, currentValue);
  const afterFormatted = formatFieldValue(afterRaw, field);

  if (latestDiff.before === null) {
    return <strong className="diff-new">{afterFormatted}</strong>;
  }

  const beforeFormatted = formatFieldValue(
    latestDiff.before[field.name],
    field,
  );
  if (beforeFormatted === afterFormatted) {
    return afterFormatted;
  }

  return (
    <span className="diff-inline" data-field-diff={field.name}>
      <del className="diff-old">{beforeFormatted}</del>{" "}
      <span className="diff-arrow" aria-hidden="true">
        →
      </span>{" "}
      <strong className="diff-new">{afterFormatted}</strong>
    </span>
  );
}

function renderRowTitle(
  row: RowPresentation,
  titleField: FieldDef | null,
): ReactNode {
  if (row.isGone) {
    return <s className="row-title row-title--gone">{row.title}</s>;
  }

  if (
    titleField !== null &&
    row.latestDiff?.kind === "changed" &&
    row.latestDiff.changedFields.includes(titleField.name)
  ) {
    return (
      <span className="row-title">
        {renderFieldDiffValue(
          titleField,
          row.latestDiff,
          row.record.data[titleField.name],
        )}
      </span>
    );
  }

  return <span className="row-title">{row.title}</span>;
}

function renderRowStateBadge(row: RowPresentation): ReactNode | null {
  if (row.isGone) {
    return (
      <span className="row-state row-state--gone">
        <MinusCircleIcon />
        <span>Kalktı</span>
      </span>
    );
  }

  if (row.latestDiff?.kind === "new") {
    return (
      <span className="row-state row-state--new">
        <span className="diff-dot" aria-hidden="true" />
        <span>Yeni</span>
      </span>
    );
  }

  if (row.latestDiff?.kind === "changed") {
    return (
      <span className="row-state row-state--changed">
        <ArrowRightIcon />
        <span>Değişti</span>
      </span>
    );
  }

  return null;
}

function renderRowPrimaryBlock(
  row: RowPresentation,
  columns: DerivedTableColumns,
): ReactNode {
  const stateBadge = renderRowStateBadge(row);
  const showRecordKey =
    columns.titleField !== null || row.title !== row.record.record_key;

  return (
    <div className="row-primary">
      {renderRowTitle(row, columns.titleField)}
      {showRecordKey || stateBadge !== null ? (
        <div className="row-meta">
          {showRecordKey ? (
            <span className="row-key num">{row.record.record_key}</span>
          ) : null}
          {showRecordKey && stateBadge !== null ? " " : null}
          {stateBadge}
        </div>
      ) : null}
    </div>
  );
}

function isColumnChanged(row: RowPresentation, column: TableColumn): boolean {
  return (
    !row.isGone &&
    row.latestDiff?.kind === "changed" &&
    row.latestDiff.changedFields.includes(column.name)
  );
}

function renderColumnValue(row: RowPresentation, column: TableColumn): ReactNode {
  const currentValue = row.record.data[column.name];

  if (isColumnChanged(row, column) && row.latestDiff !== null) {
    return renderFieldDiffValue(column.field, row.latestDiff, currentValue);
  }

  return formatFieldValue(currentValue, column.field);
}

function renderExternalLink(row: RowPresentation): ReactNode | null {
  if (row.safeUrl === null) {
    return null;
  }

  return (
    <a
      className={row.urlChanged ? "icon-link icon-link--changed" : "icon-link"}
      href={row.safeUrl}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={`${row.title} bağlantısını yeni sekmede aç`}
    >
      <ExternalLinkIcon />
    </a>
  );
}

function getRowModifierClass(
  base: "row" | "card",
  row: RowPresentation,
): string {
  if (row.isGone) {
    return `${base} ${base}--gone`;
  }
  if (row.latestDiff?.kind === "new") {
    return `${base} ${base}--new`;
  }
  if (row.latestDiff?.kind === "changed") {
    return `${base} ${base}--changed`;
  }
  return base;
}

function renderEmptyFilterMessage(
  searchQuery: string | undefined,
  filterMode: RecordsFilterMode | undefined,
  hasMore: boolean,
): { readonly title: string; readonly detail: string } {
  if (typeof searchQuery === "string" && searchQuery.trim().length > 0) {
    return hasMore
      ? {
          title: "Yüklenen kayıtlar içinde aramanızla eşleşen kayıt yok.",
          detail:
            "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi temizleyin.",
        }
      : {
          title: "Aramanızla eşleşen kayıt yok.",
          detail: "Farklı bir anahtar kelime deneyin veya filtreyi temizleyin.",
        };
  }

  if (filterMode === "changed") {
    return hasMore
      ? {
          title: "Yüklenen kayıtlar içinde son kontrolde değişen kayıt yok.",
          detail:
            "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi Tümü olarak değiştirin.",
        }
      : {
          title: "Son kontrolde değişen kayıt yok.",
          detail: "Tüm kayıtları görmek için filtreyi Tümü olarak değiştirin.",
        };
  }

  if (filterMode === "gone") {
    return hasMore
      ? {
          title: "Yüklenen kayıtlar içinde kalkan kayıt yok.",
          detail:
            "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi Tümü olarak değiştirin.",
        }
      : {
          title: "Kalkan kayıt yok.",
          detail: "Tüm kayıtları görmek için filtreyi Tümü olarak değiştirin.",
        };
  }

  return hasMore
    ? {
        title: "Yüklenen kayıtlar içinde bu filtreyle eşleşen kayıt yok.",
        detail:
          "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi temizleyin.",
      }
    : {
        title: "Bu filtreyle eşleşen kayıt yok.",
        detail: "Tüm kayıtları görmek için filtreyi temizleyin.",
      };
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
  );
}

function renderStaleFooter(
  lastHealthyAt: string | null,
  now?: Date,
): ReactNode {
  return (
    <p className="stale-note" role="status" data-stale-footer="true">
      <ClockIcon />
      <span>
        {lastHealthyAt !== null ? (
          <>
            Bu kayıtlar{" "}
            <time dateTime={lastHealthyAt}>
              {formatTimestampTr(lastHealthyAt, now)}
            </time>{" "}
            itibarıyla son sağlıklı kontrolden
          </>
        ) : (
          "Bu kayıtlar son sağlıklı kontrolden"
        )}
      </span>
    </p>
  );
}

export function RecordsTable({
  detail,
  records,
  latestRunDiffs,
  operationalState,
  isStale,
  hasActiveFilter = false,
  filterMode,
  searchQuery,
  onClearFilters,
  hasMore = false,
  isLoadingMore = false,
  onLoadMore,
  isRunning = false,
  onTriggerRun,
  now,
}: RecordsTableProps) {
  const effectiveIsStale =
    Boolean(isStale) || operationalState.isStale || detail.is_stale;

  const lastHealthyAt =
    typeof operationalState.lastHealthyAt === "string" &&
    operationalState.lastHealthyAt.trim().length > 0
      ? operationalState.lastHealthyAt
      : typeof detail.last_healthy_at === "string" &&
          detail.last_healthy_at.trim().length > 0
        ? detail.last_healthy_at
        : null;

  const isFilteredEmpty =
    hasActiveFilter ||
    (typeof searchQuery === "string" && searchQuery.trim().length > 0) ||
    (filterMode !== undefined && filterMode !== "all");

  if (records.length === 0) {
    if (operationalState.isPreFirstRun) {
      const canTriggerRun =
        onTriggerRun !== undefined && detail.graduation_state !== "exploring";
      return (
        <section className="records-section" aria-label="Kayıt listesi">
          <div className="empty-state" data-empty="pre-first-run">
            <span className="empty-state-icon">
              <InboxIcon />
            </span>
            <p className="empty-state-body">
              <strong>Bu kaynakta henüz kayıt yok.</strong> İlk kontrol
              sayfadaki listeyi başlangıç olarak kaydeder, bildirim göndermez.
            </p>
            {canTriggerRun ? (
              <button
                type="button"
                className="btn primary"
                onClick={onTriggerRun}
                disabled={isRunning}
                aria-busy={isRunning}
              >
                <RefreshIcon className={isRunning ? "spin" : undefined} />
                <span>
                  {isRunning ? "Kontrol ediliyor…" : "Şimdi kontrol et"}
                </span>
              </button>
            ) : null}
          </div>
        </section>
      );
    }

    if (isFilteredEmpty) {
      const emptyCopy = renderEmptyFilterMessage(
        searchQuery,
        filterMode,
        hasMore,
      );
      const loadMoreControl = renderLoadMoreControl(
        hasMore,
        isLoadingMore,
        onLoadMore,
      );

      return (
        <section className="records-section" aria-label="Kayıt listesi">
          <div className="empty-state" data-empty="no-match">
            <span className="empty-state-icon">
              <SearchIcon />
            </span>
            <p className="empty-state-body">
              <strong>{emptyCopy.title}</strong> {emptyCopy.detail}
            </p>
            {onClearFilters !== undefined ? (
              <button
                type="button"
                className="btn quiet"
                onClick={onClearFilters}
              >
                Filtreyi temizle
              </button>
            ) : null}
          </div>
          {loadMoreControl !== null ? (
            <div className="table-footer">{loadMoreControl}</div>
          ) : null}
        </section>
      );
    }

    return (
      <section className="records-section" aria-label="Kayıt listesi">
        <div className="empty-state" data-empty="empty">
          <span className="empty-state-icon">
            <InboxIcon />
          </span>
          <p className="empty-state-body">
            <strong>Bu kaynakta gösterilecek kayıt yok.</strong> Yeni bir
            kontrol yapıldığında kayıtlar burada listelenir.
          </p>
        </div>
        {effectiveIsStale ? (
          <div className="table-footer">
            {renderStaleFooter(lastHealthyAt, now)}
          </div>
        ) : null}
      </section>
    );
  }

  const columns = deriveTableColumns(detail.record_schema, detail.record_key);
  const showFirstSeenColumn = !columns.columns.some(
    (column) => column.name === "first_seen",
  );
  const showLatestDiffs =
    latestRunDiffs.isFromLatestRun &&
    !latestRunDiffs.latestBulkSummaryFromLatestRun &&
    !latestRunDiffs.latestIncidentFromLatestRun;

  const rows = records.map((record) =>
    deriveRowPresentation(record, columns, showLatestDiffs, latestRunDiffs),
  );

  const loadMoreControl = renderLoadMoreControl(
    hasMore,
    isLoadingMore,
    onLoadMore,
  );
  const showFooter = effectiveIsStale || loadMoreControl !== null;

  return (
    <section className="records-section" aria-label="Kayıt listesi">
      <div className="tbl-wrap">
        <table className="tbl">
          <thead>
            <tr>
              <th scope="col">{columns.titleLabel}</th>
              {columns.columns.map((column) => (
                <th
                  key={column.name}
                  scope="col"
                  className={column.align === "right" ? "col-num num" : undefined}
                >
                  {column.label}
                </th>
              ))}
              {showFirstSeenColumn ? (
                <th scope="col" className="col-seen">
                  İlk görülme
                </th>
              ) : null}
              {columns.urlField !== null ? (
                <th scope="col" className="col-action">
                  <span className="sr-only">Bağlantı</span>
                </th>
              ) : null}
            </tr>
          </thead>

          <tbody>
            {rows.map((row) => (
              <tr
                key={row.record.record_key}
                className={getRowModifierClass("row", row)}
                data-record-key={row.record.record_key}
                data-status={row.record.status}
                data-diff={row.latestDiff?.kind}
                data-accent={row.hasMarkAccent ? "mark" : undefined}
              >
                <td className="col-title">
                  {renderRowPrimaryBlock(row, columns)}
                </td>

                {columns.columns.map((column) => {
                  const isNumeric = column.align === "right";
                  const isTabular = isNumeric || column.field.type === "date";
                  const changed = isColumnChanged(row, column);
                  const cellClasses = [
                    isNumeric ? "col-num" : "",
                    isTabular ? "num" : "",
                    changed ? "cell-changed" : "",
                  ]
                    .filter((name) => name.length > 0)
                    .join(" ");

                  return (
                    <td
                      key={column.name}
                      className={cellClasses.length > 0 ? cellClasses : undefined}
                    >
                      {renderColumnValue(row, column)}
                    </td>
                  );
                })}

                {showFirstSeenColumn ? (
                  <td className="col-seen num">
                    {row.record.first_seen.trim().length > 0 ? (
                      <time dateTime={row.record.first_seen}>
                        {formatDateTr(row.record.first_seen)}
                      </time>
                    ) : (
                      "—"
                    )}
                  </td>
                ) : null}

                {columns.urlField !== null ? (
                  <td className="col-action">{renderExternalLink(row)}</td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <ul className="cards" aria-label="Kayıt listesi (mobil)">
        {rows.map((row) => (
          <li
            key={row.record.record_key}
            className={getRowModifierClass("card", row)}
            data-record-key={row.record.record_key}
            data-status={row.record.status}
            data-diff={row.latestDiff?.kind}
            data-accent={row.hasMarkAccent ? "mark" : undefined}
          >
            <div className="card-head">
              <div className="card-title-block">
                {renderRowPrimaryBlock(row, columns)}
              </div>
              {columns.urlField !== null ? renderExternalLink(row) : null}
            </div>

            {columns.columns.length > 0 ? (
              <dl className="card-fields">
                {columns.columns.map((column) => {
                  const isNumeric = column.align === "right";
                  const isTabular = isNumeric || column.field.type === "date";
                  const changed = isColumnChanged(row, column);
                  const valueClasses = [
                    "card-field-value",
                    isTabular ? "num" : "",
                    changed ? "cell-changed" : "",
                  ]
                    .filter((name) => name.length > 0)
                    .join(" ");

                  return (
                    <div
                      key={column.name}
                      className={
                        isNumeric
                          ? "card-field card-field--num"
                          : "card-field"
                      }
                    >
                      <dt className="card-field-label">{column.label}</dt>
                      <dd className={valueClasses}>
                        {renderColumnValue(row, column)}
                      </dd>
                    </div>
                  );
                })}
              </dl>
            ) : null}
          </li>
        ))}
      </ul>

      {showFooter ? (
        <div className="table-footer">
          {effectiveIsStale ? renderStaleFooter(lastHealthyAt, now) : null}
          {loadMoreControl}
        </div>
      ) : null}
    </section>
  );
}
