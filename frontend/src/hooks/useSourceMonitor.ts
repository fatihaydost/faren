import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  fetchSourceChangeEvents,
  fetchSourceDetail,
  fetchSourceRecords,
  fetchSources,
  triggerSourceRun,
  type ChangeEventDTO,
  type RecordDTO,
  type SourceDetailDTO,
  type SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  createSSEConnection,
  type ConnectionStatus,
  type EventSourceFactory,
  type SSEConnectionOptions,
  type SSEEvent,
} from "../api/sseClient";

export const DEFAULT_EVENTS_URL = "/api/events";
export const DEFAULT_INVALIDATION_DEBOUNCE_MS = 80;
export const DEFAULT_RECORDS_PAGE_LIMIT = 50;
export const DEFAULT_EVENTS_PAGE_LIMIT = 50;
export const RUN_CONFLICT_NOTICE_TR = "Kontrol zaten sürüyor";

const FALLBACK_LOAD_ERROR_TR = "Veriler yüklenirken bir hata oluştu";
const FALLBACK_RUN_ERROR_TR = "Kontrol başlatılamadı";

export interface SourceMonitorClient {
  readonly fetchSources: typeof fetchSources;
  readonly fetchSourceDetail: typeof fetchSourceDetail;
  readonly fetchSourceRecords: typeof fetchSourceRecords;
  readonly fetchSourceChangeEvents: typeof fetchSourceChangeEvents;
  readonly triggerSourceRun: typeof triggerSourceRun;
}

export interface UseSourceMonitorOptions {
  readonly eventsUrl?: string;
  readonly eventSourceFactory?: EventSourceFactory;
  readonly reconnectDelayMs?: number;
  readonly heartbeatTimeoutMs?: number;
  readonly invalidationDebounceMs?: number;
  readonly recordsPageLimit?: number;
  readonly eventsPageLimit?: number;
  readonly initialSourceId?: string | null;
  readonly client?: Partial<SourceMonitorClient>;
}

export interface UseSourceMonitorResult {
  readonly sources: readonly SourceSummaryDTO[];
  readonly selectedSourceId: string | null;
  readonly detail: SourceDetailDTO | null;
  readonly records: readonly RecordDTO[];
  readonly recordsTotalCount: number;
  readonly recordsNextCursor: string | null;
  readonly recordsIsStale: boolean;
  readonly changeEvents: readonly ChangeEventDTO[];
  readonly eventsTotalCount: number;
  readonly eventsNextCursor: string | null;
  readonly sseStatus: ConnectionStatus;
  readonly isInitialLoading: boolean;
  readonly isSourceLoading: boolean;
  readonly isRefreshing: boolean;
  readonly isLoadingMoreRecords: boolean;
  readonly isLoadingMoreEvents: boolean;
  readonly isRunning: boolean;
  readonly error: string | null;
  readonly runNotice: string | null;
  readonly selectSource: (sourceId: string) => void;
  readonly refresh: () => Promise<void>;
  readonly triggerRun: () => Promise<void>;
  readonly loadMoreRecords: () => Promise<void>;
  readonly loadMoreEvents: () => Promise<void>;
  readonly clearRunNotice: () => void;
}

type PendingInvalidationScope = "none" | "sources_only" | "full";

interface RefreshAllOptions {
  readonly isInitial?: boolean;
  readonly reconcileRunningFromServer?: boolean;
}

const DEFAULT_CLIENT: SourceMonitorClient = {
  fetchSources,
  fetchSourceDetail,
  fetchSourceRecords,
  fetchSourceChangeEvents,
  triggerSourceRun,
};

function isAbortError(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted === true) {
    return true;
  }
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

function formatErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.detail.trim().length > 0) {
    return error.detail.trim();
  }
  if (error instanceof Error && error.message.trim().length > 0) {
    return error.message.trim();
  }
  return fallback;
}

function normalizeDebounceMs(value: number | undefined): number {
  if (value !== undefined && Number.isFinite(value) && value >= 0) {
    return value;
  }
  return DEFAULT_INVALIDATION_DEBOUNCE_MS;
}

function normalizePageLimit(value: number | undefined, fallback: number): number {
  if (value !== undefined && Number.isSafeInteger(value) && value >= 1) {
    return value;
  }
  return fallback;
}

function normalizeInitialSourceId(
  value: string | null | undefined,
): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

interface SourceBundleResult {
  readonly detail: SourceDetailDTO;
  readonly records: Awaited<ReturnType<typeof fetchSourceRecords>>;
  readonly events: Awaited<ReturnType<typeof fetchSourceChangeEvents>>;
}

