import type { ReactNode, RefObject } from "react";

import { useLocale, type Locale } from "../i18n";
import {
  formatCount,
  formatDisplayUrl,
  formatTimestampTr,
  isSafeHttpUrl,
} from "../lib/format";
import {
  getAcquisitionModeLabel,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
  isBrowserUnavailableMessage,
  type HealthState,
  type SourceDetailDTO,
  type SourceOperationalState,
} from "../lib/recordView";
import {
  ActivityIcon,
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  CompassIcon,
  RefreshIcon,
  ShieldCheckIcon,
} from "./Icons";
import { MAX_SCOPE_MARKS, RadarScope, type RadarScopeMark } from "./RadarScope";

export interface SourceHeaderProps {
  readonly detail: SourceDetailDTO;
  readonly operationalState: SourceOperationalState;
  readonly isRunning: boolean;
  readonly onTriggerRun: () => void;
  readonly onOpenXRay?: () => void;
  readonly xRayButtonRef?: RefObject<HTMLButtonElement | null>;
  readonly now?: Date;
}

function renderHealthIndicator(
  healthState: HealthState,
  locale: Locale,
): ReactNode {
  const label = getHealthLabelTr(healthState, locale);

  switch (healthState) {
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

function renderGraduationIndicator(
  detail: SourceDetailDTO,
  locale: Locale,
): ReactNode | null {
  const label = getGraduationBadgeLabelTr(detail, locale);
  if (label === null) {
    return null;
  }

  if (detail.graduation_state === "probation") {
    return (
      <span
        className="st grad grad--probation num"
        data-graduation-badge="probation"
      >
        <ShieldCheckIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.graduation_state === "scripted") {
    return (
      <span
        className="st grad grad--scripted"
        data-graduation-badge="scripted"
      >
        <ShieldCheckIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.latest_explore_state === "awaiting_approval") {
    return (
      <span
        className="st grad grad--attention"
        data-graduation-badge="awaiting_approval"
      >
        <span className="grad-dot" aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.latest_explore_state === "running") {
    return (
      <span className="st grad grad--running" data-graduation-badge="running">
        <CompassIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.latest_explore_state === "failed") {
    return (
      <span className="st grad grad--bad" data-graduation-badge="failed">
        <AlertOctagonIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (
    detail.schema_locked === true ||
    (detail.active_spec_version !== null &&
      detail.active_spec_version !== undefined)
  ) {
    return (
      <span
        className="st grad grad--warn"
        data-graduation-badge="reexplore_required"
      >
        <AlertTriangleIcon />
        <span>{label}</span>
      </span>
    );
  }

  return (
    <span className="st grad grad--idle" data-graduation-badge="exploring">
      <CompassIcon />
      <span>{label}</span>
    </span>
  );
}

interface BandStat {
  readonly key: string;
  readonly value: number;
  readonly label: string;
  readonly tone?: "echo";
}

function buildBandStats(detail: SourceDetailDTO, locale: Locale): readonly BandStat[] {
  const en = locale === "en";
  const summary = detail.latest_run_summary ?? null;
  const stats: BandStat[] = [
    {
      key: "records",
      value: detail.active_record_count,
      label: en ? (detail.active_record_count === 1 ? "record" : "records") : "kayıt",
    },
  ];
  if (summary !== null) {
    stats.push({
      key: "new",
      value: summary.new_count,
      label: en ? "new in last check" : "son kontrolde yeni",
      tone: summary.new_count > 0 ? "echo" : undefined,
    });
    stats.push({
      key: "changed",
      value: summary.changed_count,
      label: en ? "changed" : "değişen",
      tone: summary.changed_count > 0 ? "echo" : undefined,
    });
    if (summary.gone_count > 0) {
      stats.push({
        key: "gone",
        value: summary.gone_count,
        label: en ? "removed" : "kalkan",
      });
    }
  }
  return stats;
}

function buildScopeMarks(detail: SourceDetailDTO): {
  readonly blips: readonly RadarScopeMark[];
  readonly echoes: readonly RadarScopeMark[];
} {
  const summary = detail.latest_run_summary ?? null;
  const echoCount = summary === null ? 0 : summary.new_count + summary.changed_count;
  const blipCount = Math.min(
    MAX_SCOPE_MARKS,
    Math.max(0, detail.active_record_count - echoCount),
  );
  return {
    blips: Array.from({ length: blipCount }, (_, i) => ({
      key: `${detail.source_id}:record:${i}`,
    })),
    echoes: Array.from({ length: Math.min(MAX_SCOPE_MARKS, echoCount) }, (_, i) => ({
      key: `${detail.source_id}:echo:${i}`,
    })),
  };
}

export function SourceHeader({
  detail,
  operationalState,
  isRunning,
  onTriggerRun,
  onOpenXRay,
  xRayButtonRef,
  now,
}: SourceHeaderProps) {
  const { locale, tx } = useLocale();
  const lastRunAt =
    typeof detail.last_run_at === "string" &&
    detail.last_run_at.trim().length > 0
      ? detail.last_run_at
      : null;

  const hasRunOrBaseline =
    lastRunAt !== null ||
    detail.baseline_established ||
    operationalState.runFailure !== null ||
    detail.health_state !== "healthy";

  const showStaleBadge =
    detail.is_stale && detail.health_state !== "healthy";

  const displayUrl =
    formatDisplayUrl(detail.seed_url) || detail.seed_url.trim();

  const graduationIndicator = renderGraduationIndicator(detail, locale);
  const acquisitionLabel = getAcquisitionModeLabel(detail.fetch_tier, locale);
  const isBrowserFailure =
    operationalState.runFailure?.status === "sandbox_unavailable" &&
    isBrowserUnavailableMessage(operationalState.runFailure.errorMessage);
  const runFailureLabel =
    operationalState.runFailure?.status === "sandbox_unavailable"
      ? isBrowserFailure
        ? tx("Tarayıcı erişilemiyor", "Browser unavailable")
        : tx("Sandbox erişilemiyor", "Sandbox unavailable")
      : tx("Kontrol başarısız", "Check failed");
  const showRunButton = detail.graduation_state !== "exploring";
  const isRepairBlockingRun =
    detail.health_state === "confirmed_drift" ||
    detail.health_state === "repairing";

  const bandStats = hasRunOrBaseline ? buildBandStats(detail, locale) : [];
  const scopeMarks = buildScopeMarks(detail);

  return (
    <div className="page-head page-head--band">
      <div className="grow">
        <h1>{detail.name}</h1>

        <div className="meta">
          {displayUrl.length > 0 ? (
            <span className="meta-item">
              {isSafeHttpUrl(detail.seed_url) ? (
                <a
                  href={detail.seed_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {displayUrl}
                </a>
              ) : (
                <span className="meta-url">{displayUrl}</span>
              )}
            </span>
          ) : null}

          <span className="meta-item">
            {lastRunAt !== null ? (
              <span>
                {tx("Son kontrol", "Last check")}{" "}
                <time dateTime={lastRunAt}>
                  {formatTimestampTr(lastRunAt, now, locale)}
                </time>
              </span>
            ) : (
              <span>{tx("Henüz kontrol edilmedi", "Not checked yet")}</span>
            )}
          </span>

          {hasRunOrBaseline ? (
            <>
              {operationalState.runFailure !== null ? (
                <span className="meta-item">
                  <span className="st warn">
                    <AlertTriangleIcon />
                    <span>{runFailureLabel}</span>
                  </span>
                </span>
              ) : null}

              <span className="meta-item">
                {renderHealthIndicator(detail.health_state, locale)}
              </span>

              {showStaleBadge ? (
                <span className="meta-item">
                  <span className="st warn">
                    <ClockIcon />
                    <span>{tx("Bayat", "Stale")}</span>
                  </span>
                </span>
              ) : null}
            </>
          ) : null}

          {graduationIndicator !== null ? (
            <span className="meta-item">{graduationIndicator}</span>
          ) : null}

          {acquisitionLabel !== null ? (
            <span className="meta-item">
              <span className="st tier" data-fetch-tier={detail.fetch_tier}>
                <span>{acquisitionLabel}</span>
              </span>
            </span>
          ) : null}
        </div>

        {bandStats.length > 0 ? (
          <dl className="band-stats">
            {bandStats.map((stat) => (
              <div
                key={stat.key}
                className={stat.tone === "echo" ? "band-stat band-stat--echo" : "band-stat"}
                data-band-stat={stat.key}
              >
                <dt>{stat.label}</dt>
                <dd className="num">{formatCount(stat.value, locale)}</dd>
              </div>
            ))}
          </dl>
        ) : null}

        {onOpenXRay !== undefined || showRunButton ? (
          <div className="page-head-actions">
            {showRunButton ? (
              <button
                type="button"
                className="btn primary"
                onClick={onTriggerRun}
                disabled={isRunning || isRepairBlockingRun}
                aria-busy={isRunning}
              >
                <RefreshIcon className={isRunning ? "spin" : undefined} />
                <span>
                  {isRunning
                    ? tx("Kontrol ediliyor…", "Checking…")
                    : tx("Şimdi kontrol et", "Check now")}
                </span>
              </button>
            ) : null}

            {onOpenXRay !== undefined ? (
              <button
                ref={xRayButtonRef}
                type="button"
                className="btn quiet xray-trigger-btn"
                onClick={onOpenXRay}
                aria-haspopup="dialog"
                data-action="open-xray"
              >
                <ActivityIcon />
                <span>X-Ray</span>
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      <RadarScope
        className="page-head-scope"
        blips={scopeMarks.blips}
        echoes={scopeMarks.echoes}
      />
    </div>
  );
}
