import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";

import type {
  ExploreRejectRequest,
  ExploreStartRequest,
  ReExploreRequest,
} from "./api/sourcesClient";
import { AppShell } from "./components/AppShell";
import { ChangeFeed } from "./components/ChangeFeed";
import { ExploreCreatePanel } from "./components/ExploreCreatePanel";
import { ExploreWorkspace } from "./components/ExploreWorkspace";
import {
  AlertOctagonIcon,
  InboxIcon,
  PlusIcon,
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

const MAX_FALLBACK_ERROR_LENGTH = 240;

const TR_COUNT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

function formatTabCountTr(count: number): string {
  return TR_COUNT_FORMATTER.format(count);
}

function sanitizeSingleLineError(message: string | null): string | null {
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
  if (codePoints.length <= MAX_FALLBACK_ERROR_LENGTH) {
    return normalized;
  }

  return `${codePoints.slice(0, MAX_FALLBACK_ERROR_LENGTH - 1).join("")}…`;
}

export function App({ now, ...monitorOptions }: AppProps = {}) {
  const {
    sources,
    selectedSourceId,
    detail,
    exploreSession,
    probation,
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
    isMutatingExplore,
    error,
    runNotice,
    selectSource,
    refresh,
    triggerRun,
    startExplore,
    approveSession,
    rejectSession,
    reExplore,
    deleteSource,
    loadMoreRecords,
    loadMoreEvents,
    clearRunNotice,
  } = useSourceMonitor(monitorOptions);

  const [isCreatingSource, setIsCreatingSource] = useState(false);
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
      setIsCreatingSource(false);
      if (trimmed.length > 0 && trimmed !== selectedSourceId) {
        setQuery("");
        setFilter("all");
        setActiveTab("records");
      }
      selectSource(sourceId);
    },
    [selectSource, selectedSourceId],
  );

  const handleStartCreate = useCallback((): void => {
    setIsCreatingSource(true);
  }, []);

  const handleCancelCreate = useCallback((): void => {
    setIsCreatingSource(false);
  }, []);

  const handleStartExplore = useCallback(
    async (payload: ExploreStartRequest) => {
      const res = await startExplore(payload);
      setIsCreatingSource(false);
      return res;
    },
    [startExplore],
  );

  const handleApproveSession = useCallback(
    (sessionId: string) => approveSession(sessionId),
    [approveSession],
  );

  const handleRejectSession = useCallback(
    (sessionId: string, payload: ExploreRejectRequest) =>
      rejectSession(sessionId, payload),
    [rejectSession],
  );

  const handleReExplore = useCallback(
    (sourceId: string, payload: ReExploreRequest) =>
      reExplore(sourceId, payload),
    [reExplore],
  );

  const handleDeleteSource = useCallback(
    (sourceId: string) => deleteSource(sourceId),
    [deleteSource],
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

  const handleJumpToChanges = useCallback((): void => {
    activateTabWithFocus("changes");
  }, [activateTabWithFocus]);

  const handleJumpToRecords = useCallback((): void => {
    activateTabWithFocus("records");
  }, [activateTabWithFocus]);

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
    () =>
      deriveLatestRunDiffs(
        changeEvents,
        detail?.last_run_at,
        detail?.latest_run_summary,
      ),
    [changeEvents, detail?.last_run_at, detail?.latest_run_summary],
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

  const normalizedApiError = useMemo(
    () => sanitizeSingleLineError(error),
    [error],
  );

  const renderFallbackBanners = (options?: {
    readonly includeApiError?: boolean;
  }) => {
    const includeApiError = options?.includeApiError ?? true;
    const showSseDisconnected = sseStatus === "disconnected";
    const showApiError = includeApiError && normalizedApiError !== null;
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
              <p>{normalizedApiError}</p>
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
    if (isCreatingSource) {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <ExploreCreatePanel
            onSubmit={handleStartExplore}
            onCancel={handleCancelCreate}
            isSubmitting={isMutatingExplore}
          />
        </>
      );
    }

    if (detail !== null && operationalState !== null) {
      const isExploring = detail.graduation_state === "exploring";
      const showRecordTabs =
        !isExploring || detail.active_spec_version !== null;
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

          {isExploring ? (
            <ExploreWorkspace
              detail={detail}
              session={exploreSession}
              probation={probation}
              isMutating={isMutatingExplore}
              onApprove={handleApproveSession}
              onReject={handleRejectSession}
              onReExplore={handleReExplore}
              onDeleteSource={handleDeleteSource}
              now={now}
            />
          ) : null}

          {showRecordTabs ? (
            <>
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

              <div
                id="panel-records"
                role="tabpanel"
                aria-labelledby="tab-records"
                className="tabpanel"
                hidden={activeTab !== "records"}
              >
                {activeTab === "records" ? (
                  <>
                    {showToolbar ? (
                      <RecordsToolbar
                        query={query}
                        onQueryChange={setQuery}
                        filter={filter}
                        onFilterChange={setFilter}
                        counts={filterCounts}
                        latestRunDiffs={latestRunDiffs}
                        onOpenChanges={handleJumpToChanges}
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
                      onTriggerRun={isExploring ? undefined : handleTriggerRun}
                      now={now}
                    />
                  </>
                ) : null}
              </div>

              <div
                id="panel-changes"
                role="tabpanel"
                aria-labelledby="tab-changes"
                className="tabpanel"
                hidden={activeTab !== "changes"}
              >
                {activeTab === "changes" ? (
                  <ChangeFeed
                    detail={detail}
                    events={changeEvents}
                    records={records}
                    onOpenRecords={handleJumpToRecords}
                    hasMore={eventsNextCursor !== null}
                    isLoadingMore={isLoadingMoreEvents}
                    onLoadMore={handleLoadMoreEvents}
                    now={now}
                  />
                ) : null}
              </div>
            </>
          ) : null}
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

          {normalizedApiError === null ? (
            <div className="empty-state" data-empty="workspace">
              <span className="empty-state-icon">
                <InboxIcon />
              </span>
              <p className="empty-state-body">
                <strong>Henüz izlenen kaynak yok.</strong> Bir kaynak
                eklendiğinde kayıtlar ve değişiklik akışı burada görünür.
              </p>
              <div className="empty-state-actions">
                <button
                  type="button"
                  className="btn primary"
                  onClick={handleStartCreate}
                >
                  <PlusIcon />
                  <span>Kaynak ekle</span>
                </button>
                <button
                  type="button"
                  className="btn quiet"
                  onClick={handleRefresh}
                >
                  <RefreshIcon />
                  <span>Yenile</span>
                </button>
              </div>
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
      isCreatingSource={isCreatingSource}
      onStartCreate={handleStartCreate}
    >
      {renderWorkspaceContent()}
    </AppShell>
  );
}

export default App;