function appendUniqueByKey<T>(
  previous: readonly T[],
  incoming: readonly T[],
  getKey: (item: T) => string,
): T[] {
  const seen = new Set<string>();
  const merged: T[] = [];

  for (const item of previous) {
    const key = getKey(item);
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }
  for (const item of incoming) {
    const key = getKey(item);
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }

  return merged;
}

async function fetchSourceBundle(
  client: SourceMonitorClient,
  sourceId: string,
  recordsLimit: number,
  eventsLimit: number,
  signal: AbortSignal,
): Promise<SourceBundleResult> {
  const [detail, records, events] = await Promise.all([
    client.fetchSourceDetail(sourceId, signal),
    client.fetchSourceRecords(sourceId, {
      status: "all",
      limit: recordsLimit,
      signal,
    }),
    client.fetchSourceChangeEvents(sourceId, {
      limit: eventsLimit,
      signal,
    }),
  ]);
  return { detail, records, events };
}

function setsEqual(
  left: ReadonlySet<string>,
  right: ReadonlySet<string>,
): boolean {
  if (left.size !== right.size) {
    return false;
  }
  for (const item of left) {
    if (!right.has(item)) {
      return false;
    }
  }
  return true;
}

function resolveClient(
  overrides: Partial<SourceMonitorClient> | undefined,
): SourceMonitorClient {
  if (overrides === undefined) {
    return DEFAULT_CLIENT;
  }
  return {
    fetchSources: overrides.fetchSources ?? DEFAULT_CLIENT.fetchSources,
    fetchSourceDetail:
      overrides.fetchSourceDetail ?? DEFAULT_CLIENT.fetchSourceDetail,
    fetchSourceRecords:
      overrides.fetchSourceRecords ?? DEFAULT_CLIENT.fetchSourceRecords,
    fetchSourceChangeEvents:
      overrides.fetchSourceChangeEvents ??
      DEFAULT_CLIENT.fetchSourceChangeEvents,
    triggerSourceRun:
      overrides.triggerSourceRun ?? DEFAULT_CLIENT.triggerSourceRun,
  };
}

/**
 * Coordinates M1 source monitoring state: initial REST hydration, coalesced SSE
 * invalidation, full reconnect hydration on disconnected -> connected transitions,
 * abort-safe source switching, manual run triggering with 409 conflict handling,
 * and cursor pagination for records and change events.
 */
