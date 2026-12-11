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
  RadarCreateInput,
  ReExploreRequest,
  SourceScheduleUpdateRequest,
} from "./api/sourcesClient";
import type { SSEEvent } from "./api/sseClient";
import { AlertsPanel } from "./components/AlertsPanel";
import { AppShell, type AppShellView } from "./components/AppShell";
import { BriefCard } from "./components/BriefCard";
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
import { RadarWorkspace } from "./components/RadarWorkspace";
import { RecordsTable } from "./components/RecordsTable";
import {
  RecordsToolbar,
  deriveRecordsFilterCounts,
} from "./components/RecordsToolbar";
import { ScheduleBar } from "./components/ScheduleBar";
import { SourceHeader } from "./components/SourceHeader";
import { StateBanner } from "./components/StateBanner";
import { useRadarsAndAlerts } from "./hooks/useRadarsAndAlerts";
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
type ActiveView = "source" | "radar" | "create-radar" | "alerts" | "explore";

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
  const sseEventHandlerRef = useRef<((event: SSEEvent) => void) | null>(null);
  const sseReconnectHandlerRef = useRef<(() => void) | null>(null);
  const externalOnSseEvent = monitorOptions.onSseEvent;
  const externalOnSseReconnect = monitorOptions.onSseReconnect;

  const handleForwardSseEvent = useCallback(
    (event: SSEEvent): void => {
      externalOnSseEvent?.(event);
      sseEventHandlerRef.current?.(event);
    },
    [externalOnSseEvent],
  );

  const handleForwardSseReconnect = useCallback((): void => {
    externalOnSseReconnect?.();
    sseReconnectHandlerRef.current?.();
  }, [externalOnSseReconnect]);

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
    isRebaselining,
    isStartingRepair,
    isMutatingExplore,
    llmConfigured,
    error,
    runNotice,
    rebaselineError,
    rebaselineNotice,
    repairError,
    repairNotice,
    selectSource,
    refresh,
    triggerRun,
    rebaselineSourceAction,
    clearRebaselineFeedback,
    triggerRepairAction,
    clearRepairFeedback,
    startExplore,
    approveSession,
    rejectSession,
    reExplore,
    deleteSource,
    loadMoreRecords,
    loadMoreEvents,
    clearRunNotice,
  } = useSourceMonitor({
    ...monitorOptions,
    onSseEvent: handleForwardSseEvent,
    onSseReconnect: handleForwardSseReconnect,
  });

  const handleRefreshSourcesAfterM3Mutation = useCallback((): void => {
    void refresh();
  }, [refresh]);

  const {
    radars,
    selectedRadarId,
    selectRadar,
    radarDetail,
    radarDetailLoading,
    radarDetailError,
    sourceBriefs,
    alerts,
    alertsNextCursor,
    alertsLoading,
    alertsLoadingMore,
    alertsError,
    unreadAlertCount,
    alertsUnreadOnly,
    alertsRadarFilter,
    feedbackByKey,
    isMutatingRadar,
    radarActionError,
    radarActionNotice,
    runningRadarIds,
    isUpdatingSchedule,
    scheduleError,
    isMutatingAlert,
    isMutatingFeedback,
    feedbackError,
    loadMoreAlerts,
    setAlertsFilter,
    createRadarAction,
    updateRadarAction,
    deleteRadarAction,
    triggerRadarRunAction,
    updateSourceScheduleAction,
    markAlertReadAction,
    markAllAlertsReadAction,
    submitFeedbackAction,
    deleteFeedbackAction,
    handleSseEvent: handleRadarsSseEvent,
    refreshRadars,
    refreshRadarDetail,
    refreshAlerts,
    refreshAll: refreshAllRadarsAndAlerts,
    clearRadarActionError,
    clearRadarActionNotice,
    clearScheduleError,
    clearFeedbackError,
  } = useRadarsAndAlerts({
    activeSourceId: selectedSourceId,
    onSourceScheduleUpdated: handleRefreshSourcesAfterM3Mutation,
    onRadarMembershipChanged: handleRefreshSourcesAfterM3Mutation,
  });

  sseEventHandlerRef.current = handleRadarsSseEvent;
  sseReconnectHandlerRef.current = () => {
    void refreshAllRadarsAndAlerts();
  };

  const [activeView, setActiveView] = useState<ActiveView>("source");
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("records");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RecordsFilterMode>("all");
  const [showBriefHistory, setShowBriefHistory] = useState(false);

  const effectiveView: ActiveView =
    activeView === "radar" && selectedRadarId === null ? "source" : activeView;

  const returnViewRef = useRef<"source" | "radar">("source");
  const prevEffectiveViewRef = useRef<ActiveView>(effectiveView);
  const prevSelectedSourceIdRef = useRef<string | null>(selectedSourceId);
  const recordsTabRef = useRef<HTMLButtonElement | null>(null);
  const changesTabRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (activeView === "radar" && selectedRadarId === null) {
      setActiveView("source");
    }
  }, [activeView, selectedRadarId]);

  useEffect(() => {
    const prevView = prevEffectiveViewRef.current;
    prevEffectiveViewRef.current = effectiveView;
    if (
      prevView === "alerts" &&
      effectiveView !== "alerts" &&
      alertsRadarFilter !== null
    ) {
      setAlertsFilter({ radarId: null });
    }
  }, [effectiveView, alertsRadarFilter, setAlertsFilter]);

  useEffect(() => {
    const previousId = prevSelectedSourceIdRef.current;
    prevSelectedSourceIdRef.current = selectedSourceId;
    if (previousId !== null && selectedSourceId !== previousId) {
      setQuery("");
      setFilter("all");
      setActiveTab("records");
      setShowBriefHistory(false);
      clearScheduleError();
      clearFeedbackError();
      clearRebaselineFeedback();
      clearRepairFeedback();
    }
  }, [
    selectedSourceId,
    clearFeedbackError,
    clearRebaselineFeedback,
    clearRepairFeedback,
    clearScheduleError,
  ]);

  const handleSelectSource = useCallback(
    (sourceId: string): void => {
      const trimmed = sourceId.trim();
      const returningFromOtherView = effectiveView !== "source";
      setActiveView("source");
      if (returningFromOtherView) {
        clearFeedbackError();
      }
      if (trimmed.length > 0 && trimmed !== selectedSourceId) {
        setQuery("");
        setFilter("all");
        setActiveTab("records");
        setShowBriefHistory(false);
        clearScheduleError();
        clearFeedbackError();
        clearRebaselineFeedback();
        clearRepairFeedback();
      }
      selectSource(sourceId);
    },
    [
      effectiveView,
      selectSource,
      selectedSourceId,
      clearFeedbackError,
      clearRebaselineFeedback,
      clearRepairFeedback,
      clearScheduleError,
    ],
  );

  const handleStartCreate = useCallback((): void => {
    setActiveView("explore");
  }, []);

  const handleCancelCreate = useCallback((): void => {
    setActiveView("source");
  }, []);

  const handleStartExplore = useCallback(
    async (payload: ExploreStartRequest) => {
      const res = await startExplore(payload);
      setActiveView("source");
      return res;
    },
    [startExplore],
  );

  const handleSelectRadar = useCallback(
    (radarId: string): void => {
      clearFeedbackError();
      setActiveView("radar");
      if (radarId === selectedRadarId) {
        void refreshRadarDetail();
      } else {
        selectRadar(radarId);
      }
    },
    [clearFeedbackError, selectRadar, selectedRadarId, refreshRadarDetail],
  );

  const handleOpenCreateRadar = useCallback((): void => {
    returnViewRef.current =
      effectiveView === "radar" && selectedRadarId !== null
        ? "radar"
        : "source";
    clearRadarActionError();
    clearRadarActionNotice();
    setActiveView("create-radar");
  }, [
    effectiveView,
    selectedRadarId,
    clearRadarActionError,
    clearRadarActionNotice,
  ]);

  const handleCancelCreateRadar = useCallback((): void => {
    clearRadarActionError();
    setActiveView(
      returnViewRef.current === "radar" && selectedRadarId !== null
        ? "radar"
        : "source",
    );
  }, [clearRadarActionError, selectedRadarId]);

  const handleCreateRadar = useCallback(
    async (payload: RadarCreateInput) => {
      const created = await createRadarAction(payload);
      if (created !== null) {
        setActiveView("radar");
      }
      return created;
    },
    [createRadarAction],
  );

  const handleDeleteRadar = useCallback(
    async (radarId: string): Promise<boolean> => {
      const deleted = await deleteRadarAction(radarId);
      if (deleted) {
        setActiveView("source");
      }
      return deleted;
    },
    [deleteRadarAction],
  );

  const handleOpenAlerts = useCallback((): void => {
    if (effectiveView === "alerts") {
      setActiveView(
        returnViewRef.current === "radar" && selectedRadarId !== null
          ? "radar"
          : "source",
      );
      return;
    }
    returnViewRef.current =
      effectiveView === "radar" && selectedRadarId !== null
        ? "radar"
        : "source";
    setActiveView("alerts");
    void refreshAlerts();
  }, [effectiveView, selectedRadarId, refreshAlerts]);

  const handleCloseAlerts = useCallback((): void => {
    setActiveView(
      returnViewRef.current === "radar" && selectedRadarId !== null
        ? "radar"
        : "source",
    );
  }, [selectedRadarId]);

  const handleUpdateSchedule = useCallback(
    async (sourceId: string, patch: SourceScheduleUpdateRequest) => {
      const updated = await updateSourceScheduleAction(sourceId, patch);
      if (
        updated !== null &&
        patch.radar_id === undefined &&
        selectedRadarId !== null
      ) {
        void refreshRadarDetail();
      }
      return updated;
    },
    [updateSourceScheduleAction, selectedRadarId, refreshRadarDetail],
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
    async (sourceId: string): Promise<boolean> => {
      const deleted = await deleteSource(sourceId);
      if (deleted) {
        void refreshRadars();
      }
      return deleted;
    },
    [deleteSource, refreshRadars],
  );

  const handleTriggerRun = useCallback((): void => {
    void triggerRun();
  }, [triggerRun]);

  const handleRebaselineSource = useCallback(
    async (sourceId: string) => {
      const result = await rebaselineSourceAction(sourceId);
      if (result !== null) {
        void refreshAllRadarsAndAlerts();
      }
      return result;
    },
    [rebaselineSourceAction, refreshAllRadarsAndAlerts],
  );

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

  const sourceNamesById = useMemo<Readonly<Record<string, string>>>(() => {
    const map: Record<string, string> = {};
    for (const source of sources) {
      map[source.source_id] = source.name;
    }
    if (radarDetail !== null) {
      for (const source of radarDetail.sources) {
        map[source.source_id] = source.name;
      }
    }
    return map;
  }, [sources, radarDetail]);

  const normalizedApiError = useMemo(
    () => sanitizeSingleLineError(error),
    [error],
  );

  const normalizedFeedbackError = useMemo(
    () => sanitizeSingleLineError(feedbackError),
    [feedbackError],
  );

  const normalizedRadarDetailError = useMemo(
    () => sanitizeSingleLineError(radarDetailError),
    [radarDetailError],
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
    if (effectiveView === "explore") {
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

    if (effectiveView === "create-radar") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <RadarWorkspace
            mode="create"
            sources={sources}
            isMutating={isMutatingRadar}
            error={radarActionError}
            onCreate={handleCreateRadar}
            onCancel={handleCancelCreateRadar}
          />
        </>
      );
    }

    if (effectiveView === "alerts") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <AlertsPanel
            alerts={alerts}
            unreadCount={unreadAlertCount}
            radars={radars}
            unreadOnly={alertsUnreadOnly}
            radarFilter={alertsRadarFilter}
            nextCursor={alertsNextCursor}
            isLoading={alertsLoading}
            loadingMore={alertsLoadingMore}
            isMutating={isMutatingAlert}
            error={alertsError}
            sourceNamesById={sourceNamesById}
            onFilterChange={setAlertsFilter}
            onMarkRead={markAlertReadAction}
            onMarkAllRead={markAllAlertsReadAction}
            onLoadMore={loadMoreAlerts}
            onOpenSource={handleSelectSource}
            onOpenRadar={handleSelectRadar}
            onClose={handleCloseAlerts}
            now={now}
          />
        </>
      );
    }

    if (effectiveView === "radar") {
      if (radarDetail !== null) {
        return (
          <>
            {renderFallbackBanners({ includeApiError: false })}
            <RadarWorkspace
              mode="detail"
              radar={radarDetail}
              allSources={sources}
              isBatchRunning={
                runningRadarIds.has(radarDetail.radar_id) ||
                radarDetail.batch_running
              }
              isMutating={isMutatingRadar}
              notice={radarActionNotice}
              error={radarActionError ?? feedbackError}
              feedbackByKey={feedbackByKey}
              feedbackBusy={isMutatingFeedback}
              onTriggerRun={triggerRadarRunAction}
              onUpdate={updateRadarAction}
              onDelete={handleDeleteRadar}
              onSelectSource={handleSelectSource}
              onSubmitFeedback={submitFeedbackAction}
              onDeleteFeedback={deleteFeedbackAction}
              onDismissNotice={clearRadarActionNotice}
              now={now}
            />
          </>
        );
      }

      if (radarDetailLoading) {
        return (
          <>
            {renderFallbackBanners({ includeApiError: false })}
            <div className="workspace-status" role="status" aria-busy="true">
              <RefreshIcon className="spin" />
              <span>Radar yükleniyor…</span>
            </div>
          </>
        );
      }

      if (normalizedRadarDetailError !== null) {
        return (
          <>
            {renderFallbackBanners({ includeApiError: false })}
            <div className="state-banners">
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-banner="radar-load-error"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{normalizedRadarDetailError}</p>
                </div>
                <div className="state-banner-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={() => {
                      void refreshRadarDetail();
                    }}
                  >
                    <RefreshIcon />
                    <span>Tekrar dene</span>
                  </button>
                </div>
              </div>
            </div>
          </>
        );
      }

      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <div className="empty-state" data-empty="radar-missing">
            <span className="empty-state-icon">
              <InboxIcon />
            </span>
            <p className="empty-state-body">
              <strong>Seçili radar bulunamadı.</strong> Kenar çubuğundan başka
              bir radar ya da kaynak seçebilirsiniz.
            </p>
            <div className="empty-state-actions">
              <button
                type="button"
                className="btn quiet"
                onClick={() => setActiveView("source")}
              >
                Kaynaklara dön
              </button>
            </div>
          </div>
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
      const latestBrief = sourceBriefs[0] ?? null;
      const olderBriefs = sourceBriefs.slice(1);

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
            sourceId={detail.source_id}
            detail={detail}
            operationalState={operationalState}
            runNotice={runNotice}
            apiError={error}
            onRetry={handleRefresh}
            onDismissNotice={clearRunNotice}
            onRebaseline={handleRebaselineSource}
            isRebaselining={isRebaselining}
            rebaselineError={rebaselineError}
            rebaselineNotice={rebaselineNotice}
            onDismissRebaselineFeedback={clearRebaselineFeedback}
            llmConfigured={llmConfigured}
            onTriggerRepair={triggerRepairAction}
            isStartingRepair={isStartingRepair}
            repairError={repairError}
            repairNotice={repairNotice}
            onDismissRepairFeedback={clearRepairFeedback}
          />

          {!isExploring ? (
            <ScheduleBar
              source={detail}
              radars={radars}
              busy={isUpdatingSchedule}
              error={scheduleError}
              onUpdateSchedule={handleUpdateSchedule}
              now={now}
            />
          ) : null}

          {!isExploring && latestBrief !== null ? (
            <section
              className="source-brief-section"
              aria-label="Son değişiklik özeti"
            >
              <BriefCard
                brief={latestBrief}
                heading="Değişiklik Özeti"
                sourceNamesById={sourceNamesById}
                feedbackByKey={feedbackByKey}
                feedbackBusy={isMutatingFeedback}
                onSubmitFeedback={submitFeedbackAction}
                onDeleteFeedback={deleteFeedbackAction}
                onSelectSource={handleSelectSource}
                now={now}
              />

              {olderBriefs.length > 0 ? (
                <div className="source-brief-history-wrap">
                  <button
                    type="button"
                    className="btn quiet brief-history-toggle"
                    aria-expanded={showBriefHistory}
                    onClick={() => setShowBriefHistory((prev) => !prev)}
                  >
                    {showBriefHistory
                      ? "Önceki özetleri gizle"
                      : `Önceki özetleri göster (${formatTabCountTr(olderBriefs.length)})`}
                  </button>

                  {showBriefHistory ? (
                    <div className="source-brief-history">
                      {olderBriefs.map((brief) => (
                        <BriefCard
                          key={brief.brief_id}
                          brief={brief}
                          heading="Değişiklik Özeti"
                          sourceNamesById={sourceNamesById}
                          feedbackByKey={feedbackByKey}
                          feedbackBusy={isMutatingFeedback}
                          onSubmitFeedback={submitFeedbackAction}
                          onDeleteFeedback={deleteFeedbackAction}
                          onSelectSource={handleSelectSource}
                          now={now}
                        />
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </section>
          ) : null}

          {normalizedFeedbackError !== null ? (
            <div className="state-banners">
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-banner="feedback-error"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{normalizedFeedbackError}</p>
                </div>
                <div className="state-banner-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={clearFeedbackError}
                  >
                    Kapat
                  </button>
                </div>
              </div>
            </div>
          ) : null}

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
                    sourceRadarId={detail.radar_id ?? null}
                    feedbackByKey={feedbackByKey}
                    feedbackBusy={isMutatingFeedback}
                    onSubmitFeedback={submitFeedbackAction}
                    onDeleteFeedback={deleteFeedbackAction}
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

  const shellView: AppShellView =
    effectiveView === "explore" ? "create-source" : effectiveView;

  return (
    <AppShell
      sources={sources}
      selectedSourceId={selectedSourceId}
      onSelectSource={handleSelectSource}
      sseStatus={sseStatus}
      isCreatingSource={effectiveView === "explore"}
      onStartCreate={handleStartCreate}
      activeView={shellView}
      radars={radars}
      selectedRadarId={selectedRadarId}
      onSelectRadar={handleSelectRadar}
      onOpenCreateRadar={handleOpenCreateRadar}
      unreadAlertCount={unreadAlertCount}
      onOpenAlerts={handleOpenAlerts}
    >
      {renderWorkspaceContent()}
    </AppShell>
  );
}

export default App;
