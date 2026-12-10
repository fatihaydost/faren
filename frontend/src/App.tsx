import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";

import { AppShell } from "./components/AppShell";
import { ChangeFeed } from "./components/ChangeFeed";
import {
  AlertOctagonIcon,
  InboxIcon,
  RefreshIcon,
  WifiOffIcon,
} from "./components/Icons";
import { RecordsTable } from "./components/RecordsTable";
import {
  RecordsToolbar,
  deriveRecordsFilterCounts,
} from "./components/RecordsToolbar";
import { SourceHeader } from "./components/SourceHeader";
import { StateBanner } from "./components/StateBanner";
import {
  useSourceMonitor,
  type UseSourceMonitorOptions,
} from "./hooks/useSourceMonitor";
import {
  deriveLatestRunDiffs,
  deriveSourceOperationalState,
  filterRecords,
  type RecordsFilterMode,
} from "./lib/recordView";

type WorkspaceTab = "records" | "changes";

export interface AppProps extends UseSourceMonitorOptions {
  readonly now?: Date;
}

const TR_COUNT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

function formatTabCountTr(count: number): string {
  return TR_COUNT_FORMATTER.format(count);
}

export function App({ now, ...monitorOptions }: AppProps = {}) {
  const {
    sources,
    selectedSourceId,
    detail,
    records,
    recordsTotalCount,
    recordsNextCursor,
    recordsIsStale,
    changeEvents,
    eventsTotalCount,
    eventsNextCursor,
    sseStatus,
    isInitialLoading,
    isSourceLoading,
    isLoadingMoreRecords,
    isLoadingMoreEvents,
    isRunning,
    error,
    runNotice,
    selectSource,
    refresh,
    triggerRun,
    loadMoreRecords,
    loadMoreEvents,
    clearRunNotice,
  } = useSourceMonitor(monitorOptions);

  const [activeTab, setActiveTab] = useState<WorkspaceTab>("records");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RecordsFilterMode>("all");

  const prevSelectedSourceIdRef = useRef<string | null>(selectedSourceId);
  const recordsTabRef = useRef<HTMLButtonElement | null>(null);
  const changesTabRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const previousId = prevSelectedSourceIdRef.current;
    prevSelectedSourceIdRef.current = selectedSourceId;
    if (previousId !== null && selectedSourceId !== previousId) {
      setQuery("");
      setFilter("all");
      setActiveTab("records");
    }
  }, [selectedSourceId]);

  const handleSelectSource = useCallback(
    (sourceId: string): void => {
      const trimmed = sourceId.trim();
      if (trimmed.length > 0 && trimmed !== selectedSourceId) {
        setQuery("");
        setFilter("all");
        setActiveTab("records");
      }
      selectSource(sourceId);
    },
    [selectSource, selectedSourceId],
  );

  const handleTriggerRun = useCallback((): void => {
    void triggerRun();
  }, [triggerRun]);

  const handleRefresh = useCallback((): void => {
    void refresh();
  }, [refresh]);

  const handleLoadMoreRecords = useCallback((): void => {
    void loadMoreRecords();
  }, [loadMoreRecords]);

  const handleLoadMoreEvents = useCallback((): void => {
    void loadMoreEvents();
  }, [loadMoreEvents]);

  const handleOpenChanges = useCallback((): void => {
    setActiveTab("changes");
  }, []);

  const handleOpenRecords = useCallback((): void => {
    setActiveTab("records");
  }, []);

  const handleClearFilters = useCallback((): void => {
    setQuery("");
    setFilter("all");
  }, []);

  const activateTabWithFocus = useCallback((nextTab: WorkspaceTab): void => {
    setActiveTab(nextTab);
    if (nextTab === "records") {
      recordsTabRef.current?.focus();
    } else {
      changesTabRef.current?.focus();
    }
  }, []);

  const handleTabKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>): void => {
      switch (event.key) {
        case "ArrowLeft":
        case "ArrowRight": {
          event.preventDefault();
          activateTabWithFocus(
            activeTab === "records" ? "changes" : "records",
          );
          break;
        }
        case "Home": {
          event.preventDefault();
          activateTabWithFocus("records");
          break;
        }
        case "End": {
          event.preventDefault();
          activateTabWithFocus("changes");
          break;
        }
      }
    },
    [activeTab, activateTabWithFocus],
  );

  const latestRunDiffs = useMemo(
    () => deriveLatestRunDiffs(changeEvents, detail?.last_run_at),
    [changeEvents, detail?.last_run_at],
  );

  const operationalState = useMemo(
    () =>
      detail !== null
        ? deriveSourceOperationalState(detail, changeEvents, sseStatus)
        : null,
    [detail, changeEvents, sseStatus],
  );

  const filterCounts = useMemo(
    () => deriveRecordsFilterCounts(records, latestRunDiffs),
    [records, latestRunDiffs],
  );

  const filteredRecords = useMemo(
    () =>
      filterRecords(records, {
        query,
        filter,
        latestRunDiffs,
        schema: detail?.record_schema,
      }),
    [records, query, filter, latestRunDiffs, detail?.record_schema],
  );

  const hasActiveFilter = query.trim().length > 0 || filter !== "all";

  const renderFallbackBanners = () => {
    const showSseDisconnected = sseStatus === "disconnected";
    const normalizedError =
      error !== null ? error.replace(/[\r\n\t]+/g, " ").trim() : "";
    const showApiError = normalizedError.length > 0;
    if (!showSseDisconnected && !showApiError) {
      return null;
    }

    return (
      <div className="state-banners">
        {showSseDisconnected ? (
          <div
            className="state-banner state-banner--warn"
            role="status"
            aria-live="polite"
            data-banner="sse-disconnected"
          >
            <WifiOffIcon />
            <div className="state-banner-body">
              <p>
                <strong>Canlı güncelleme durdu.</strong> Tablo son kontrol
                itibarıyla doğru. Bağlantı geri gelince liste baştan yüklenir,
                arada kaçan değişiklik kaybolmaz.
              </p>
            </div>
          </div>
        ) : null}

        {showApiError ? (
          <div
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="api-error"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>{normalizedError}</p>
            </div>
            <div className="state-banner-actions">
              <button
                type="button"
                className="btn quiet"
                onClick={handleRefresh}
              >
                <RefreshIcon />
                <span>Tekrar dene</span>
              </button>
            </div>
          </div>
        ) : null}
      </div>
    );
  };

  const renderWorkspaceContent = () => {
    if (detail !== null && operationalState !== null) {
      const effectiveIsStale = recordsIsStale || detail.is_stale;
      const showToolbar =
        !operationalState.isPreFirstRun ||
        records.length > 0 ||
        hasActiveFilter;

      return (
        <>
          <SourceHeader
            detail={detail}
            operationalState={operationalState}
            isRunning={isRunning}
            onTriggerRun={handleTriggerRun}
            now={now}
          />

          <StateBanner
            detail={detail}
            operationalState={operationalState}
            runNotice={runNotice}
            apiError={error}
            onRetry={handleRefresh}
            onDismissNotice={clearRunNotice}
          />

          <div
            className="tabs"
            role="tablist"
            aria-label="Kaynak görünümleri"
          >
            <button
              ref={recordsTabRef}
              id="tab-records"
              type="button"
              role="tab"
              className="tab"
              aria-selected={activeTab === "records"}
              aria-controls="panel-records"
              tabIndex={activeTab === "records" ? 0 : -1}
              onClick={handleOpenRecords}
              onKeyDown={handleTabKeyDown}
            >
              <span>Kayıtlar</span>
              <span className="tab-count num">
                {formatTabCountTr(recordsTotalCount)}
              </span>
            </button>

            <button
              ref={changesTabRef}
              id="tab-changes"
              type="button"
              role="tab"
              className="tab"
              aria-selected={activeTab === "changes"}
              aria-controls="panel-changes"
              tabIndex={activeTab === "changes" ? 0 : -1}
              onClick={handleOpenChanges}
              onKeyDown={handleTabKeyDown}
            >
              <span>Değişiklikler</span>
              <span className="tab-count num">
                {formatTabCountTr(eventsTotalCount)}
              </span>
            </button>
          </div>

          {activeTab === "records" ? (
            <div
              id="panel-records"
              role="tabpanel"
              aria-labelledby="tab-records"
              className="tabpanel"
            >
              {showToolbar ? (
                <RecordsToolbar
                  query={query}
                  onQueryChange={setQuery}
                  filter={filter}
                  onFilterChange={setFilter}
                  counts={filterCounts}
                  latestRunDiffs={latestRunDiffs}
                  onOpenChanges={handleOpenChanges}
                  hasMoreRecords={recordsNextCursor !== null}
                  loadedCount={records.length}
                  totalCount={recordsTotalCount}
                  now={now}
                />
              ) : null}

              <RecordsTable
                detail={detail}
                records={filteredRecords}
                latestRunDiffs={latestRunDiffs}
                operationalState={operationalState}
                isStale={effectiveIsStale}
                hasActiveFilter={hasActiveFilter}
                filterMode={filter}
                searchQuery={query}
                onClearFilters={handleClearFilters}
                hasMore={recordsNextCursor !== null}
                isLoadingMore={isLoadingMoreRecords}
                onLoadMore={handleLoadMoreRecords}
                isRunning={isRunning}
                onTriggerRun={handleTriggerRun}
                now={now}
              />
            </div>
          ) : (
            <div
              id="panel-changes"
              role="tabpanel"
              aria-labelledby="tab-changes"
              className="tabpanel"
            >
              <ChangeFeed
                detail={detail}
                events={changeEvents}
                records={records}
                onOpenRecords={handleOpenRecords}
                hasMore={eventsNextCursor !== null}
                isLoadingMore={isLoadingMoreEvents}
                onLoadMore={handleLoadMoreEvents}
                now={now}
              />
            </div>
          )}
        </>
      );
    }

    if (isInitialLoading || isSourceLoading) {
      return (
        <>
          {renderFallbackBanners()}
          <div className="workspace-status" role="status" aria-busy="true">
            <RefreshIcon className="spin" />
            <span>
              {isInitialLoading
                ? "Veriler yükleniyor…"
                : "Kaynak yükleniyor…"}
            </span>
          </div>
        </>
      );
    }

    if (sources.length === 0) {
      return (
        <>
          <div className="page-head">
            <div className="grow">
              <h1>Kaynaklar</h1>
            </div>
          </div>

          {renderFallbackBanners()}

          {error === null ? (
            <div className="empty-state" data-empty="workspace">
              <span className="empty-state-icon">
                <InboxIcon />
              </span>
              <p className="empty-state-body">
                <strong>Henüz izlenen kaynak yok.</strong> Bir kaynak
                eklendiğinde kayıtlar ve değişiklik akışı burada görünür.
              </p>
              <button
                type="button"
                className="btn quiet"
                onClick={handleRefresh}
              >
                <RefreshIcon />
                <span>Yenile</span>
              </button>
            </div>
          ) : null}
        </>
      );
    }

    const activeSourceSummary =
      selectedSourceId !== null
        ? (sources.find((item) => item.source_id === selectedSourceId) ?? null)
        : null;

    return (
      <>
        <div className="page-head">
          <div className="grow">
            <h1>{activeSourceSummary?.name ?? "Kaynaklar"}</h1>
          </div>
        </div>
        {renderFallbackBanners()}
      </>
    );
  };

  return (
    <AppShell
      sources={sources}
      selectedSourceId={selectedSourceId}
      onSelectSource={handleSelectSource}
      sseStatus={sseStatus}
    >
      {renderWorkspaceContent()}
    </AppShell>
  );
}

export default App;
