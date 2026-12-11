import type { ReactNode } from "react";

import {
  formatDisplayUrl,
  formatTimestampTr,
  isSafeHttpUrl,
} from "../lib/format";
import {
  getGraduationBadgeLabelTr,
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
  CompassIcon,
  RefreshIcon,
  ShieldCheckIcon,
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

function renderGraduationIndicator(detail: SourceDetailDTO): ReactNode | null {
  const label = getGraduationBadgeLabelTr(detail);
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

  if (label === "Yeniden inceleme gerekli") {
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

  const graduationIndicator = renderGraduationIndicator(detail);
  const runFailureLabel =
    operationalState.runFailure?.status === "sandbox_unavailable"
      ? "Sandbox erişilemiyor"
      : "Kontrol başarısız";
  const showRunButton = detail.graduation_state !== "exploring";
  const isRepairBlockingRun =
    detail.health_state === "confirmed_drift" ||
    detail.health_state === "repairing";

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
                    <span>{runFailureLabel}</span>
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

          {graduationIndicator !== null ? (
            <>
              <span className="sep" aria-hidden="true">
                ·
              </span>
              {graduationIndicator}
            </>
          ) : null}
        </div>
      </div>

      {showRunButton ? (
        <button
          type="button"
          className="btn primary"
          onClick={onTriggerRun}
          disabled={isRunning || isRepairBlockingRun}
          aria-busy={isRunning}
        >
          <RefreshIcon className={isRunning ? "spin" : undefined} />
          <span>{isRunning ? "Kontrol ediliyor…" : "Şimdi kontrol et"}</span>
        </button>
      ) : null}
    </div>
  );
}
