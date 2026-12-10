import type { ReactNode } from "react";

import {
  getHealthLabelTr,
  type SourceDetailDTO,
  type SourceOperationalState,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  ClockIcon,
  RefreshIcon,
  ShieldCheckIcon,
  WifiOffIcon,
} from "./Icons";

export interface StateBannerProps {
  readonly detail: SourceDetailDTO;
  readonly operationalState: SourceOperationalState;
  readonly runNotice?: string | null;
  readonly apiError?: string | null;
  readonly onRetry?: () => void;
  readonly onDismissNotice?: () => void;
}

const MAX_ERROR_DETAIL_LENGTH = 240;

function sanitizeSingleLineMessage(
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

  const codePoints = Array.from(normalized);
  if (codePoints.length <= MAX_ERROR_DETAIL_LENGTH) {
    return normalized;
  }

  return `${codePoints.slice(0, MAX_ERROR_DETAIL_LENGTH - 1).join("")}…`;
}

function renderOperationalHealthBanner(
  detail: SourceDetailDTO,
  operationalState: SourceOperationalState,
): ReactNode | null {
  const healthErrorDetail =
    operationalState.runFailure === null
      ? sanitizeSingleLineMessage(detail.last_error_message)
      : null;

  switch (operationalState.sourceState) {
    case "key_drift":
      return (
        <div
          key="key-drift"
          className="state-banner state-banner--danger"
          role="alert"
          data-banner="key-drift"
        >
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>
              <strong>Sitedeki tüm kayıt kimlikleri birden değişti.</strong>{" "}
              İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık;
              değişiklikler uygulanmadı ve bildirim gitmedi. Önceki kayıtlar
              gösteriliyor. Bu sürümde Faren kendiliğinden onaramaz: site eski
              kimliklere döndüğünde bir sonraki kontrol kaynağı yeniden sağlıklı
              yapar (elle yeniden temel alma M4&apos;te eklenir).
            </p>
          </div>
        </div>
      );

    case "consecutive_suspect_escalation": {
      if (operationalState.incident?.reason === "unknown") {
        return (
          <div
            key="needs-attention-other"
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="needs-attention-other"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>
                <strong>Bu kaynak ilgilenmenizi gerektiriyor.</strong> Son
                kontrolde beklenen kayıtlar doğrulanamadığı için değişiklikler
                uygulanmadı; önceki kayıtlar korunuyor. Sayfa beklenen yapıya
                döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar.
              </p>
              {healthErrorDetail !== null ? (
                <code className="state-banner-detail">{healthErrorDetail}</code>
              ) : null}
            </div>
          </div>
        );
      }

      const escalationCount =
        operationalState.consecutiveSuspectRuns > 0
          ? operationalState.consecutiveSuspectRuns
          : operationalState.suspectEscalationThreshold;

      return (
        <div
          key="consecutive-suspect-escalation"
          className="state-banner state-banner--danger"
          role="alert"
          data-banner="consecutive-suspect-escalation"
        >
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>
              <strong>
                Üst üste {escalationCount} kontrolde sayfadan geçerli kayıt
                alınamadı.
              </strong>{" "}
              Fark hesaplaması atlandı ve bildirim gönderilmedi; önceki kayıtlar
              bayat olarak gösteriliyor. Sayfa beklenen yapıya döndüğünde bir
              sonraki kontrol kaynağı yeniden Sağlıklı yapar.
            </p>
            {healthErrorDetail !== null ? (
              <code className="state-banner-detail">{healthErrorDetail}</code>
            ) : null}
          </div>
        </div>
      );
    }

    case "suspect": {
      if (detail.health_state !== "suspect") {
        return (
          <div
            key="health-transition"
            className="state-banner state-banner--warn"
            role="status"
            aria-live="polite"
            data-banner="health-transition"
          >
            <AlertTriangleIcon />
            <div className="state-banner-body">
              <p>
                <strong>
                  Kaynak durumu: {getHealthLabelTr(detail.health_state)}.
                </strong>{" "}
                Emin olana kadar önceki kayıtlar gösteriliyor.
              </p>
              {healthErrorDetail !== null ? (
                <code className="state-banner-detail">{healthErrorDetail}</code>
              ) : null}
            </div>
          </div>
        );
      }

      const suspectCount =
        operationalState.consecutiveSuspectRuns > 0
          ? operationalState.consecutiveSuspectRuns
          : 1;

      return (
        <div
          key="suspect-stale"
          className="state-banner state-banner--warn"
          role="status"
          aria-live="polite"
          data-banner="suspect-stale"
        >
          <AlertTriangleIcon />
          <div className="state-banner-body">
            <p>
              <strong>
                Son kontrolde sayfadan beklenen kayıtlar alınamadı.
              </strong>{" "}
              Sayfa düzeni değişmiş veya liste geçici olarak boş gelmiş
              olabilir. Emin olana kadar hiçbir kaydı kalktı saymıyoruz; önceki
              kayıtlar gösteriliyor. Üst üste{" "}
              {operationalState.suspectEscalationThreshold} kontrol böyle
              geçerse &quot;İlgilenmeniz gerekiyor&quot; olur; bu{" "}
              {suspectCount}.&apos;si.
            </p>
            {healthErrorDetail !== null ? (
              <code className="state-banner-detail">{healthErrorDetail}</code>
            ) : null}
          </div>
        </div>
      );
    }

    case "fetch_error":
    case "interrupted":
    case "sandbox_unavailable":
    case "bulk_rotation":
    case "silent_baseline":
    case "pre_first_run":
    case "healthy":
      return null;
  }
}

