import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  createRadar,
  deleteFeedback,
  deleteRadar,
  fetchAlerts,
  fetchBriefs,
  fetchFeedback,
  fetchRadarDetail,
  fetchRadars,
  markAlertRead,
  markAllAlertsRead,
  submitFeedback,
  triggerRadarRun,
  updateRadar,
  updateSourceSchedule,
  type AlertDTO,
  type AlertsReadAllResponse,
  type BriefDTO,
  type FeedbackCreateRequest,
  type FeedbackDTO,
  type RadarBatchStartResponse,
  type RadarCreateInput,
  type RadarDetailDTO,
  type RadarSummaryDTO,
  type RadarUpdateRequest,
  type SourceDetailDTO,
  type SourceScheduleUpdateRequest,
} from "../api/sourcesClient";
import type { FarenSSEEvent } from "../api/sseClient";

export const DEFAULT_ALERTS_PAGE_LIMIT = 50;
export const DEFAULT_SOURCE_BRIEFS_LIMIT = 10;
export const MAX_ALERTS_WINDOW_LIMIT = 200;
export const FEEDBACK_KEY_SEPARATOR = "\u001f";

export const RADAR_BATCH_CONFLICT_TR =
  "Bu radar için toplu kontrol zaten sürüyor";
export const RADAR_EDIT_CONFLICT_TR =
  "Toplu kontrol sürerken radar değiştirilemez";
export const RADAR_DELETE_CONFLICT_TR =
  "Toplu kontrol sürerken radar silinemez";
export const SCHEDULE_CONFLICT_TR =
  "İlgili radarda toplu kontrol sürerken radar üyeliği değiştirilemez";

const FALLBACK_RADARS_LOAD_ERROR_TR = "Radarlar yüklenirken bir hata oluştu";
const FALLBACK_RADAR_DETAIL_ERROR_TR =
  "Radar ayrıntıları yüklenirken bir hata oluştu";
const FALLBACK_BRIEFS_LOAD_ERROR_TR = "Özetler yüklenirken bir hata oluştu";
const FALLBACK_ALERTS_LOAD_ERROR_TR = "Uyarılar yüklenirken bir hata oluştu";
const FALLBACK_RADAR_CREATE_ERROR_TR = "Radar oluşturulamadı";
const FALLBACK_RADAR_UPDATE_ERROR_TR = "Radar güncellenemedi";
const FALLBACK_RADAR_DELETE_ERROR_TR = "Radar silinemedi";
const FALLBACK_RADAR_RUN_ERROR_TR = "Radar kontrolü başlatılamadı";
const FALLBACK_SCHEDULE_ERROR_TR = "Zamanlama ayarları güncellenemedi";
const FALLBACK_ALERT_READ_ERROR_TR = "Uyarı okundu olarak işaretlenemedi";
const FALLBACK_ALERTS_READ_ALL_ERROR_TR =
  "Uyarılar okundu olarak işaretlenemedi";
const FALLBACK_FEEDBACK_SAVE_ERROR_TR = "Geri bildirim kaydedilemedi";
const FALLBACK_FEEDBACK_DELETE_ERROR_TR = "Geri bildirim kaldırılamadı";

export function makeFeedbackKey(sourceId: string, recordKey: string): string {
  return `${sourceId}${FEEDBACK_KEY_SEPARATOR}${recordKey}`;
}

export interface RadarsAndAlertsClient {
  readonly fetchRadars: typeof fetchRadars;
  readonly createRadar: typeof createRadar;
  readonly fetchRadarDetail: typeof fetchRadarDetail;
  readonly updateRadar: typeof updateRadar;
  readonly deleteRadar: typeof deleteRadar;
  readonly triggerRadarRun: typeof triggerRadarRun;
  readonly updateSourceSchedule: typeof updateSourceSchedule;
  readonly fetchBriefs: typeof fetchBriefs;
  readonly fetchAlerts: typeof fetchAlerts;
  readonly markAlertRead: typeof markAlertRead;
  readonly markAllAlertsRead: typeof markAllAlertsRead;
  readonly fetchFeedback: typeof fetchFeedback;
  readonly submitFeedback: typeof submitFeedback;
  readonly deleteFeedback: typeof deleteFeedback;
}

export interface AlertsFilterUpdate {
  readonly unreadOnly?: boolean;
  readonly radarId?: string | null;
}

export interface UseRadarsAndAlertsOptions {
  readonly activeSourceId?: string | null;
  readonly initialRadarId?: string | null;
  readonly alertsPageLimit?: number;
  readonly sourceBriefsLimit?: number;
  readonly client?: Partial<RadarsAndAlertsClient>;
  readonly onSourceScheduleUpdated?: (detail: SourceDetailDTO) => void;
  readonly onRadarMembershipChanged?: () => void;
}