export function useSourceMonitor(
  options: UseSourceMonitorOptions = {},
): UseSourceMonitorResult {
  const eventsUrl = options.eventsUrl ?? DEFAULT_EVENTS_URL;
  const reconnectDelayMs = options.reconnectDelayMs;
  const heartbeatTimeoutMs = options.heartbeatTimeoutMs;

  const initialPreferredSourceId = normalizeInitialSourceId(
    options.initialSourceId,
  );

  const [sources, setSources] = useState<readonly SourceSummaryDTO[]>([]);
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(
    initialPreferredSourceId,
  );
  const [detail, setDetail] = useState<SourceDetailDTO | null>(null);
  const [records, setRecords] = useState<readonly RecordDTO[]>([]);
  const [recordsTotalCount, setRecordsTotalCount] = useState(0);
  const [recordsNextCursor, setRecordsNextCursor] = useState<string | null>(
    null,
  );
  const [recordsIsStale, setRecordsIsStale] = useState(false);
  const [changeEvents, setChangeEvents] = useState<readonly ChangeEventDTO[]>(
    [],
  );
  const [eventsTotalCount, setEventsTotalCount] = useState(0);
  const [eventsNextCursor, setEventsNextCursor] = useState<string | null>(null);
  const [sseStatus, setSseStatus] = useState<ConnectionStatus>("connecting");
  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isSourceLoading, setIsSourceLoading] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [isLoadingMoreRecords, setIsLoadingMoreRecords] = useState(false);
  const [isLoadingMoreEvents, setIsLoadingMoreEvents] = useState(false);
  const [runningSourceIds, setRunningSourceIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [error, setError] = useState<string | null>(null);
  const [runNotice, setRunNotice] = useState<string | null>(null);

  // Latest option values kept in refs so callback & effect identities stay stable
  const clientRef = useRef<SourceMonitorClient>(resolveClient(options.client));
  clientRef.current = resolveClient(options.client);

  const eventSourceFactoryRef = useRef<EventSourceFactory | undefined>(
    options.eventSourceFactory,
  );
  eventSourceFactoryRef.current = options.eventSourceFactory;

  const debounceMsRef = useRef<number>(
    normalizeDebounceMs(options.invalidationDebounceMs),
  );
  debounceMsRef.current = normalizeDebounceMs(options.invalidationDebounceMs);

  const recordsPageLimitRef = useRef<number>(
    normalizePageLimit(options.recordsPageLimit, DEFAULT_RECORDS_PAGE_LIMIT),
  );
  recordsPageLimitRef.current = normalizePageLimit(
    options.recordsPageLimit,
    DEFAULT_RECORDS_PAGE_LIMIT,
  );

  const eventsPageLimitRef = useRef<number>(
    normalizePageLimit(options.eventsPageLimit, DEFAULT_EVENTS_PAGE_LIMIT),
  );
  eventsPageLimitRef.current = normalizePageLimit(
    options.eventsPageLimit,
    DEFAULT_EVENTS_PAGE_LIMIT,
  );

  // Lifecycle & mutable state refs for async race guards
  const mountedRef = useRef(false);
  const selectedSourceIdRef = useRef<string | null>(initialPreferredSourceId);
  const recordsNextCursorRef = useRef<string | null>(null);
  const eventsNextCursorRef = useRef<string | null>(null);
  const isLoadingMoreRecordsRef = useRef(false);
  const isLoadingMoreEventsRef = useRef(false);

  // Monotonically increasing request sequence guards
  const sourcesSeqRef = useRef(0);
  const sourceDataSeqRef = useRef(0);
  const recordsMoreSeqRef = useRef(0);
  const eventsMoreSeqRef = useRef(0);
  const lastErrorFromSourcesOnlyRef = useRef(false);

  // Active AbortControllers
  const sourcesControllerRef = useRef<AbortController | null>(null);
  const sourceDataControllerRef = useRef<AbortController | null>(null);
  const recordsMoreControllerRef = useRef<AbortController | null>(null);
  const eventsMoreControllerRef = useRef<AbortController | null>(null);
  const runControllersRef = useRef<Set<AbortController>>(new Set());

  // Coalesced SSE invalidation timer & scope
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingInvalidationScopeRef =
    useRef<PendingInvalidationScope>("none");

  // Running state tracking per source ID
  const manualRunningIdsRef = useRef<Set<string>>(new Set());
  const activeManualRunBySourceRef = useRef<Map<string, AbortController>>(
    new Map(),
  );
  const sseRunningIdsRef = useRef<Set<string>>(new Set());
  const serverRunningIdsRef = useRef<Set<string>>(new Set());
  const lastFinishedRunIdBySourceRef = useRef<Map<string, string>>(new Map());

  const syncRunningState = useCallback((): void => {
    if (!mountedRef.current) {
      return;
    }
    const merged = new Set<string>();
    for (const id of manualRunningIdsRef.current) {
      merged.add(id);
    }
    for (const id of sseRunningIdsRef.current) {
      merged.add(id);
    }
    for (const id of serverRunningIdsRef.current) {
      merged.add(id);
    }
    setRunningSourceIds((prev) => (setsEqual(prev, merged) ? prev : merged));
  }, []);

  const clearDebounceTimer = useCallback((): void => {
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    pendingInvalidationScopeRef.current = "none";
  }, []);

  const abortPaginationRequests = useCallback((): void => {
    recordsMoreControllerRef.current?.abort();
    recordsMoreControllerRef.current = null;
    recordsMoreSeqRef.current += 1;
    if (isLoadingMoreRecordsRef.current) {
      isLoadingMoreRecordsRef.current = false;
      if (mountedRef.current) {
        setIsLoadingMoreRecords(false);
      }
    }

    eventsMoreControllerRef.current?.abort();
    eventsMoreControllerRef.current = null;
    eventsMoreSeqRef.current += 1;
    if (isLoadingMoreEventsRef.current) {
      isLoadingMoreEventsRef.current = false;
      if (mountedRef.current) {
        setIsLoadingMoreEvents(false);
      }
    }
  }, []);

  const clearSelectedSourceData = useCallback((): void => {
    recordsNextCursorRef.current = null;
    eventsNextCursorRef.current = null;
    setDetail(null);
    setRecords([]);
    setRecordsTotalCount(0);
    setRecordsNextCursor(null);
    setRecordsIsStale(false);
    setChangeEvents([]);
    setEventsTotalCount(0);
    setEventsNextCursor(null);
  }, []);

  const applyServerRunningHintForDetail = useCallback(
    (nextDetail: SourceDetailDTO): void => {
      if (nextDetail.last_run_status === "running") {
        serverRunningIdsRef.current.add(nextDetail.source_id);
      } else {
        serverRunningIdsRef.current.delete(nextDetail.source_id);
      }
      syncRunningState();
    },
    [syncRunningState],
  );

  const reconcileRunningSetsFromSources = useCallback(
    (nextSources: readonly SourceSummaryDTO[]): void => {
      const presentIds = new Set(nextSources.map((s) => s.source_id));

      for (const id of [...sseRunningIdsRef.current]) {
        if (!presentIds.has(id)) {
          sseRunningIdsRef.current.delete(id);
        }
      }
      for (const id of [...serverRunningIdsRef.current]) {
        if (!presentIds.has(id)) {
          serverRunningIdsRef.current.delete(id);
        }
      }

      for (const source of nextSources) {
        if (source.last_run_status === "running") {
          serverRunningIdsRef.current.add(source.source_id);
        } else {
          serverRunningIdsRef.current.delete(source.source_id);
          sseRunningIdsRef.current.delete(source.source_id);
        }
      }
      syncRunningState();
    },
    [syncRunningState],
  );

  const refreshSourcesOnly = useCallback(async (): Promise<void> => {
    if (!mountedRef.current) {
      return;
    }

    sourcesControllerRef.current?.abort();
    const controller = new AbortController();
    sourcesControllerRef.current = controller;
    const sourcesSeq = ++sourcesSeqRef.current;

    try {
      const nextSources = await clientRef.current.fetchSources(
        controller.signal,
      );
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        sourcesSeq !== sourcesSeqRef.current
      ) {
        return;
      }
      setSources(nextSources);
      if (lastErrorFromSourcesOnlyRef.current) {
        lastErrorFromSourcesOnlyRef.current = false;
        setError(null);
      }
    } catch (err: unknown) {
      if (
        !mountedRef.current ||
        sourcesSeq !== sourcesSeqRef.current ||
        isAbortError(err, controller.signal)
      ) {
        return;
      }
      lastErrorFromSourcesOnlyRef.current = true;
      setError(formatErrorMessage(err, FALLBACK_LOAD_ERROR_TR));
    } finally {
      if (sourcesControllerRef.current === controller) {
        sourcesControllerRef.current = null;
      }
    }
  }, []);

  const refreshAll = useCallback(
    async (refreshOptions: RefreshAllOptions = {}): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      const isInitial = refreshOptions.isInitial === true;
      const reconcileRunningFromServer =
        refreshOptions.reconcileRunningFromServer === true;

      clearDebounceTimer();
      sourcesControllerRef.current?.abort();
      sourcesControllerRef.current = null;
      sourceDataControllerRef.current?.abort();
      abortPaginationRequests();

      const controller = new AbortController();
      sourceDataControllerRef.current = controller;
      const sourcesSeq = ++sourcesSeqRef.current;
      const dataSeq = ++sourceDataSeqRef.current;

      const recordsLimit = recordsPageLimitRef.current;
      const eventsLimit = eventsPageLimitRef.current;
      const currentSelectedId = selectedSourceIdRef.current;

      if (isInitial) {
        setIsInitialLoading(true);
      } else {
        setIsRefreshing(true);
      }

      const isStale = (): boolean =>
        !mountedRef.current ||
        controller.signal.aborted ||
        dataSeq !== sourceDataSeqRef.current;

      const applySourceBundle = (
        nextDetail: SourceDetailDTO,
        nextRecords: Awaited<ReturnType<typeof fetchSourceRecords>>,
        nextEvents: Awaited<ReturnType<typeof fetchSourceChangeEvents>>,
      ): void => {
        recordsNextCursorRef.current = nextRecords.next_cursor ?? null;
        eventsNextCursorRef.current = nextEvents.next_cursor ?? null;

        setDetail(nextDetail);
        setRecords(nextRecords.records);
        setRecordsTotalCount(nextRecords.total_count);
        setRecordsNextCursor(nextRecords.next_cursor ?? null);
        setRecordsIsStale(nextRecords.is_stale);
        setChangeEvents(nextEvents.events);
        setEventsTotalCount(nextEvents.total_count);
        setEventsNextCursor(nextEvents.next_cursor ?? null);
        setError(null);
        applyServerRunningHintForDetail(nextDetail);
      };

      try {
        if (isInitial || currentSelectedId === null) {
          const nextSources = await clientRef.current.fetchSources(
            controller.signal,
          );
          if (isStale()) {
            return;
          }

          if (sourcesSeq === sourcesSeqRef.current) {
            setSources(nextSources);
          }
          if (reconcileRunningFromServer) {
            reconcileRunningSetsFromSources(nextSources);
          }

          const preferredId = selectedSourceIdRef.current;
          const resolvedId =
            preferredId !== null &&
            nextSources.some((item) => item.source_id === preferredId)
              ? preferredId
              : (nextSources[0]?.source_id ?? null);

          if (resolvedId !== selectedSourceIdRef.current) {
            selectedSourceIdRef.current = resolvedId;
            setSelectedSourceId(resolvedId);
          }

          if (resolvedId === null) {
            clearSelectedSourceData();
            setError(null);
            return;
          }

          const bundle = await fetchSourceBundle(
            clientRef.current,
            resolvedId,
            recordsLimit,
            eventsLimit,
            controller.signal,
          );
          if (isStale()) {
            return;
          }

          applySourceBundle(bundle.detail, bundle.records, bundle.events);
          return;
        }

        // Subsequent full refresh with known active source: fetch all 4 endpoints in parallel
        const [sourcesRes, detailRes, recordsRes, eventsRes] =
          await Promise.allSettled([
            clientRef.current.fetchSources(controller.signal),
            clientRef.current.fetchSourceDetail(
              currentSelectedId,
              controller.signal,
            ),
            clientRef.current.fetchSourceRecords(currentSelectedId, {
              status: "all",
              limit: recordsLimit,
              signal: controller.signal,
            }),
            clientRef.current.fetchSourceChangeEvents(currentSelectedId, {
              limit: eventsLimit,
              signal: controller.signal,
            }),
          ]);

        if (isStale()) {
          return;
        }

        if (sourcesRes.status === "rejected") {
          if (isAbortError(sourcesRes.reason, controller.signal)) {
            return;
          }
          setError(
            formatErrorMessage(sourcesRes.reason, FALLBACK_LOAD_ERROR_TR),
          );
          return;
        }

        const nextSources = sourcesRes.value;
        if (sourcesSeq === sourcesSeqRef.current) {
          setSources(nextSources);
        }
        if (reconcileRunningFromServer) {
          reconcileRunningSetsFromSources(nextSources);
        }

        const selectedStillPresent = nextSources.some(
          (item) => item.source_id === currentSelectedId,
        );

        if (selectedStillPresent) {
          if (detailRes.status === "rejected") {
            if (!isAbortError(detailRes.reason, controller.signal)) {
              setError(
                formatErrorMessage(detailRes.reason, FALLBACK_LOAD_ERROR_TR),
              );
            }
            return;
          }
          if (recordsRes.status === "rejected") {
            if (!isAbortError(recordsRes.reason, controller.signal)) {
              setError(
                formatErrorMessage(recordsRes.reason, FALLBACK_LOAD_ERROR_TR),
              );
            }
            return;
          }
          if (eventsRes.status === "rejected") {
            if (!isAbortError(eventsRes.reason, controller.signal)) {
              setError(
                formatErrorMessage(eventsRes.reason, FALLBACK_LOAD_ERROR_TR),
              );
            }
            return;
          }

          applySourceBundle(detailRes.value, recordsRes.value, eventsRes.value);
          return;
        }

        // Previously selected source no longer exists in /api/sources: fall back cleanly
        const fallbackId = nextSources[0]?.source_id ?? null;
        selectedSourceIdRef.current = fallbackId;
        setSelectedSourceId(fallbackId);
        setRunNotice(null);

        if (fallbackId === null) {
          clearSelectedSourceData();
          setError(null);
          return;
        }

        const fallbackBundle = await fetchSourceBundle(
          clientRef.current,
          fallbackId,
          recordsLimit,
          eventsLimit,
          controller.signal,
        );

        if (isStale()) {
          return;
        }

        applySourceBundle(
          fallbackBundle.detail,
          fallbackBundle.records,
          fallbackBundle.events,
        );
      } catch (err: unknown) {
        if (isStale() || isAbortError(err, controller.signal)) {
          return;
        }
        setError(formatErrorMessage(err, FALLBACK_LOAD_ERROR_TR));
      } finally {
        if (sourceDataControllerRef.current === controller) {
          sourceDataControllerRef.current = null;
        }
        if (mountedRef.current && dataSeq === sourceDataSeqRef.current) {
          setIsInitialLoading(false);
          setIsSourceLoading(false);
          setIsRefreshing(false);
        }
      }
    },
    [
      abortPaginationRequests,
      applyServerRunningHintForDetail,
      clearDebounceTimer,
      clearSelectedSourceData,
      reconcileRunningSetsFromSources,
    ],
  );

  const loadSelectedSourceBundle = useCallback(
    async (targetSourceId: string): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      sourceDataControllerRef.current?.abort();
      abortPaginationRequests();

      const controller = new AbortController();
      sourceDataControllerRef.current = controller;
      const dataSeq = ++sourceDataSeqRef.current;

      const recordsLimit = recordsPageLimitRef.current;
      const eventsLimit = eventsPageLimitRef.current;

      setIsSourceLoading(true);
      setIsRefreshing(false);

      const isStale = (): boolean =>
        !mountedRef.current ||
        controller.signal.aborted ||
        dataSeq !== sourceDataSeqRef.current ||
        selectedSourceIdRef.current !== targetSourceId;

      try {
        const bundle = await fetchSourceBundle(
          clientRef.current,
          targetSourceId,
          recordsLimit,
          eventsLimit,
          controller.signal,
        );

        if (isStale()) {
          return;
        }

        recordsNextCursorRef.current = bundle.records.next_cursor ?? null;
        eventsNextCursorRef.current = bundle.events.next_cursor ?? null;

        setDetail(bundle.detail);
        setRecords(bundle.records.records);
        setRecordsTotalCount(bundle.records.total_count);
        setRecordsNextCursor(bundle.records.next_cursor ?? null);
        setRecordsIsStale(bundle.records.is_stale);
        setChangeEvents(bundle.events.events);
        setEventsTotalCount(bundle.events.total_count);
        setEventsNextCursor(bundle.events.next_cursor ?? null);
        setError(null);
        applyServerRunningHintForDetail(bundle.detail);
      } catch (err: unknown) {
        if (isStale() || isAbortError(err, controller.signal)) {
          return;
        }
        setError(formatErrorMessage(err, FALLBACK_LOAD_ERROR_TR));
      } finally {
        if (sourceDataControllerRef.current === controller) {
          sourceDataControllerRef.current = null;
        }
        if (mountedRef.current && dataSeq === sourceDataSeqRef.current) {
          setIsInitialLoading(false);
          setIsSourceLoading(false);
        }
      }
    },
    [abortPaginationRequests, applyServerRunningHintForDetail],
  );

  const flushInvalidation = useCallback((): void => {
    const scope = pendingInvalidationScopeRef.current;
    clearDebounceTimer();
    if (!mountedRef.current || scope === "none") {
      return;
    }

    if (scope === "full" || selectedSourceIdRef.current === null) {
      void refreshAll();
    } else {
      void refreshSourcesOnly();
    }
  }, [clearDebounceTimer, refreshAll, refreshSourcesOnly]);

  const scheduleInvalidation = useCallback(
    (scope: "sources_only" | "full", immediate: boolean): void => {
      if (!mountedRef.current) {
        return;
      }

      // Preserve the stronger scope ("full" dominates "sources_only") across a burst
      const nextScope: PendingInvalidationScope =
        pendingInvalidationScopeRef.current === "full" || scope === "full"
          ? "full"
          : "sources_only";
      pendingInvalidationScopeRef.current = nextScope;

      if (immediate) {
        flushInvalidation();
        return;
      }

      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current);
      }
      debounceTimerRef.current = setTimeout(() => {
        debounceTimerRef.current = null;
        flushInvalidation();
      }, debounceMsRef.current);
    },
    [flushInvalidation],
  );

  const handleSSEEvent = useCallback(
    (event: SSEEvent): void => {
      if (!mountedRef.current) {
        return;
      }

      const resolveScope = (sourceId: string): "full" | "sources_only" =>
        selectedSourceIdRef.current === null ||
        sourceId === selectedSourceIdRef.current
          ? "full"
          : "sources_only";

      switch (event.type) {
        case "system.heartbeat": {
          return;
        }
        case "run.started": {
          sseRunningIdsRef.current.add(event.source_id);
          syncRunningState();
          scheduleInvalidation(resolveScope(event.source_id), false);
          return;
        }
        case "fetch.completed":
        case "extract.completed":
        case "diff.computed": {
          scheduleInvalidation(resolveScope(event.source_id), false);
          return;
        }
        case "health.changed": {
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
        case "run.finished": {
          lastFinishedRunIdBySourceRef.current.set(
            event.source_id,
            event.run_id,
          );
          sseRunningIdsRef.current.delete(event.source_id);
          manualRunningIdsRef.current.delete(event.source_id);
          activeManualRunBySourceRef.current.delete(event.source_id);
          serverRunningIdsRef.current.delete(event.source_id);
          syncRunningState();
          if (event.source_id === selectedSourceIdRef.current) {
            setRunNotice(null);
          }
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
      }
    },
    [scheduleInvalidation, syncRunningState],
  );

  // Mount hydration and unmount cleanup
  useEffect(() => {
    mountedRef.current = true;
    void refreshAll({ isInitial: true });

    return () => {
      mountedRef.current = false;
      clearDebounceTimer();
      sourcesControllerRef.current?.abort();
      sourcesControllerRef.current = null;
      sourceDataControllerRef.current?.abort();
      sourceDataControllerRef.current = null;
      recordsMoreControllerRef.current?.abort();
      recordsMoreControllerRef.current = null;
      eventsMoreControllerRef.current?.abort();
      eventsMoreControllerRef.current = null;
      for (const controller of runControllersRef.current) {
        controller.abort();
      }
      runControllersRef.current.clear();
      activeManualRunBySourceRef.current.clear();
    };
  }, [clearDebounceTimer, refreshAll]);

  // SSE subscription & disconnected -> connected full reconnect hydration
  useEffect(() => {
    let effectActive = true;
    let wasDisconnected = false;

    const sseOptions: SSEConnectionOptions = {
      ...(reconnectDelayMs === undefined ? {} : { reconnectDelayMs }),
      ...(heartbeatTimeoutMs === undefined ? {} : { heartbeatTimeoutMs }),
    };

    const delegatedEventSourceFactory: EventSourceFactory = (
      targetUrl: string,
    ) => {
      const currentFactory = eventSourceFactoryRef.current;
      if (currentFactory !== undefined) {
        return currentFactory(targetUrl);
      }
      if (typeof globalThis.EventSource !== "function") {
        throw new Error("EventSource is not available in this environment");
      }
      return new globalThis.EventSource(targetUrl);
    };

    const connection = createSSEConnection(
      eventsUrl,
      {
        onStatusChange: (nextStatus) => {
          if (!effectActive || !mountedRef.current) {
            return;
          }
          setSseStatus(nextStatus);

          if (nextStatus === "disconnected") {
            wasDisconnected = true;
            clearDebounceTimer();
          } else if (nextStatus === "connected" && wasDisconnected) {
            wasDisconnected = false;
            void refreshAll({ reconcileRunningFromServer: true });
          }
        },
        onEvent: (event) => {
          if (!effectActive || !mountedRef.current) {
            return;
          }
          handleSSEEvent(event);
        },
      },
      delegatedEventSourceFactory,
      sseOptions,
    );

    return () => {
      effectActive = false;
      clearDebounceTimer();
      connection.close();
    };
  }, [
    clearDebounceTimer,
    eventsUrl,
    handleSSEEvent,
    heartbeatTimeoutMs,
    reconnectDelayMs,
    refreshAll,
  ]);

  const selectSource = useCallback(
    (nextSourceId: string): void => {
      const trimmed = nextSourceId.trim();
      if (
        !mountedRef.current ||
        trimmed.length === 0 ||
        trimmed === selectedSourceIdRef.current
      ) {
        return;
      }

      // If an SSE invalidation for the previous source was queued, downgrade it to sidebar-only
      if (pendingInvalidationScopeRef.current === "full") {
        pendingInvalidationScopeRef.current = "sources_only";
      }

      selectedSourceIdRef.current = trimmed;
      setSelectedSourceId(trimmed);
      setRunNotice(null);
      setError(null);
      clearSelectedSourceData();
      void loadSelectedSourceBundle(trimmed);
    },
    [clearSelectedSourceData, loadSelectedSourceBundle],
  );

  const refresh = useCallback(async (): Promise<void> => {
    await refreshAll();
  }, [refreshAll]);

  const triggerRun = useCallback(async (): Promise<void> => {
    const targetSourceId = selectedSourceIdRef.current;
    if (
      !mountedRef.current ||
      targetSourceId === null ||
      manualRunningIdsRef.current.has(targetSourceId)
    ) {
      return;
    }

    const controller = new AbortController();
    runControllersRef.current.add(controller);
    activeManualRunBySourceRef.current.set(targetSourceId, controller);

    manualRunningIdsRef.current.add(targetSourceId);
    syncRunningState();
    setRunNotice(null);
    setError(null);

    const releaseManualRunIfCurrent = (): void => {
      if (activeManualRunBySourceRef.current.get(targetSourceId) === controller) {
        activeManualRunBySourceRef.current.delete(targetSourceId);
        manualRunningIdsRef.current.delete(targetSourceId);
        syncRunningState();
      }
    };

    try {
      const result = await clientRef.current.triggerSourceRun(
        targetSourceId,
        controller.signal,
      );
      if (!mountedRef.current || controller.signal.aborted) {
        return;
      }

      releaseManualRunIfCurrent();

      // If SSE run.finished already refreshed this exact run_id, skip redundant refetch
      const alreadyRefreshedRunId =
        lastFinishedRunIdBySourceRef.current.get(targetSourceId);
      if (alreadyRefreshedRunId === result.run_id) {
        return;
      }

      if (selectedSourceIdRef.current === targetSourceId) {
        await refreshAll();
      } else {
        await refreshSourcesOnly();
      }
    } catch (err: unknown) {
      if (!mountedRef.current || isAbortError(err, controller.signal)) {
        return;
      }

      releaseManualRunIfCurrent();

      if (err instanceof ApiError && err.isConflict) {
        if (selectedSourceIdRef.current === targetSourceId) {
          setRunNotice(RUN_CONFLICT_NOTICE_TR);
          setError(null);
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return;
      }

      if (selectedSourceIdRef.current === targetSourceId) {
        setRunNotice(null);
        setError(formatErrorMessage(err, FALLBACK_RUN_ERROR_TR));
      }
    } finally {
      runControllersRef.current.delete(controller);
    }
  }, [refreshAll, refreshSourcesOnly, syncRunningState]);

  const loadMoreRecords = useCallback(async (): Promise<void> => {
    const targetSourceId = selectedSourceIdRef.current;
    const cursor = recordsNextCursorRef.current;
    if (
      !mountedRef.current ||
      targetSourceId === null ||
      cursor === null ||
      isLoadingMoreRecordsRef.current
    ) {
      return;
    }

    recordsMoreControllerRef.current?.abort();
    const controller = new AbortController();
    recordsMoreControllerRef.current = controller;
    const seq = ++recordsMoreSeqRef.current;
    const baseDataSeq = sourceDataSeqRef.current;

    isLoadingMoreRecordsRef.current = true;
    setIsLoadingMoreRecords(true);

    const isStale = (): boolean =>
      !mountedRef.current ||
      controller.signal.aborted ||
      seq !== recordsMoreSeqRef.current ||
      baseDataSeq !== sourceDataSeqRef.current ||
      selectedSourceIdRef.current !== targetSourceId;

    try {
      const response = await clientRef.current.fetchSourceRecords(
        targetSourceId,
        {
          status: "all",
          limit: recordsPageLimitRef.current,
          cursor,
          signal: controller.signal,
        },
      );
      if (isStale()) {
        return;
      }

      recordsNextCursorRef.current = response.next_cursor ?? null;
      setRecords((prev) =>
        appendUniqueByKey(prev, response.records, (item) => item.record_key),
      );
      setRecordsTotalCount(response.total_count);
      setRecordsNextCursor(response.next_cursor ?? null);
      setRecordsIsStale(response.is_stale);
      setError(null);
    } catch (err: unknown) {
      if (isStale() || isAbortError(err, controller.signal)) {
        return;
      }
      setError(formatErrorMessage(err, FALLBACK_LOAD_ERROR_TR));
    } finally {
      if (recordsMoreControllerRef.current === controller) {
        recordsMoreControllerRef.current = null;
      }
      if (mountedRef.current && seq === recordsMoreSeqRef.current) {
        isLoadingMoreRecordsRef.current = false;
        setIsLoadingMoreRecords(false);
      }
    }
  }, []);

  const loadMoreEvents = useCallback(async (): Promise<void> => {
    const targetSourceId = selectedSourceIdRef.current;
    const cursor = eventsNextCursorRef.current;
    if (
      !mountedRef.current ||
      targetSourceId === null ||
      cursor === null ||
      isLoadingMoreEventsRef.current
    ) {
      return;
    }

    eventsMoreControllerRef.current?.abort();
    const controller = new AbortController();
    eventsMoreControllerRef.current = controller;
    const seq = ++eventsMoreSeqRef.current;
    const baseDataSeq = sourceDataSeqRef.current;

    isLoadingMoreEventsRef.current = true;
    setIsLoadingMoreEvents(true);

    const isStale = (): boolean =>
      !mountedRef.current ||
      controller.signal.aborted ||
      seq !== eventsMoreSeqRef.current ||
      baseDataSeq !== sourceDataSeqRef.current ||
      selectedSourceIdRef.current !== targetSourceId;

    try {
      const response = await clientRef.current.fetchSourceChangeEvents(
        targetSourceId,
        {
          limit: eventsPageLimitRef.current,
          cursor,
          signal: controller.signal,
        },
      );
      if (isStale()) {
        return;
      }

      eventsNextCursorRef.current = response.next_cursor ?? null;
      setChangeEvents((prev) =>
        appendUniqueByKey(prev, response.events, (item) => item.event_id),
      );
      setEventsTotalCount(response.total_count);
      setEventsNextCursor(response.next_cursor ?? null);
      setError(null);
    } catch (err: unknown) {
      if (isStale() || isAbortError(err, controller.signal)) {
        return;
      }
      setError(formatErrorMessage(err, FALLBACK_LOAD_ERROR_TR));
    } finally {
      if (eventsMoreControllerRef.current === controller) {
        eventsMoreControllerRef.current = null;
      }
      if (mountedRef.current && seq === eventsMoreSeqRef.current) {
        isLoadingMoreEventsRef.current = false;
        setIsLoadingMoreEvents(false);
      }
    }
  }, []);

  const clearRunNotice = useCallback((): void => {
    setRunNotice(null);
  }, []);

  const isRunning =
    selectedSourceId !== null && runningSourceIds.has(selectedSourceId);

  return {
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
    isRefreshing,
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
  };
}
