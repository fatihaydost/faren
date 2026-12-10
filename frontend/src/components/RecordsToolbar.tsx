import { Fragment, useId, type ReactNode } from "react";

import { formatTimestampTr } from "../lib/format";
import {
  filterRecords,
  formatLatestRunSummaryTr,
  type LatestRunDiffs,
  type RecordDTO,
  type RecordsFilterMode,
} from "../lib/recordView";
import {
  ArrowRightIcon,
  ClockIcon,
  MinusCircleIcon,
  SearchIcon,
} from "./Icons";

export interface RecordsFilterCounts {
  readonly all: number;
  readonly changed: number;
  readonly gone: number;
}

export interface RecordsToolbarProps {
  readonly query: string;
  readonly onQueryChange: (query: string) => void;
  readonly filter: RecordsFilterMode;
  readonly onFilterChange: (filter: RecordsFilterMode) => void;
  readonly counts: RecordsFilterCounts;
  readonly latestRunDiffs: LatestRunDiffs;
  readonly onOpenChanges: () => void;
  readonly hasMoreRecords?: boolean;
  readonly loadedCount?: number;
  readonly totalCount?: number;
  readonly searchPlaceholder?: string;
  readonly now?: Date;
}

interface FilterOption {
  readonly mode: RecordsFilterMode;
  readonly label: string;
}

interface SummaryPart {
  readonly kind: "new" | "changed" | "gone";
  readonly glyph: ReactNode;
  readonly label: string;
}

const FILTER_OPTIONS: readonly FilterOption[] = [
  { mode: "all", label: "Tümü" },
  { mode: "changed", label: "Değişenler" },
  { mode: "gone", label: "Kalkanlar" },
];

const TR_COUNT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

const DEFAULT_SEARCH_PLACEHOLDER = "Kayıt ara";

/**
 * Computes loaded-page segmented filter counts consistent with filterRecords and C1.
 */
export function deriveRecordsFilterCounts(
  records: readonly RecordDTO[],
  latestRunDiffs: LatestRunDiffs,
): RecordsFilterCounts {
  const changed = filterRecords(records, {
    query: "",
    filter: "changed",
    latestRunDiffs,
  }).length;
  const gone = filterRecords(records, {
    query: "",
    filter: "gone",
    latestRunDiffs,
  }).length;

  return {
    all: records.length,
    changed,
    gone,
  };
}

function buildSummaryParts(latestRunDiffs: LatestRunDiffs): SummaryPart[] {
  const { summary } = latestRunDiffs;
  const parts: SummaryPart[] = [];

  if (summary.newCount > 0) {
    parts.push({
      kind: "new",
      glyph: <span className="diff-dot" aria-hidden="true" />,
      label: `${TR_COUNT_FORMATTER.format(summary.newCount)} yeni`,
    });
  }
  if (summary.changedCount > 0) {
    parts.push({
      kind: "changed",
      glyph: <ArrowRightIcon />,
      label: `${TR_COUNT_FORMATTER.format(summary.changedCount)} değişti`,
    });
  }
  if (summary.goneCount > 0) {
    parts.push({
      kind: "gone",
      glyph: <MinusCircleIcon />,
      label: `${TR_COUNT_FORMATTER.format(summary.goneCount)} kalktı`,
    });
  }

  return parts;
}