export interface UseRadarsAndAlertsResult {
  readonly radars: readonly RadarSummaryDTO[];
  readonly radarsLoading: boolean;
  readonly radarsError: string | null;
  readonly selectedRadarId: string | null;
  readonly selectRadar: (id: string | null) => void;
  readonly radarDetail: RadarDetailDTO | null;
  readonly radarDetailLoading: boolean;
  readonly radarDetailError: string | null;
  readonly sourceBriefs: readonly BriefDTO[];
  readonly sourceBriefsLoading: boolean;
  readonly sourceBriefsError: string | null;
  readonly alerts: readonly AlertDTO[];
  readonly alertsNextCursor: string | null;
  readonly alertsLoading: boolean;
  readonly alertsLoadingMore: boolean;
  readonly alertsError: string | null;
  readonly unreadAlertCount: number;
  readonly alertsUnreadOnly: boolean;
  readonly alertsRadarFilter: string | null;
  readonly feedbackByKey: Readonly<Record<string, FeedbackDTO>>;
  readonly isMutatingRadar: boolean;
  readonly radarActionError: string | null;
  readonly radarActionNotice: string | null;
  readonly runningRadarIds: ReadonlySet<string>;
  readonly isUpdatingSchedule: boolean;
  readonly scheduleError: string | null;
  readonly isMutatingAlert: boolean;
  readonly isMutatingFeedback: boolean;
  readonly feedbackError: string | null;
  readonly loadMoreAlerts: () => Promise<void>;
  readonly setAlertsFilter: (filter: AlertsFilterUpdate) => void;
  readonly createRadarAction: (
    body: RadarCreateInput,
  ) => Promise<RadarDetailDTO | null>;
  readonly updateRadarAction: (
    radarId: string,
    body: RadarUpdateRequest,
  ) => Promise<RadarDetailDTO | null>;
  readonly deleteRadarAction: (radarId: string) => Promise<boolean>;
  readonly triggerRadarRunAction: (
    radarId: string,
  ) => Promise<RadarBatchStartResponse | null>;
  readonly updateSourceScheduleAction: (
    sourceId: string,
    body: SourceScheduleUpdateRequest,
  ) => Promise<SourceDetailDTO | null>;
  readonly markAlertReadAction: (alertId: string) => Promise<AlertDTO | null>;
  readonly markAllAlertsReadAction: (
    radarId?: string | null,
  ) => Promise<AlertsReadAllResponse | null>;
  readonly submitFeedbackAction: (
    body: FeedbackCreateRequest,
  ) => Promise<FeedbackDTO | null>;
  readonly deleteFeedbackAction: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => Promise<boolean>;
  readonly handleSseEvent: (event: FarenSSEEvent) => void;
  readonly refreshRadars: () => Promise<void>;
  readonly refreshRadarDetail: () => Promise<void>;
  readonly refreshSourceBriefs: () => Promise<void>;
  readonly refreshAlerts: () => Promise<void>;
  readonly refreshAll: () => Promise<void>;
  readonly clearRadarActionError: () => void;
  readonly clearRadarActionNotice: () => void;
  readonly clearScheduleError: () => void;
  readonly clearFeedbackError: () => void;
}

const DEFAULT_CLIENT: RadarsAndAlertsClient = {
  fetchRadars,
  createRadar,
  fetchRadarDetail,
  updateRadar,
  deleteRadar,
  triggerRadarRun,
  updateSourceSchedule,
  fetchBriefs,
  fetchAlerts,
  markAlertRead,
  markAllAlertsRead,
  fetchFeedback,
  submitFeedback,
  deleteFeedback,
};

function resolveClient(
  overrides: Partial<RadarsAndAlertsClient> | undefined,
): RadarsAndAlertsClient {
  if (overrides === undefined) {
    return DEFAULT_CLIENT;
  }
  return {
    fetchRadars: overrides.fetchRadars ?? DEFAULT_CLIENT.fetchRadars,
    createRadar: overrides.createRadar ?? DEFAULT_CLIENT.createRadar,
    fetchRadarDetail:
      overrides.fetchRadarDetail ?? DEFAULT_CLIENT.fetchRadarDetail,
    updateRadar: overrides.updateRadar ?? DEFAULT_CLIENT.updateRadar,
    deleteRadar: overrides.deleteRadar ?? DEFAULT_CLIENT.deleteRadar,
    triggerRadarRun:
      overrides.triggerRadarRun ?? DEFAULT_CLIENT.triggerRadarRun,
    updateSourceSchedule:
      overrides.updateSourceSchedule ?? DEFAULT_CLIENT.updateSourceSchedule,
    fetchBriefs: overrides.fetchBriefs ?? DEFAULT_CLIENT.fetchBriefs,
    fetchAlerts: overrides.fetchAlerts ?? DEFAULT_CLIENT.fetchAlerts,
    markAlertRead: overrides.markAlertRead ?? DEFAULT_CLIENT.markAlertRead,
    markAllAlertsRead:
      overrides.markAllAlertsRead ?? DEFAULT_CLIENT.markAllAlertsRead,
    fetchFeedback: overrides.fetchFeedback ?? DEFAULT_CLIENT.fetchFeedback,
    submitFeedback: overrides.submitFeedback ?? DEFAULT_CLIENT.submitFeedback,
    deleteFeedback: overrides.deleteFeedback ?? DEFAULT_CLIENT.deleteFeedback,
  };
}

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

function normalizeOptionalId(
  value: string | null | undefined,
): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function normalizePositiveLimit(
  value: number | undefined,
  fallback: number,
): number {
  if (value !== undefined && Number.isSafeInteger(value) && value >= 1) {
    return value;
  }
  return fallback;
}

function computeAlertsRefreshLimit(
  loadedCount: number,
  baseLimit: number,
): number {
  if (loadedCount <= baseLimit) {
    return baseLimit;
  }
  return Math.min(loadedCount, MAX_ALERTS_WINDOW_LIMIT);
}