export function StateBanner({
  detail,
  operationalState,
  runNotice = null,
  apiError = null,
  onRetry,
  onDismissNotice,
}: StateBannerProps) {
  const banners: ReactNode[] = [];

  if (operationalState.isSseDisconnected) {
    banners.push(
      <div
        key="sse-disconnected"
        className="state-banner state-banner--warn"
        role="status"
        aria-live="polite"
        data-banner="sse-disconnected"
      >
        <WifiOffIcon />
        <div className="state-banner-body">
          <p>
            <strong>Canlı güncelleme durdu.</strong> Tablo son kontrol
            itibarıyla doğru. Bağlantı geri gelince liste baştan yüklenir, arada
            kaçan değişiklik kaybolmaz.
          </p>
        </div>
      </div>,
    );
  }

  const healthBanner = renderOperationalHealthBanner(detail, operationalState);
  if (healthBanner !== null) {
    banners.push(healthBanner);
  }

  if (operationalState.runFailure !== null) {
    const failureDetail = sanitizeSingleLineMessage(
      operationalState.runFailure.errorMessage,
    );
    const failureStatus = operationalState.runFailure.status;
    const bannerAttr =
      failureStatus === "fetch_error"
        ? "fetch-error"
        : failureStatus === "sandbox_unavailable"
          ? "sandbox-unavailable"
          : "interrupted";

    banners.push(
      <div
        key="run-failure"
        className="state-banner state-banner--warn"
        role="alert"
        data-banner={bannerAttr}
      >
        <AlertTriangleIcon />
        <div className="state-banner-body">
          {failureStatus === "fetch_error" ? (
            <p>
              <strong>Son kontrolde siteye ulaşılamadı.</strong> Kayıtlar
              değişmedi ve bu bir site değişikliği sayılmaz. Sonraki kontrolde
              yeniden denenir.
            </p>
          ) : failureStatus === "sandbox_unavailable" ? (
            <p>
              <strong>Docker sandbox ortamına ulaşılamadı.</strong> Kayıtlar
              değişmedi ve bu bir site değişikliği sayılmaz. Docker çalışır
              duruma geldiğinde yeniden deneyebilirsiniz.
            </p>
          ) : (
            <p>
              <strong>
                Son kontrol teknik bir aksaklık nedeniyle tamamlanamadı.
              </strong>{" "}
              Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz.
            </p>
          )}
          {failureDetail !== null ? (
            <code className="state-banner-detail">{failureDetail}</code>
          ) : null}
        </div>
      </div>,
    );
  }

  const normalizedApiError = sanitizeSingleLineMessage(apiError);
  if (normalizedApiError !== null) {
    banners.push(
      <div
        key="api-error"
        className="state-banner state-banner--danger"
        role="alert"
        data-banner="api-error"
      >
        <AlertOctagonIcon />
        <div className="state-banner-body">
          <p>{normalizedApiError}</p>
        </div>
        {onRetry !== undefined ? (
          <div className="state-banner-actions">
            <button type="button" className="btn quiet" onClick={onRetry}>
              <RefreshIcon />
              <span>Tekrar dene</span>
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  if (detail.graduation_state === "probation") {
    banners.push(
      <div
        key="probation"
        className="state-banner state-banner--info"
        role="status"
        aria-live="polite"
        data-banner="probation"
      >
        <ShieldCheckIcon />
        <div className="state-banner-body">
          <p>
            <strong className="num">
              Doğrulama {detail.probation_verified_runs}/
              {detail.probation_required_runs}:
            </strong>{" "}
            Bağımsız doğrulama aşamasında. İki farklı kayıt kümesi
            doğrulandığında kaynak sıfır LLM maliyetiyle otomatik ($0) moda
            geçer; değişiklik olmayan kontrollerde LLM çağrılmaz.
          </p>
        </div>
      </div>,
    );
  }

  const normalizedRunNotice = sanitizeSingleLineMessage(runNotice);
  if (normalizedRunNotice !== null) {
    banners.push(
      <div
        key="run-notice"
        className="state-banner state-banner--info"
        role="status"
        aria-live="polite"
        data-banner="run-notice"
      >
        <ClockIcon />
        <div className="state-banner-body">
          <p>{normalizedRunNotice}</p>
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
      </div>,
    );
  }

  if (banners.length === 0) {
    return null;
  }

  return <div className="state-banners">{banners}</div>;
}
