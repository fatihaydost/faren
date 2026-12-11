import { useId, type ReactNode } from "react";

import type {
  RadarSummaryDTO,
  SourceScheduleUpdateRequest,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  formatRelativeSchedule,
  formatScheduleInterval,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  ClockIcon,
  PauseIcon,
} from "./Icons";

export type ScheduleBarSource = Pick<
  SourceSummaryDTO,
  | "source_id"
  | "graduation_state"
  | "health_state"
  | "radar_id"
  | "schedule_enabled"
  | "schedule_interval_s"
  | "next_run_at"
  | "consecutive_fetch_errors"
  | "notify_on_gone"
>;

export interface ScheduleBarProps {
  readonly source: ScheduleBarSource;
  readonly radars: readonly RadarSummaryDTO[];
  readonly busy?: boolean;
  readonly error?: string | null;
  readonly onUpdateSchedule: (
    sourceId: string,
    patch: SourceScheduleUpdateRequest,
  ) => void | Promise<unknown>;
  readonly now?: Date;
}

const SCHEDULE_INTERVAL_PRESETS: readonly number[] = [
  300, 900, 1800, 3600, 10800, 21600, 43200, 86400,
];

const TR_INT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function buildIntervalOptions(currentInterval: number): readonly number[] {
  if (
    !Number.isSafeInteger(currentInterval) ||
    currentInterval <= 0 ||
    SCHEDULE_INTERVAL_PRESETS.includes(currentInterval)
  ) {
    return SCHEDULE_INTERVAL_PRESETS;
  }

  return [...SCHEDULE_INTERVAL_PRESETS, currentInterval].sort((a, b) => a - b);
}

function renderScheduleStatus(
  source: ScheduleBarSource,
  isParentRadarPaused: boolean,
  now?: Date,
): ReactNode {
  if (source.health_state === "needs_attention") {
    return (
      <span className="schedule-status schedule-status--bad">
        <AlertOctagonIcon />
        <span>Dikkat gerekiyor</span>
      </span>
    );
  }

  if (!source.schedule_enabled) {
    return (
      <span className="schedule-status schedule-status--muted">
        <ClockIcon />
        <span>Otomatik kontrol kapalı</span>
      </span>
    );
  }

  if (isParentRadarPaused) {
    return (
      <span className="schedule-status schedule-status--muted">
        <PauseIcon />
        <span>Duraklatıldı</span>
      </span>
    );
  }

  if (source.graduation_state === "exploring") {
    return (
      <span className="schedule-status schedule-status--muted">
        <ClockIcon />
        <span>İnceleme bekleniyor</span>
      </span>
    );
  }

  const relativeText = formatRelativeSchedule(source.next_run_at, now);
  return (
    <span className="schedule-status num">
      <ClockIcon />
      <span>
        {relativeText !== "—"
          ? `Sonraki kontrol: ${relativeText}`
          : "Sonraki kontrol planlanıyor"}
      </span>
    </span>
  );
}

export function ScheduleBar({
  source,
  radars,
  busy = false,
  error = null,
  onUpdateSchedule,
  now,
}: ScheduleBarProps) {
  const enabledInputId = useId();
  const intervalSelectId = useId();
  const notifyGoneInputId = useId();
  const radarSelectId = useId();

  const intervalOptions = buildIntervalOptions(source.schedule_interval_s);
  const parentRadar =
    source.radar_id !== null && source.radar_id !== undefined
      ? (radars.find((item) => item.radar_id === source.radar_id) ?? null)
      : null;
  const hasUnlistedRadar =
    source.radar_id !== null &&
    source.radar_id !== undefined &&
    parentRadar === null;
  const isParentRadarPaused =
    parentRadar !== null &&
    (parentRadar.status === "paused" || !parentRadar.enabled);
  const trimmedError =
    typeof error === "string" && error.trim().length > 0 ? error.trim() : null;

  return (
    <section
      className="schedule-bar"
      aria-label="Zamanlama ve radar ayarları"
      data-source-id={source.source_id}
    >
      <div className="schedule-controls">
        <label className="schedule-check" htmlFor={enabledInputId}>
          <input
            id={enabledInputId}
            name="schedule-enabled"
            type="checkbox"
            checked={source.schedule_enabled}
            disabled={busy}
            onChange={(event) => {
              invokeCallbackSafely(
                onUpdateSchedule(source.source_id, {
                  schedule_enabled: event.target.checked,
                }),
              );
            }}
          />
          <span>Otomatik kontrol</span>
        </label>

        <div className="schedule-field">
          <label className="schedule-label" htmlFor={intervalSelectId}>
            Kontrol aralığı
          </label>
          <select
            id={intervalSelectId}
            name="schedule-interval"
            className="schedule-select"
            value={String(source.schedule_interval_s)}
            disabled={busy}
            onChange={(event) => {
              const parsed = Number(event.target.value);
              if (!Number.isSafeInteger(parsed) || parsed <= 0) {
                return;
              }
              invokeCallbackSafely(
                onUpdateSchedule(source.source_id, {
                  schedule_interval_s: parsed,
                }),
              );
            }}
          >
            {intervalOptions.map((seconds) => (
              <option key={seconds} value={String(seconds)}>
                Her {formatScheduleInterval(seconds)}
              </option>
            ))}
          </select>
        </div>

        <label className="schedule-check" htmlFor={notifyGoneInputId}>
          <input
            id={notifyGoneInputId}
            name="notify-on-gone"
            type="checkbox"
            checked={source.notify_on_gone}
            disabled={busy}
            onChange={(event) => {
              invokeCallbackSafely(
                onUpdateSchedule(source.source_id, {
                  notify_on_gone: event.target.checked,
                }),
              );
            }}
          />
          <span>Kalkan kayıtları bildir</span>
        </label>

        <div className="schedule-field">
          <label className="schedule-label" htmlFor={radarSelectId}>
            Radar
          </label>
          <select
            id={radarSelectId}
            name="source-radar"
            className="schedule-select"
            value={source.radar_id ?? ""}
            disabled={busy}
            onChange={(event) => {
              const rawValue = event.target.value.trim();
              invokeCallbackSafely(
                onUpdateSchedule(source.source_id, {
                  radar_id: rawValue.length > 0 ? rawValue : null,
                }),
              );
            }}
          >
            <option value="">Bağımsız kaynak</option>
            {hasUnlistedRadar && source.radar_id !== null && source.radar_id !== undefined ? (
              <option value={source.radar_id}>Seçili radar</option>
            ) : null}
            {radars.map((radar) => (
              <option key={radar.radar_id} value={radar.radar_id}>
                {radar.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="schedule-meta">
        {renderScheduleStatus(source, isParentRadarPaused, now)}

        {source.consecutive_fetch_errors > 0 ? (
          <span className="schedule-backoff num" data-backoff="true">
            <AlertTriangleIcon />
            <span>
              Gecikmeli yeniden deneme (
              {TR_INT_FORMATTER.format(source.consecutive_fetch_errors)} erişim
              hatası)
            </span>
          </span>
        ) : null}

        {busy ? (
          <span className="schedule-saving" role="status" aria-live="polite">
            Kaydediliyor…
          </span>
        ) : null}
      </div>

      {trimmedError !== null ? (
        <div className="schedule-error" role="alert" data-error="schedule-bar">
          <AlertOctagonIcon />
          <span>{trimmedError}</span>
        </div>
      ) : null}
    </section>
  );
}
