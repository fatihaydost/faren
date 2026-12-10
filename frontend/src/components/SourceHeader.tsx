import type { ReactNode } from "react";

import {
  formatDisplayUrl,
  formatTimestampTr,
  isSafeHttpUrl,
} from "../lib/format";
import {
  getHealthLabelTr,
  type HealthState,
  type SourceDetailDTO,
  type SourceOperationalState,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  RefreshIcon,
} from "./Icons";

export interface SourceHeaderProps {
  readonly detail: SourceDetailDTO;
  readonly operationalState: SourceOperationalState;
  readonly isRunning: boolean;
  readonly onTriggerRun: () => void;
  readonly now?: Date;
}

function renderHealthIndicator(healthState: HealthState): ReactNode {
  const label = getHealthLabelTr(healthState);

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

export function SourceHeader({
  detail,
  operationalState,
  isRunning,
  onTriggerRun,
  now,
}: SourceHeaderProps) {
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

  return (
    <div className="page-head">
      <div className="grow">
        <h1>{detail.name}</h1>

        <div className="meta">
          {displayUrl.length > 0 ? (
            <>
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

              <span className="sep" aria-hidden="true">
                ·
              </span>
            </>
          ) : null}

          {lastRunAt !== null ? (
            <span>
              Son kontrol{" "}
              <time dateTime={lastRunAt}>
                {formatTimestampTr(lastRunAt, now)}
              </time>
            </span>
          ) : (
            <span>Henüz kontrol edilmedi</span>
          )}

          {hasRunOrBaseline ? (
            <>
              {operationalState.runFailure !== null ? (
                <>
                  <span className="sep" aria-hidden="true">
                    ·
                  </span>
                  <span className="st warn">
                    <AlertTriangleIcon />
                    <span>Kontrol başarısız</span>
                  </span>
                </>
              ) : null}

              <span className="sep" aria-hidden="true">
                ·
              </span>
              {renderHealthIndicator(detail.health_state)}

              {showStaleBadge ? (
                <>
                  <span className="sep" aria-hidden="true">
                    ·
                  </span>
                  <span className="st warn">
                    <ClockIcon />
                    <span>Bayat</span>
                  </span>
                </>
              ) : null}
            </>
          ) : null}
        </div>
      </div>

      <button
        type="button"
        className="btn primary"
        onClick={onTriggerRun}
        disabled={isRunning}
        aria-busy={isRunning}
      >
        <RefreshIcon className={isRunning ? "spin" : undefined} />
        <span>{isRunning ? "Kontrol ediliyor…" : "Şimdi kontrol et"}</span>
      </button>
    </div>
  );
}