function renderSummaryAction(
  latestRunDiffs: LatestRunDiffs,
  onOpenChanges: () => void,
  now?: Date,
): ReactNode | null {
  if (
    latestRunDiffs.latestBulkSummaryFromLatestRun ||
    latestRunDiffs.latestIncidentFromLatestRun
  ) {
    return null;
  }

  if (
    latestRunDiffs.isFromLatestRun &&
    formatLatestRunSummaryTr(latestRunDiffs.summary) !== null
  ) {
    const parts = buildSummaryParts(latestRunDiffs);
    if (parts.length === 0) {
      return null;
    }

    const summaryPartsText = parts.map((part) => part.label).join(" · ");

    return (
      <button
        type="button"
        className="toolbar-summary"
        data-summary-mode="latest-run"
        aria-label={`Son kontrolde: ${summaryPartsText}`}
        onClick={onOpenChanges}
      >
        <span className="toolbar-summary-prefix">Son kontrolde:</span>{" "}
        <span className="toolbar-summary-parts">
          {parts.map((part, index) => (
            <Fragment key={part.kind}>
              {index > 0 ? (
                <>
                  {" "}
                  <span className="sep" aria-hidden="true">
                    ·
                  </span>{" "}
                </>
              ) : null}
              <span
                className={`toolbar-summary-part toolbar-summary-part--${part.kind}`}
              >
                {part.glyph}
                <span className="num">{part.label}</span>
              </span>
            </Fragment>
          ))}
        </span>
      </button>
    );
  }

  const historicalChangeAt =
    !latestRunDiffs.isFromLatestRun &&
    typeof latestRunDiffs.latestChangeAt === "string" &&
    latestRunDiffs.latestChangeAt.trim().length > 0
      ? latestRunDiffs.latestChangeAt
      : null;

  if (historicalChangeAt !== null) {
    return (
      <button
        type="button"
        className="toolbar-summary toolbar-summary--muted"
        data-summary-mode="historical"
        onClick={onOpenChanges}
      >
        <ClockIcon />
        <span>
          Son değişiklik{" "}
          <time dateTime={historicalChangeAt}>
            {formatTimestampTr(historicalChangeAt, now)}
          </time>
        </span>
      </button>
    );
  }

  return null;
}

export function RecordsToolbar({
  query,
  onQueryChange,
  filter,
  onFilterChange,
  counts,
  latestRunDiffs,
  onOpenChanges,
  hasMoreRecords = false,
  loadedCount,
  totalCount,
  searchPlaceholder = DEFAULT_SEARCH_PLACEHOLDER,
  now,
}: RecordsToolbarProps) {
  const searchInputId = useId();
  const summaryAction = renderSummaryAction(latestRunDiffs, onOpenChanges, now);

  const showDetailedScopeCounts =
    hasMoreRecords &&
    loadedCount !== undefined &&
    totalCount !== undefined &&
    totalCount > loadedCount;

  return (
    <div className="toolbar">
      <div className="toolbar-controls">
        <label className="search" htmlFor={searchInputId}>
          <span className="sr-only">{searchPlaceholder}</span>
          <SearchIcon />
          <input
            id={searchInputId}
            name="records-search"
            type="search"
            className="search-input"
            value={query}
            onChange={(event) => onQueryChange(event.target.value)}
            placeholder={searchPlaceholder}
          />
        </label>

        <div className="seg" role="group" aria-label="Kayıt filtresi">
          {FILTER_OPTIONS.map((option) => {
            const isActive = filter === option.mode;
            const count = counts[option.mode];

            return (
              <button
                key={option.mode}
                type="button"
                className={isActive ? "seg-btn is-active" : "seg-btn"}
                aria-pressed={isActive}
                onClick={() => onFilterChange(option.mode)}
              >
                <span>{option.label}</span>
                {!hasMoreRecords ? (
                  <>
                    {" "}
                    <span className="seg-count num">
                      {TR_COUNT_FORMATTER.format(count)}
                    </span>
                  </>
                ) : null}
              </button>
            );
          })}
        </div>

        {hasMoreRecords ? (
          <span className="toolbar-scope" data-scope="loaded-only">
            {showDetailedScopeCounts
              ? `Yüklenenler içinde (${TR_COUNT_FORMATTER.format(loadedCount)} / ${TR_COUNT_FORMATTER.format(totalCount)})`
              : "Yüklenenler içinde"}
          </span>
        ) : null}
      </div>

      {summaryAction}
    </div>
  );
}