function appendUniqueAlerts(
  previous: readonly AlertDTO[],
  incoming: readonly AlertDTO[],
): AlertDTO[] {
  const seen = new Set<string>();
  const merged: AlertDTO[] = [];
  for (const item of previous) {
    if (!seen.has(item.alert_id)) {
      seen.add(item.alert_id);
      merged.push(item);
    }
  }
  for (const item of incoming) {
    if (!seen.has(item.alert_id)) {
      seen.add(item.alert_id);
      merged.push(item);
    }
  }
  return merged;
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

/**
 * Companion M3 hook (D6) managing multi-source Radars, Analyst Briefs,
 * cursor-paginated Web Alerts, per-record Feedback votes, schedule updates,
 * and abort-safe SSE invalidations without opening a duplicate EventSource.
 */
export function useRadarsAndAlerts(
  options: UseRadarsAndAlertsOptions = {},
): UseRadarsAndAlertsResult {
  const normalizedActiveSourceId = normalizeOptionalId(options.activeSourceId);
  const initialSelectedRadarId = normalizeOptionalId(options.initialRadarId);

  const [radars, setRadars] = useState<readonly RadarSummaryDTO[]>([]);
  const [radarsLoading, setRadarsLoading] = useState(true);
  const [radarsError, setRadarsError] = useState<string | null>(null);

  const [selectedRadarId, setSelectedRadarId] = useState<string | null>(
    initialSelectedRadarId,
  );
  const [radarDetail, setRadarDetail] = useState<RadarDetailDTO | null>(null);
  const [radarDetailLoading, setRadarDetailLoading] = useState(
    initialSelectedRadarId !== null,
  );
  const [radarDetailError, setRadarDetailError] = useState<string | null>(null);

  const [sourceBriefs, setSourceBriefs] = useState<readonly BriefDTO[]>([]);
  const [sourceBriefsLoading, setSourceBriefsLoading] = useState(
    normalizedActiveSourceId !== null,
  );
  const [sourceBriefsError, setSourceBriefsError] = useState<string | null>(
    null,
  );

  const [alerts, setAlerts] = useState<readonly AlertDTO[]>([]);
  const [alertsNextCursor, setAlertsNextCursor] = useState<string | null>(null);
  const [alertsLoading, setAlertsLoading] = useState(true);
  const [alertsLoadingMore, setAlertsLoadingMore] = useState(false);
  const [alertsError, setAlertsError] = useState<string | null>(null);
  const [unreadAlertCount, setUnreadAlertCount] = useState(0);
  const [alertsUnreadOnly, setAlertsUnreadOnly] = useState(false);
  const [alertsRadarFilter, setAlertsRadarFilter] = useState<string | null>(
    null,
  );

  const [feedbackByKey, setFeedbackByKey] = useState<
    Readonly<Record<string, FeedbackDTO>>
  >({});

  const [isMutatingRadar, setIsMutatingRadar] = useState(false);
  const [radarActionError, setRadarActionError] = useState<string | null>(null);
  const [radarActionNotice, setRadarActionNotice] = useState<string | null>(
    null,
  );
  const [runningRadarIds, setRunningRadarIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [isUpdatingSchedule, setIsUpdatingSchedule] = useState(false);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const [isMutatingAlert, setIsMutatingAlert] = useState(false);
  const [isMutatingFeedback, setIsMutatingFeedback] = useState(false);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);

  // Latest option values kept in refs for stable callback identities
  const clientRef = useRef<RadarsAndAlertsClient>(
    resolveClient(options.client),
  );
  clientRef.current = resolveClient(options.client);

  const alertsPageLimitRef = useRef<number>(
    normalizePositiveLimit(options.alertsPageLimit, DEFAULT_ALERTS_PAGE_LIMIT),
  );
  alertsPageLimitRef.current = normalizePositiveLimit(
    options.alertsPageLimit,
    DEFAULT_ALERTS_PAGE_LIMIT,
  );

  const sourceBriefsLimitRef = useRef<number>(
    normalizePositiveLimit(
      options.sourceBriefsLimit,
      DEFAULT_SOURCE_BRIEFS_LIMIT,
    ),
  );
  sourceBriefsLimitRef.current = normalizePositiveLimit(
    options.sourceBriefsLimit,
    DEFAULT_SOURCE_BRIEFS_LIMIT,
  );

  const onSourceScheduleUpdatedRef = useRef<
    ((detail: SourceDetailDTO) => void) | undefined
  >(options.onSourceScheduleUpdated);
  onSourceScheduleUpdatedRef.current = options.onSourceScheduleUpdated;

  const onRadarMembershipChangedRef = useRef<(() => void) | undefined>(
    options.onRadarMembershipChanged,
  );
  onRadarMembershipChangedRef.current = options.onRadarMembershipChanged;

  // Lifecycle & race-guard refs
  const mountedRef = useRef(false);
  const activeSourceIdRef = useRef<string | null>(normalizedActiveSourceId);
  activeSourceIdRef.current = normalizedActiveSourceId;
  const selectedRadarIdRef = useRef<string | null>(initialSelectedRadarId);
  const alertsRef = useRef<readonly AlertDTO[]>([]);
  const alertsNextCursorRef = useRef<string | null>(null);
  const alertsUnreadOnlyRef = useRef(false);
  const alertsRadarFilterRef = useRef<string | null>(null);
  const isLoadingMoreAlertsRef = useRef(false);

  // Monotonic sequence counters
  const radarsSeqRef = useRef(0);
  const radarDetailSeqRef = useRef(0);
  const sourceBriefsSeqRef = useRef(0);
  const alertsSeqRef = useRef(0);
  const alertsMoreSeqRef = useRef(0);
  const sourceFeedbackSeqRef = useRef(0);
  const radarFeedbackSeqRef = useRef(0);

  // Active AbortControllers
  const radarsControllerRef = useRef<AbortController | null>(null);
  const radarDetailControllerRef = useRef<AbortController | null>(null);
  const sourceBriefsControllerRef = useRef<AbortController | null>(null);
  const alertsControllerRef = useRef<AbortController | null>(null);
  const alertsMoreControllerRef = useRef<AbortController | null>(null);
  const sourceFeedbackControllerRef = useRef<AbortController | null>(null);
  const radarFeedbackControllerRef = useRef<AbortController | null>(null);
  const mutationControllersRef = useRef<Set<AbortController>>(new Set());

  const activeRadarMutationsRef = useRef(0);
  const activeScheduleMutationsRef = useRef(0);
  const activeAlertMutationsRef = useRef(0);
  const activeFeedbackMutationsRef = useRef(0);

  const trackMutationController = useCallback((): AbortController => {
    const controller = new AbortController();
    mutationControllersRef.current.add(controller);
    return controller;
  }, []);

  const releaseMutationController = useCallback(
    (controller: AbortController): void => {
      mutationControllersRef.current.delete(controller);
    },
    [],
  );

  const mergeFeedbackItems = useCallback(
    (items: readonly FeedbackDTO[]): void => {
      if (!mountedRef.current || items.length === 0) {
        return;
      }
      setFeedbackByKey((prev) => {
        const next: Record<string, FeedbackDTO> = { ...prev };
        for (const item of items) {
          next[makeFeedbackKey(item.source_id, item.record_key)] = item;
        }
        return next;
      });
    },
    [],
  );

  const loadFeedbackScope = useCallback(
    async (scope: {
      readonly sourceId?: string | null;
      readonly radarId?: string | null;
    }): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }
      if (!scope.sourceId && !scope.radarId) {
        return;
      }

      const isSourceScope = Boolean(scope.sourceId);
      const controllerRef = isSourceScope
        ? sourceFeedbackControllerRef
        : radarFeedbackControllerRef;
      const seqRef = isSourceScope ? sourceFeedbackSeqRef : radarFeedbackSeqRef;

      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const seq = ++seqRef.current;

      try {
        const response = await clientRef.current.fetchFeedback(
          {
            ...(scope.sourceId ? { sourceId: scope.sourceId } : {}),
            ...(scope.radarId ? { radarId: scope.radarId } : {}),
          },
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== seqRef.current
        ) {
          return;
        }
        mergeFeedbackItems(response.items);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== seqRef.current ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        // Keep feedback load failures quiet so they never block workspace rendering
      } finally {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      }
    },
    [mergeFeedbackItems],
  );

  const refreshRadars = useCallback(async (): Promise<void> => {
    if (!mountedRef.current) {
      return;
    }

    radarsControllerRef.current?.abort();
    const controller = new AbortController();
    radarsControllerRef.current = controller;
    const seq = ++radarsSeqRef.current;

    setRadarsLoading(true);
    try {
      const response = await clientRef.current.fetchRadars(controller.signal);
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        seq !== radarsSeqRef.current
      ) {
        return;
      }
      setRadars(response.radars);
      setRadarsError(null);
      const serverRunning = new Set(
        response.radars
          .filter((item) => item.batch_running)
          .map((item) => item.radar_id),
      );
      setRunningRadarIds((prev) =>
        setsEqual(prev, serverRunning) ? prev : serverRunning,
      );
    } catch (err: unknown) {
      if (
        !mountedRef.current ||
        seq !== radarsSeqRef.current ||
        isAbortError(err, controller.signal)
      ) {
        return;
      }
      setRadarsError(formatErrorMessage(err, FALLBACK_RADARS_LOAD_ERROR_TR));
    } finally {
      if (radarsControllerRef.current === controller) {
        radarsControllerRef.current = null;
      }
      if (mountedRef.current && seq === radarsSeqRef.current) {
        setRadarsLoading(false);
      }
    }
  }, []);

  const loadRadarDetailForId = useCallback(
    async (radarId: string | null): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      radarDetailControllerRef.current?.abort();
      radarDetailControllerRef.current = null;
      const seq = ++radarDetailSeqRef.current;

      if (radarId === null) {
        setRadarDetail(null);
        setRadarDetailError(null);
        setRadarDetailLoading(false);
        return;
      }

      const controller = new AbortController();
      radarDetailControllerRef.current = controller;
      setRadarDetailLoading(true);

      try {
        const detail = await clientRef.current.fetchRadarDetail(
          radarId,
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== radarDetailSeqRef.current ||
          selectedRadarIdRef.current !== radarId
        ) {
          return;
        }
        setRadarDetail(detail);
        setRadarDetailError(null);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== radarDetailSeqRef.current ||
          selectedRadarIdRef.current !== radarId ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        setRadarDetailError(
          formatErrorMessage(err, FALLBACK_RADAR_DETAIL_ERROR_TR),
        );
      } finally {
        if (radarDetailControllerRef.current === controller) {
          radarDetailControllerRef.current = null;
        }
        if (mountedRef.current && seq === radarDetailSeqRef.current) {
          setRadarDetailLoading(false);
        }
      }
    },
    [],
  );

  const loadSourceBriefsForId = useCallback(
    async (sourceId: string | null): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      sourceBriefsControllerRef.current?.abort();
      sourceBriefsControllerRef.current = null;
      const seq = ++sourceBriefsSeqRef.current;

      if (sourceId === null) {
        setSourceBriefs([]);
        setSourceBriefsError(null);
        setSourceBriefsLoading(false);
        return;
      }

      const controller = new AbortController();
      sourceBriefsControllerRef.current = controller;
      setSourceBriefsLoading(true);

      try {
        const response = await clientRef.current.fetchBriefs(
          {
            sourceId,
            limit: sourceBriefsLimitRef.current,
          },
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== sourceBriefsSeqRef.current ||
          activeSourceIdRef.current !== sourceId
        ) {
          return;
        }
        setSourceBriefs(response.items);
        setSourceBriefsError(null);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== sourceBriefsSeqRef.current ||
          activeSourceIdRef.current !== sourceId ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        setSourceBriefsError(
          formatErrorMessage(err, FALLBACK_BRIEFS_LOAD_ERROR_TR),
        );
      } finally {
        if (sourceBriefsControllerRef.current === controller) {
          sourceBriefsControllerRef.current = null;
        }
        if (mountedRef.current && seq === sourceBriefsSeqRef.current) {
          setSourceBriefsLoading(false);
        }
      }
    },
    [],
  );

  const abortAlertsLoadMore = useCallback((): void => {
    alertsMoreControllerRef.current?.abort();
    alertsMoreControllerRef.current = null;
    alertsMoreSeqRef.current += 1;
    if (isLoadingMoreAlertsRef.current) {
      isLoadingMoreAlertsRef.current = false;
      if (mountedRef.current) {
        setAlertsLoadingMore(false);
      }
    }
  }, []);

  const refreshAlertsInternal = useCallback(
    async (refreshOptions: { readonly preserveWindow?: boolean } = {}): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      alertsControllerRef.current?.abort();
      abortAlertsLoadMore();

      const controller = new AbortController();
      alertsControllerRef.current = controller;
      const seq = ++alertsSeqRef.current;

      const limit =
        refreshOptions.preserveWindow === true
          ? computeAlertsRefreshLimit(
              alertsRef.current.length,
              alertsPageLimitRef.current,
            )
          : alertsPageLimitRef.current;

      setAlertsLoading(true);

      try {
        const response = await clientRef.current.fetchAlerts(
          {
            radarId: alertsRadarFilterRef.current,
            unreadOnly: alertsUnreadOnlyRef.current,
            limit,
          },
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== alertsSeqRef.current
        ) {
          return;
        }
        alertsRef.current = response.items;
        alertsNextCursorRef.current = response.next_cursor ?? null;
        setAlerts(response.items);
        setAlertsNextCursor(response.next_cursor ?? null);
        setUnreadAlertCount(response.unread_count);
        setAlertsError(null);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== alertsSeqRef.current ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        setAlertsError(formatErrorMessage(err, FALLBACK_ALERTS_LOAD_ERROR_TR));
      } finally {
        if (alertsControllerRef.current === controller) {
          alertsControllerRef.current = null;
        }
        if (mountedRef.current && seq === alertsSeqRef.current) {
          setAlertsLoading(false);
        }
      }
    },
    [abortAlertsLoadMore],
  );

  const refreshAlerts = useCallback(async (): Promise<void> => {
    await refreshAlertsInternal({ preserveWindow: true });
  }, [refreshAlertsInternal]);

  const refreshRadarDetail = useCallback(async (): Promise<void> => {
    await loadRadarDetailForId(selectedRadarIdRef.current);
  }, [loadRadarDetailForId]);

  const refreshSourceBriefs = useCallback(async (): Promise<void> => {
    await loadSourceBriefsForId(activeSourceIdRef.current);
  }, [loadSourceBriefsForId]);

  const refreshAll = useCallback(async (): Promise<void> => {
    await Promise.all([
      refreshRadars(),
      refreshAlerts(),
      loadSourceBriefsForId(activeSourceIdRef.current),
      loadRadarDetailForId(selectedRadarIdRef.current),
    ]);
  }, [
    loadRadarDetailForId,
    loadSourceBriefsForId,
    refreshAlerts,
    refreshRadars,
  ]);

  // Mount hydration and unmount abort cleanup
  useEffect(() => {
    mountedRef.current = true;
    void refreshRadars();
    void refreshAlertsInternal({ preserveWindow: false });
    if (selectedRadarIdRef.current !== null) {
      void loadRadarDetailForId(selectedRadarIdRef.current);
      void loadFeedbackScope({ radarId: selectedRadarIdRef.current });
    }

    return () => {
      mountedRef.current = false;
      radarsControllerRef.current?.abort();
      radarsControllerRef.current = null;
      radarDetailControllerRef.current?.abort();
      radarDetailControllerRef.current = null;
      sourceBriefsControllerRef.current?.abort();
      sourceBriefsControllerRef.current = null;
      alertsControllerRef.current?.abort();
      alertsControllerRef.current = null;
      alertsMoreControllerRef.current?.abort();
      alertsMoreControllerRef.current = null;
      sourceFeedbackControllerRef.current?.abort();
      sourceFeedbackControllerRef.current = null;
      radarFeedbackControllerRef.current?.abort();
      radarFeedbackControllerRef.current = null;
      for (const controller of mutationControllersRef.current) {
        controller.abort();
      }
      mutationControllersRef.current.clear();
      isLoadingMoreAlertsRef.current = false;
    };
  }, [
    loadFeedbackScope,
    loadRadarDetailForId,
    refreshAlertsInternal,
    refreshRadars,
  ]);

  // React to activeSourceId changes: fetch latest source briefs + feedback votes
  useEffect(() => {
    if (!mountedRef.current) {
      return;
    }
    void loadSourceBriefsForId(normalizedActiveSourceId);
    if (normalizedActiveSourceId !== null) {
      void loadFeedbackScope({ sourceId: normalizedActiveSourceId });
    }
  }, [loadFeedbackScope, loadSourceBriefsForId, normalizedActiveSourceId]);

  const selectRadar = useCallback(
    (id: string | null): void => {
      if (!mountedRef.current) {
        return;
      }
      const nextId = normalizeOptionalId(id);
      if (nextId === selectedRadarIdRef.current) {
        return;
      }
      selectedRadarIdRef.current = nextId;
      setSelectedRadarId(nextId);
      setRadarActionError(null);
      setRadarActionNotice(null);
      if (nextId === null) {
        void loadRadarDetailForId(null);
        return;
      }
      setRadarDetail(null);
      setRadarDetailError(null);
      void loadRadarDetailForId(nextId);
      void loadFeedbackScope({ radarId: nextId });
    },
    [loadFeedbackScope, loadRadarDetailForId],
  );

  const loadMoreAlerts = useCallback(async (): Promise<void> => {
    const cursor = alertsNextCursorRef.current;
    if (
      !mountedRef.current ||
      cursor === null ||
      isLoadingMoreAlertsRef.current
    ) {
      return;
    }

    alertsMoreControllerRef.current?.abort();
    const controller = new AbortController();
    alertsMoreControllerRef.current = controller;
    const seq = ++alertsMoreSeqRef.current;
    const baseAlertsSeq = alertsSeqRef.current;

    isLoadingMoreAlertsRef.current = true;
    setAlertsLoadingMore(true);

    const isStale = (): boolean =>
      !mountedRef.current ||
      controller.signal.aborted ||
      seq !== alertsMoreSeqRef.current ||
      baseAlertsSeq !== alertsSeqRef.current;

    try {
      const response = await clientRef.current.fetchAlerts(
        {
          radarId: alertsRadarFilterRef.current,
          unreadOnly: alertsUnreadOnlyRef.current,
          limit: alertsPageLimitRef.current,
          cursor,
        },
        controller.signal,
      );
      if (isStale()) {
        return;
      }
      const merged = appendUniqueAlerts(alertsRef.current, response.items);
      alertsRef.current = merged;
      alertsNextCursorRef.current = response.next_cursor ?? null;
      setAlerts(merged);
      setAlertsNextCursor(response.next_cursor ?? null);
      setUnreadAlertCount(response.unread_count);
      setAlertsError(null);
    } catch (err: unknown) {
      if (isStale() || isAbortError(err, controller.signal)) {
        return;
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        alertsNextCursorRef.current = null;
        setAlertsNextCursor(null);
        await refreshAlertsInternal({ preserveWindow: false });
        return;
      }
      setAlertsError(formatErrorMessage(err, FALLBACK_ALERTS_LOAD_ERROR_TR));
    } finally {
      if (alertsMoreControllerRef.current === controller) {
        alertsMoreControllerRef.current = null;
      }
      if (mountedRef.current && seq === alertsMoreSeqRef.current) {
        isLoadingMoreAlertsRef.current = false;
        setAlertsLoadingMore(false);
      }
    }
  }, [refreshAlertsInternal]);

  const setAlertsFilter = useCallback(
    (filter: AlertsFilterUpdate): void => {
      if (!mountedRef.current) {
        return;
      }
      if (filter.unreadOnly !== undefined) {
        alertsUnreadOnlyRef.current = filter.unreadOnly;
        setAlertsUnreadOnly(filter.unreadOnly);
      }
      if (filter.radarId !== undefined) {
        const normalized = normalizeOptionalId(filter.radarId);
        alertsRadarFilterRef.current = normalized;
        setAlertsRadarFilter(normalized);
      }
      void refreshAlertsInternal({ preserveWindow: false });
    },
    [refreshAlertsInternal],
  );

  const createRadarAction = useCallback(
    async (body: RadarCreateInput): Promise<RadarDetailDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        const created = await clientRef.current.createRadar(
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        selectedRadarIdRef.current = created.radar_id;
        setSelectedRadarId(created.radar_id);
        setRadarDetail(created);
        setRadarDetailError(null);
        setRadarDetailLoading(false);
        await refreshRadars();
        if (body.source_ids && body.source_ids.length > 0) {
          onRadarMembershipChangedRef.current?.();
        }
        return created;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(RADAR_EDIT_CONFLICT_TR);
        } else {
          setRadarActionError(
            formatErrorMessage(err, FALLBACK_RADAR_CREATE_ERROR_TR),
          );
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [refreshRadars, releaseMutationController, trackMutationController],
  );

  const updateRadarAction = useCallback(
    async (
      radarId: string,
      body: RadarUpdateRequest,
    ): Promise<RadarDetailDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        const updated = await clientRef.current.updateRadar(
          radarId,
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (selectedRadarIdRef.current === radarId) {
          setRadarDetail(updated);
          setRadarDetailError(null);
        }
        await refreshRadars();
        if (body.source_ids !== undefined) {
          onRadarMembershipChangedRef.current?.();
        }
        return updated;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(RADAR_EDIT_CONFLICT_TR);
          await refreshRadars();
        } else {
          setRadarActionError(
            formatErrorMessage(err, FALLBACK_RADAR_UPDATE_ERROR_TR),
          );
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [refreshRadars, releaseMutationController, trackMutationController],
  );

  const deleteRadarAction = useCallback(
    async (radarId: string): Promise<boolean> => {
      if (!mountedRef.current) {
        return false;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        await clientRef.current.deleteRadar(radarId, controller.signal);
        if (!mountedRef.current || controller.signal.aborted) {
          return false;
        }
        setRadars((prev) => prev.filter((item) => item.radar_id !== radarId));
        if (selectedRadarIdRef.current === radarId) {
          radarDetailControllerRef.current?.abort();
          radarDetailSeqRef.current += 1;
          selectedRadarIdRef.current = null;
          setSelectedRadarId(null);
          setRadarDetail(null);
          setRadarDetailError(null);
          setRadarDetailLoading(false);
        }
        if (alertsRadarFilterRef.current === radarId) {
          alertsRadarFilterRef.current = null;
          setAlertsRadarFilter(null);
        }
        await Promise.all([
          refreshRadars(),
          refreshAlertsInternal({ preserveWindow: false }),
          activeSourceIdRef.current !== null
            ? loadSourceBriefsForId(activeSourceIdRef.current)
            : Promise.resolve(),
        ]);
        onRadarMembershipChangedRef.current?.();
        return true;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return false;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(RADAR_DELETE_CONFLICT_TR);
        } else {
          setRadarActionError(
            formatErrorMessage(err, FALLBACK_RADAR_DELETE_ERROR_TR),
          );
        }
        return false;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [
      loadSourceBriefsForId,
      refreshAlertsInternal,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const triggerRadarRunAction = useCallback(
    async (radarId: string): Promise<RadarBatchStartResponse | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        const result = await clientRef.current.triggerRadarRun(
          radarId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (result.accepted_source_ids.length > 0) {
          setRunningRadarIds((prev) => {
            if (prev.has(radarId)) {
              return prev;
            }
            const next = new Set(prev);
            next.add(radarId);
            return next;
          });
          setRadars((prev) =>
            prev.map((item) =>
              item.radar_id === radarId
                ? { ...item, batch_running: true }
                : item,
            ),
          );
          if (selectedRadarIdRef.current === radarId) {
            setRadarDetail((prev) =>
              prev !== null && prev.radar_id === radarId
                ? { ...prev, batch_running: true }
                : prev,
            );
          }
        } else if (result.skipped_source_ids.length > 0) {
          setRadarActionNotice("Kontrol edilebilecek uygun kaynak bulunamadı");
        }
        await refreshRadars();
        if (selectedRadarIdRef.current === radarId) {
          await loadRadarDetailForId(radarId);
        }
        return result;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(RADAR_BATCH_CONFLICT_TR);
          await refreshRadars();
          if (selectedRadarIdRef.current === radarId) {
            await loadRadarDetailForId(radarId);
          }
        } else {
          setRadarActionError(
            formatErrorMessage(err, FALLBACK_RADAR_RUN_ERROR_TR),
          );
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [
      loadRadarDetailForId,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const updateSourceScheduleAction = useCallback(
    async (
      sourceId: string,
      body: SourceScheduleUpdateRequest,
    ): Promise<SourceDetailDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeScheduleMutationsRef.current += 1;
      setIsUpdatingSchedule(true);
      setScheduleError(null);

      try {
        const updated = await clientRef.current.updateSourceSchedule(
          sourceId,
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        onSourceScheduleUpdatedRef.current?.(updated);
        if ("radar_id" in body) {
          await refreshRadars();
          if (selectedRadarIdRef.current !== null) {
            await loadRadarDetailForId(selectedRadarIdRef.current);
          }
        }
        return updated;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setScheduleError(SCHEDULE_CONFLICT_TR);
        } else {
          setScheduleError(formatErrorMessage(err, FALLBACK_SCHEDULE_ERROR_TR));
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeScheduleMutationsRef.current = Math.max(
          0,
          activeScheduleMutationsRef.current - 1,
        );
        if (mountedRef.current && activeScheduleMutationsRef.current === 0) {
          setIsUpdatingSchedule(false);
        }
      }
    },
    [
      loadRadarDetailForId,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const markAlertReadAction = useCallback(
    async (alertId: string): Promise<AlertDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeAlertMutationsRef.current += 1;
      setIsMutatingAlert(true);
      setAlertsError(null);

      try {
        const previousAlert = alertsRef.current.find(
          (item) => item.alert_id === alertId,
        );
        const wasUnread =
          previousAlert === undefined || previousAlert.read_at === null;

        const updated = await clientRef.current.markAlertRead(
          alertId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }

        const nextAlerts = alertsUnreadOnlyRef.current
          ? alertsRef.current.filter((item) => item.alert_id !== alertId)
          : alertsRef.current.map((item) =>
              item.alert_id === alertId ? updated : item,
            );
        alertsRef.current = nextAlerts;
        setAlerts(nextAlerts);

        if (wasUnread && updated.read_at !== null) {
          setUnreadAlertCount((prev) => Math.max(0, prev - 1));
        }
        if (updated.radar_id !== null) {
          void refreshRadars();
        }
        return updated;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        setAlertsError(formatErrorMessage(err, FALLBACK_ALERT_READ_ERROR_TR));
        return null;
      } finally {
        releaseMutationController(controller);
        activeAlertMutationsRef.current = Math.max(
          0,
          activeAlertMutationsRef.current - 1,
        );
        if (mountedRef.current && activeAlertMutationsRef.current === 0) {
          setIsMutatingAlert(false);
        }
      }
    },
    [refreshRadars, releaseMutationController, trackMutationController],
  );

  const markAllAlertsReadAction = useCallback(
    async (radarId?: string | null): Promise<AlertsReadAllResponse | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeAlertMutationsRef.current += 1;
      setIsMutatingAlert(true);
      setAlertsError(null);

      const normalizedRadarId = normalizeOptionalId(radarId);

      try {
        const result = await clientRef.current.markAllAlertsRead(
          normalizedRadarId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }

        const readTimestamp = new Date().toISOString();
        const matchesScope = (alert: AlertDTO): boolean =>
          normalizedRadarId === null || alert.radar_id === normalizedRadarId;

        const nextAlerts = alertsUnreadOnlyRef.current
          ? alertsRef.current.filter((item) => !matchesScope(item))
          : alertsRef.current.map((item) =>
              matchesScope(item) && item.read_at === null
                ? { ...item, read_at: readTimestamp }
                : item,
            );
        alertsRef.current = nextAlerts;
        setAlerts(nextAlerts);

        if (
          normalizedRadarId === null ||
          normalizedRadarId === alertsRadarFilterRef.current
        ) {
          setUnreadAlertCount(result.unread_count);
        } else {
          void refreshAlertsInternal({ preserveWindow: true });
        }
        void refreshRadars();
        return result;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        setAlertsError(
          formatErrorMessage(err, FALLBACK_ALERTS_READ_ALL_ERROR_TR),
        );
        return null;
      } finally {
        releaseMutationController(controller);
        activeAlertMutationsRef.current = Math.max(
          0,
          activeAlertMutationsRef.current - 1,
        );
        if (mountedRef.current && activeAlertMutationsRef.current === 0) {
          setIsMutatingAlert(false);
        }
      }
    },
    [
      refreshAlertsInternal,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const submitFeedbackAction = useCallback(
    async (body: FeedbackCreateRequest): Promise<FeedbackDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeFeedbackMutationsRef.current += 1;
      setIsMutatingFeedback(true);
      setFeedbackError(null);

      try {
        const saved = await clientRef.current.submitFeedback(
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        const key = makeFeedbackKey(saved.source_id, saved.record_key);
        setFeedbackByKey((prev) => ({
          ...prev,
          [key]: saved,
        }));
        return saved;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        setFeedbackError(
          formatErrorMessage(err, FALLBACK_FEEDBACK_SAVE_ERROR_TR),
        );
        return null;
      } finally {
        releaseMutationController(controller);
        activeFeedbackMutationsRef.current = Math.max(
          0,
          activeFeedbackMutationsRef.current - 1,
        );
        if (mountedRef.current && activeFeedbackMutationsRef.current === 0) {
          setIsMutatingFeedback(false);
        }
      }
    },
    [releaseMutationController, trackMutationController],
  );

  const deleteFeedbackAction = useCallback(
    async (
      feedbackId: string,
      sourceId: string,
      recordKey: string,
    ): Promise<boolean> => {
      if (!mountedRef.current) {
        return false;
      }
      const controller = trackMutationController();
      activeFeedbackMutationsRef.current += 1;
      setIsMutatingFeedback(true);
      setFeedbackError(null);

      try {
        await clientRef.current.deleteFeedback(feedbackId, controller.signal);
        if (!mountedRef.current || controller.signal.aborted) {
          return false;
        }
        const key = makeFeedbackKey(sourceId, recordKey);
        setFeedbackByKey((prev) => {
          const existing = prev[key];
          if (existing === undefined || existing.feedback_id !== feedbackId) {
            return prev;
          }
          const next = { ...prev };
          delete next[key];
          return next;
        });
        return true;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return false;
        }
        setFeedbackError(
          formatErrorMessage(err, FALLBACK_FEEDBACK_DELETE_ERROR_TR),
        );
        return false;
      } finally {
        releaseMutationController(controller);
        activeFeedbackMutationsRef.current = Math.max(
          0,
          activeFeedbackMutationsRef.current - 1,
        );
        if (mountedRef.current && activeFeedbackMutationsRef.current === 0) {
          setIsMutatingFeedback(false);
        }
      }
    },
    [releaseMutationController, trackMutationController],
  );

  const handleSseEvent = useCallback(
    (event: FarenSSEEvent): void => {
      if (!mountedRef.current) {
        return;
      }

      if (event.type === "analyst.completed") {
        void refreshAlertsInternal({ preserveWindow: true });
        void refreshRadars();

        const currentSourceId = activeSourceIdRef.current;
        if (
          currentSourceId !== null &&
          (event.source_id === currentSourceId ||
            (event.source_id === null && event.radar_id !== null))
        ) {
          void loadSourceBriefsForId(currentSourceId);
        }

        const currentRadarId = selectedRadarIdRef.current;
        if (currentRadarId !== null && event.radar_id === currentRadarId) {
          void loadRadarDetailForId(currentRadarId);
        }
        return;
      }

      if (event.type === "run.finished") {
        if (event.radar_id !== null) {
          void refreshRadars();
          if (selectedRadarIdRef.current === event.radar_id) {
            void loadRadarDetailForId(event.radar_id);
          }
        }
        if (
          activeSourceIdRef.current !== null &&
          event.source_id === activeSourceIdRef.current &&
          event.payload.changes_detected > 0
        ) {
          void loadSourceBriefsForId(activeSourceIdRef.current);
        }
      }
    },
    [
      loadRadarDetailForId,
      loadSourceBriefsForId,
      refreshAlertsInternal,
      refreshRadars,
    ],
  );

  const clearRadarActionError = useCallback((): void => {
    setRadarActionError(null);
  }, []);

  const clearRadarActionNotice = useCallback((): void => {
    setRadarActionNotice(null);
  }, []);

  const clearScheduleError = useCallback((): void => {
    setScheduleError(null);
  }, []);

  const clearFeedbackError = useCallback((): void => {
    setFeedbackError(null);
  }, []);

  return {
    radars,
    radarsLoading,
    radarsError,
    selectedRadarId,
    selectRadar,
    radarDetail,
    radarDetailLoading,
    radarDetailError,
    sourceBriefs,
    sourceBriefsLoading,
    sourceBriefsError,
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
    handleSseEvent,
    refreshRadars,
    refreshRadarDetail,
    refreshSourceBriefs,
    refreshAlerts,
    refreshAll,
    clearRadarActionError,
    clearRadarActionNotice,
    clearScheduleError,
    clearFeedbackError,
  };
}
