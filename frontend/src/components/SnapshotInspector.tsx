import { useState } from "react";

import { ApiError } from "../api/sourcesClient";
import {
  fetchSnapshotPreview,
  type SnapshotBundleSummaryDTO,
  type SnapshotPreviewResponse,
} from "../api/xrayClient";
import { useLocale } from "../i18n";
import { formatBytes, formatCount, formatTimestampTr } from "../lib/format";
import { formatXRayErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  FileTextIcon,
  ShieldCheckIcon,
} from "./Icons";

export interface SnapshotInspectorProps {
  readonly sourceId: string;
  readonly snapshots: readonly SnapshotBundleSummaryDTO[];
  readonly isLoading: boolean;
  readonly error: string | null;
  readonly now?: Date;
}

export function SnapshotInspector({
  sourceId,
  snapshots,
  isLoading,
  error,
  now,
}: SnapshotInspectorProps) {
  const { locale, tx } = useLocale();
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [preview, setPreview] = useState<SnapshotPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const handleOpenPreview = (
    bundleId: string,
    docIndex: number,
    xhrIndex: number | null,
  ): void => {
    const key = `${bundleId}:${docIndex}:${xhrIndex ?? "doc"}`;
    setSelectedKey(key);
    setPreviewLoading(true);
    setPreviewError(null);
    void fetchSnapshotPreview(sourceId, bundleId, {
      docIndex,
      xhrIndex,
    })
      .then((res) => {
        setPreview(res);
        setPreviewLoading(false);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setPreviewError(formatXRayErrorMessage(status, msg, locale));
        setPreviewLoading(false);
      });
  };

  return (
    <div className="xray-section-stack" data-xray-panel="snapshots">
      {error !== null ? (
        <div className="state-banner state-banner--danger" role="alert">
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>{error}</p>
          </div>
        </div>
      ) : null}

      <section
        className="xray-card"
        aria-label={tx("Kayıtlı anlık görüntüler", "Persisted snapshots")}
      >
        <header className="xray-card-head">
          <h3>{tx("Anlık görüntüler", "Snapshots")}</h3>
          <span className="xray-card-meta num">
            {tx(
              `${formatCount(snapshots.length, locale)} paket`,
              `${formatCount(snapshots.length, locale)} ${snapshots.length === 1 ? "bundle" : "bundles"}`,
            )}
          </span>
        </header>

        {isLoading && snapshots.length === 0 ? (
          <p className="xray-empty">
            {tx("Anlık görüntüler yükleniyor…", "Loading snapshots…")}
          </p>
        ) : snapshots.length === 0 ? (
          <p className="xray-empty">
            {tx(
              "Henüz saklanan anlık görüntü yok.",
              "No persisted snapshots yet.",
            )}
          </p>
        ) : (
          <ul className="xray-snapshot-list">
            {snapshots.map((bundle) => {
              const bundleDocs = bundle.documents ?? [];
              const totalXhr = bundleDocs.reduce(
                (acc, doc) => acc + doc.xhr_count,
                0,
              );
              return (
                <li
                  key={bundle.bundle_id}
                  className="xray-snapshot-item"
                  data-bundle-id={bundle.bundle_id}
                >
                  <div className="xray-snapshot-head">
                    <div className="xray-spec-item-badges">
                      <time className="num" dateTime={bundle.fetched_at}>
                        {formatTimestampTr(bundle.fetched_at, now, locale)}
                      </time>
                      <span className="xray-chip num">
                        {formatBytes(bundle.size_bytes, locale)}
                      </span>
                      <span className="xray-chip num">
                        {tx(
                          `${formatCount(bundle.document_count, locale)} belge`,
                          `${formatCount(bundle.document_count, locale)} ${bundle.document_count === 1 ? "doc" : "docs"}`,
                        )}
                      </span>
                      {totalXhr > 0 ? (
                        <span className="xray-chip num">
                          {formatCount(totalXhr, locale)} XHR
                        </span>
                      ) : null}
                      {bundle.pinned ? (
                        <span className="xray-chip xray-chip--active">
                          {tx("Sabitli", "Pinned")}
                        </span>
                      ) : null}
                      {bundle.is_last_healthy ? (
                        <span className="xray-chip xray-chip--ok">
                          {tx("Son sağlıklı", "Last healthy")}
                        </span>
                      ) : null}
                    </div>
                  </div>

                  <div className="xray-snapshot-docs">
                    {bundleDocs.map((doc) => {
                      const docKey = `${bundle.bundle_id}:${doc.doc_index}:doc`;
                      const xhrUrls = doc.xhr_urls ?? [];
                      return (
                        <div key={docKey} className="xray-snapshot-doc-group">
                          <button
                            type="button"
                            className={
                              selectedKey === docKey
                                ? "btn quiet is-active"
                                : "btn quiet"
                            }
                            data-preview-bundle={bundle.bundle_id}
                            data-preview-doc={doc.doc_index}
                            onClick={() =>
                              handleOpenPreview(
                                bundle.bundle_id,
                                doc.doc_index,
                                null,
                              )
                            }
                          >
                            <FileTextIcon />
                            <span>
                              {doc.is_pdf
                                ? `PDF #${doc.doc_index + 1}`
                                : tx(
                                    `Belge #${doc.doc_index + 1}`,
                                    `Document #${doc.doc_index + 1}`,
                                  )}{" "}
                              ({doc.status_code})
                            </span>
                          </button>

                          {xhrUrls.map((xhrUrl, xhrIdx) => {
                            const xhrKey = `${bundle.bundle_id}:${doc.doc_index}:${xhrIdx}`;
                            return (
                              <button
                                key={xhrKey}
                                type="button"
                                className={
                                  selectedKey === xhrKey
                                    ? "btn quiet is-active"
                                    : "btn quiet"
                                }
                                title={xhrUrl}
                                onClick={() =>
                                  handleOpenPreview(
                                    bundle.bundle_id,
                                    doc.doc_index,
                                    xhrIdx,
                                  )
                                }
                              >
                                <span>XHR #{xhrIdx + 1}</span>
                              </button>
                            );
                          })}
                        </div>
                      );
                    })}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {previewLoading ? (
        <section className="xray-card">
          <p className="xray-empty">
            {tx("Önizleme yükleniyor…", "Loading preview…")}
          </p>
        </section>
      ) : previewError !== null ? (
        <div className="state-banner state-banner--danger" role="alert">
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>{previewError}</p>
          </div>
        </div>
      ) : preview !== null ? (
        <section
          className="xray-card"
          aria-label={tx("Belge önizlemesi", "Document preview")}
          data-snapshot-preview="true"
        >
          <header className="xray-card-head">
            <h3>{tx("Önizleme", "Preview")}</h3>
            <span className="xray-card-meta num">
              {preview.content_type} · {formatBytes(preview.size_bytes, locale)}
            </span>
          </header>

          {preview.is_pdf ? (
            <div className="xray-notice-bar" data-pdf-preview-notice="true">
              <ShieldCheckIcon />
              <span>
                {tx(
                  "PDF içeriği güvenlik nedeniyle yalnızca yalıtılmış ortamda okunur.",
                  "PDF bytes are parsed strictly inside the isolated sandbox.",
                )}
              </span>
            </div>
          ) : (
            <>
              {preview.truncated ? (
                <p className="xray-helper-text">
                  {tx(
                    "İçerik 32 KB ile sınırlandırıldı ve gizli değerler maskelendi.",
                    "Preview is capped at 32 KB and redacted.",
                  )}
                </p>
              ) : null}
              <pre className="xray-preview-pre">{preview.preview_text}</pre>
            </>
          )}
        </section>
      ) : null}
    </div>
  );
}
