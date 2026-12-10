import "@testing-library/jest-dom/vitest";

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "./api/generated";
import {
  EVENT_SOURCE_CONNECTING,
  EVENT_SOURCE_OPEN,
  type EventSourceLike,
  type SSEEvent,
} from "./api/sseClient";
import { App } from "./App";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
type RecordDTO = components["schemas"]["RecordDTO"];
type RecordsListResponse = components["schemas"]["RecordsListResponse"];
type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];
type RecordSchema = components["schemas"]["RecordSchema"];

interface NodeFsModule {
  existsSync(path: string): boolean;
  readFileSync(path: string, encoding: "utf8"): string;
  readdirSync(path: string, options: { withFileTypes: true }): Array<{
    name: string;
    isDirectory(): boolean;
    isFile(): boolean;
  }>;
}

interface NodePathModule {
  dirname(path: string): string;
  join(...segments: string[]): string;
  relative(from: string, to: string): string;
  resolve(...segments: string[]): string;
}

interface NodeUrlModule {
  fileURLToPath(url: string): string;
}

async function loadNodeModules(): Promise<{
  fs: NodeFsModule;
  path: NodePathModule;
  srcDir: string;
}> {
  const fsSpec = ["node", "fs"].join(":");
  const pathSpec = ["node", "path"].join(":");
  const urlSpec = ["node", "url"].join(":");
  const [fs, path, url] = (await Promise.all([
    import(/* @vite-ignore */ fsSpec),
    import(/* @vite-ignore */ pathSpec),
    import(/* @vite-ignore */ urlSpec),
  ])) as [NodeFsModule, NodePathModule, NodeUrlModule];

  const srcDir = path.dirname(url.fileURLToPath(import.meta.url));
  return { fs, path, srcDir };
}

class MockEventSource implements EventSourceLike {
  readonly url: string;
  readyState: number = EVENT_SOURCE_CONNECTING;
  closed = false;

  private readonly listeners = new Map<string, Set<EventListener>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: EventListener): void {
    let bucket = this.listeners.get(type);
    if (bucket === undefined) {
      bucket = new Set<EventListener>();
      this.listeners.set(type, bucket);
    }
    bucket.add(listener);
  }

  removeEventListener(type: string, listener: EventListener): void {
    const bucket = this.listeners.get(type);
    if (bucket !== undefined) {
      bucket.delete(listener);
      if (bucket.size === 0) {
        this.listeners.delete(type);
      }
    }
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  emitOpen(): void {
    this.readyState = EVENT_SOURCE_OPEN;
    this.dispatch("open", new Event("open"));
  }

  emitError(nextReadyState: number = EVENT_SOURCE_CONNECTING): void {
    this.readyState = nextReadyState;
    this.dispatch("error", new Event("error"));
  }

  emitEvent(event: SSEEvent): void {
    this.dispatch(
      event.type,
      new MessageEvent(event.type, { data: JSON.stringify(event) }),
    );
  }

  private dispatch(type: string, event: Event): void {
    const bucket = this.listeners.get(type);
    if (bucket === undefined) {
      return;
    }
    for (const listener of [...bucket]) {
      listener(event);
    }
  }
}

const FIXED_NOW = new Date("2026-12-10T11:00:00Z");
const T_BASELINE = "2026-12-09T08:15:00.000000Z";
const T_V2 = "2026-12-10T09:42:00.000000Z";
const T_V3 = "2026-12-10T10:15:00.000000Z";

const SCHOLARSHIP_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: true },
    { name: "title", type: "str", required: true, track_changes: true },
    { name: "deadline", type: "date", required: true, track_changes: true },
    { name: "stipend", type: "int", required: true, track_changes: true },
    { name: "url", type: "url", required: true, track_changes: true },
    { name: "views_text", type: "str", required: false, track_changes: false },
  ],
};

function makeSummary(overrides: Partial<SourceSummaryDTO> = {}): SourceSummaryDTO {
  return {
    source_id: "src_burs",
    name: "Burs duyuruları",
    seed_url: "http://127.0.0.1:8765/announcements",
    active_spec_version: 1,
    extractor_kind: "builtin",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 3,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: T_V2,
    last_healthy_at: T_V2,
    last_run_status: "ok",
    ...overrides,
  };
}

function makeDetail(overrides: Partial<SourceDetailDTO> = {}): SourceDetailDTO {
  const {
    record_key = ["id"],
    record_schema = SCHOLARSHIP_SCHEMA,
    schema_locked = true,
    last_error_message = null,
    latest_run_summary = null,
    latest_probation_failure = null,
    ...summaryOverrides
  } = overrides;
  return {
    ...makeSummary(summaryOverrides),
    record_key,
    record_schema,
    schema_locked,
    last_error_message,
    latest_run_summary,
    latest_probation_failure,
  };
}

function makeRecord(overrides: Partial<RecordDTO> = {}): RecordDTO {
  const key = overrides.record_key ?? "SCH-2026-01";
  return {
    record_key: key,
    data: {
      id: key,
      title: "Lisansüstü Robotik Bursu",
      deadline: "2026-10-15",
      stipend: 2200,
      url: `http://127.0.0.1:8765/announcements/${key}`,
      views_text: "142 görüntülenme",
    },
    status: "active",
    first_seen: T_BASELINE,
    last_seen: T_V2,
    ...overrides,
  };
}

function makeEvent(overrides: Partial<ChangeEventDTO> = {}): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_burs",
    run_id: "run_v2",
    record_key: "SCH-2026-02",
    kind: "changed",
    changed_fields: ["stipend"],
    before: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1500,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
    },
    after: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1850,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
    },
    quarantined: false,
    created_at: T_V2,
    ...overrides,
  };
}

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface SourceFixtureState {
  detail: SourceDetailDTO;
  records: RecordsListResponse;
  events: ChangeEventsListResponse;
  recordsByCursor?: Record<string, RecordsListResponse>;
  eventsByCursor?: Record<string, ChangeEventsListResponse>;
  onTriggerRun?: (
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
}

interface MockBackendHarness {
  readonly eventSources: MockEventSource[];
  readonly fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;
  readonly runRequests: Array<{ url: string; init: RequestInit | undefined }>;
  setSources(next: SourceSummaryDTO[]): void;
  setSourceState(sourceId: string, state: SourceFixtureState): void;
}

function createMockBackend(initial: {
  sources: SourceSummaryDTO[];
  bySource: Record<string, SourceFixtureState>;
}): MockBackendHarness {
  let sources = [...initial.sources];
  const bySource = new Map<string, SourceFixtureState>(
    Object.entries(initial.bySource),
  );
  const eventSources: MockEventSource[] = [];
  const runRequests: Array<{ url: string; init: RequestInit | undefined }> = [];

  class HarnessEventSource extends MockEventSource {
    constructor(url: string) {
      super(url);
      eventSources.push(this);
    }
  }
  vi.stubGlobal("EventSource", HarnessEventSource);

  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const rawUrl =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    const parsed = new URL(rawUrl, "http://127.0.0.1:5173");
    const method = (init?.method ?? "GET").toUpperCase();

    if (method === "GET" && parsed.pathname === "/api/sources") {
      return makeJsonResponse(sources);
    }

    const runMatch = /^\/api\/sources\/([^/]+)\/run$/.exec(parsed.pathname);
    if (method === "POST" && runMatch !== null) {
      const sourceId = decodeURIComponent(runMatch[1] ?? "");
      runRequests.push({ url: rawUrl, init });
      const state = bySource.get(sourceId);
      if (state?.onTriggerRun !== undefined) {
        return state.onTriggerRun(init);
      }
      const triggerResponse: RunTriggerResponse = {
        run_id: "run_manual_1",
        source_id: sourceId,
        status: "ok",
        records_extracted: state?.records.records.length ?? 0,
        changes_detected: 0,
        health_state: state?.detail.health_state ?? "healthy",
        is_stale: state?.detail.is_stale ?? false,
        duration_ms: 42.5,
      };
      return makeJsonResponse(triggerResponse);
    }

    const recordsMatch = /^\/api\/sources\/([^/]+)\/records$/.exec(
      parsed.pathname,
    );
    if (method === "GET" && recordsMatch !== null) {
      const sourceId = decodeURIComponent(recordsMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      const cursor = parsed.searchParams.get("cursor");
      if (cursor !== null && state.recordsByCursor?.[cursor] !== undefined) {
        return makeJsonResponse(state.recordsByCursor[cursor]);
      }
      return makeJsonResponse(state.records);
    }

    const eventsMatch = /^\/api\/sources\/([^/]+)\/change-events$/.exec(
      parsed.pathname,
    );
    if (method === "GET" && eventsMatch !== null) {
      const sourceId = decodeURIComponent(eventsMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      const cursor = parsed.searchParams.get("cursor");
      if (cursor !== null && state.eventsByCursor?.[cursor] !== undefined) {
        return makeJsonResponse(state.eventsByCursor[cursor]);
      }
      return makeJsonResponse(state.events);
    }

    const detailMatch = /^\/api\/sources\/([^/]+)$/.exec(parsed.pathname);
    if (method === "GET" && detailMatch !== null) {
      const sourceId = decodeURIComponent(detailMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      return makeJsonResponse(state.detail);
    }

    return makeJsonResponse({ detail: `Unhandled route: ${method} ${rawUrl}` }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);

  return {
    eventSources,
    fetchMock,
    runRequests,
    setSources(next) {
      sources = [...next];
    },
    setSourceState(sourceId, state) {
      bySource.set(sourceId, state);
    },
  };
}

function buildStandardV2Fixture(): {
  sources: SourceSummaryDTO[];
  bySource: Record<string, SourceFixtureState>;
} {
  const source1Summary = makeSummary({
    source_id: "src_burs",
    name: "Burs duyuruları",
    active_record_count: 3,
    last_run_at: T_V2,
    last_healthy_at: T_V2,
  });
  const source2Summary = makeSummary({
    source_id: "src_proje",
    name: "Proje çağrıları",
    seed_url: "http://127.0.0.1:8765/projects",
    health_state: "suspect",
    is_stale: true,
    consecutive_suspect_runs: 1,
    active_record_count: 1,
    last_run_at: T_V2,
    last_healthy_at: T_BASELINE,
    last_run_status: "quarantined",
  });

  const v2Records: RecordDTO[] = [
    makeRecord({
      record_key: "SCH-2026-07",
      data: {
        id: "SCH-2026-07",
        title: "Kuantum Ağları Bursu",
        deadline: "2026-12-15",
        stipend: 2600,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
        views_text: "88 görüntülenme",
      },
      status: "active",
      first_seen: T_V2,
      last_seen: T_V2,
    }),
    makeRecord({
      record_key: "SCH-2026-02",
      data: {
        id: "SCH-2026-02",
        title: "Temiz Enerji Araştırma Desteği",
        deadline: "2026-10-30",
        stipend: 1850,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
        views_text: "210 görüntülenme",
      },
      status: "active",
      first_seen: T_BASELINE,
      last_seen: T_V2,
    }),
    makeRecord({
      record_key: "SCH-2026-01",
      data: {
        id: "SCH-2026-01",
        title: "Lisansüstü Robotik Bursu",
        deadline: "2026-10-15",
        stipend: 2200,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-01",
        views_text: "142 görüntülenme",
      },
      status: "active",
      first_seen: T_BASELINE,
      last_seen: T_V2,
    }),
    makeRecord({
      record_key: "SCH-2026-06",
      data: {
        id: "SCH-2026-06",
        title: "Kentsel Sürdürülebilirlik Bursu",
        deadline: "2026-11-25",
        stipend: 1400,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-06",
        views_text: "95 görüntülenme",
      },
      status: "gone",
      first_seen: T_BASELINE,
      last_seen: T_BASELINE,
    }),
  ];

  const v2Events: ChangeEventDTO[] = [
    makeEvent({
      event_id: "evt_new_07",
      run_id: "run_v2",
      record_key: "SCH-2026-07",
      kind: "new",
      changed_fields: [],
      before: null,
      after: {
        id: "SCH-2026-07",
        title: "Kuantum Ağları Bursu",
        deadline: "2026-12-15",
        stipend: 2600,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
      },
      created_at: T_V2,
    }),
    makeEvent({
      event_id: "evt_chg_02",
      run_id: "run_v2",
      record_key: "SCH-2026-02",
      kind: "changed",
      changed_fields: ["stipend"],
      before: {
        id: "SCH-2026-02",
        title: "Temiz Enerji Araştırma Desteği",
        deadline: "2026-10-30",
        stipend: 1500,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
      },
      after: {
        id: "SCH-2026-02",
        title: "Temiz Enerji Araştırma Desteği",
        deadline: "2026-10-30",
        stipend: 1850,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
      },
      created_at: T_V2,
    }),
    makeEvent({
      event_id: "evt_gone_06",
      run_id: "run_v2",
      record_key: "SCH-2026-06",
      kind: "gone",
      changed_fields: [],
      before: {
        id: "SCH-2026-06",
        title: "Kentsel Sürdürülebilirlik Bursu",
        deadline: "2026-11-25",
        stipend: 1400,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-06",
      },
      after: null,
      created_at: T_V2,
    }),
  ];

  return {
    sources: [source1Summary, source2Summary],
    bySource: {
      src_burs: {
        detail: makeDetail(source1Summary),
        records: {
          source_id: "src_burs",
          is_stale: false,
          records: v2Records,
          total_count: v2Records.length,
          next_cursor: null,
        },
        events: {
          source_id: "src_burs",
          events: v2Events,
          total_count: v2Events.length,
          next_cursor: null,
        },
      },
      src_proje: {
        detail: makeDetail(source2Summary),
        records: {
          source_id: "src_proje",
          is_stale: true,
          records: [
            makeRecord({
              record_key: "PRJ-2026-01",
              data: {
                id: "PRJ-2026-01",
                title: "Ufuk Avrupa Ortaklık Çağrısı",
                deadline: "2026-11-10",
                stipend: 5000,
                url: "http://127.0.0.1:8765/projects/PRJ-2026-01",
                views_text: "12 görüntülenme",
              },
              status: "active",
              first_seen: T_BASELINE,
              last_seen: T_BASELINE,
            }),
          ],
          total_count: 1,
          next_cursor: null,
        },
        events: {
          source_id: "src_proje",
          events: [],
          total_count: 0,
          next_cursor: null,
        },
      },
    },
  };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("App M1b integration", () => {
  it("hydrates from REST, renders Set A live table, inline diffs, clickable summary, and zero theme toggle", async () => {
    const harness = createMockBackend(buildStandardV2Fixture());

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Connect SSE and check topbar live status
    act(() => {
      harness.eventSources[0]?.emitOpen();
    });
    const topbar = screen.getByRole("banner");
    expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");

    // Sidebar lists both sources with active aria-current
    const sidebar = screen.getByRole("complementary", { name: "Kaynaklar" });
    const bursNav = within(sidebar).getByRole("button", {
      name: /Burs duyuruları/,
    });
    expect(bursNav).toHaveAttribute("aria-current", "page");
    expect(
      within(sidebar).getByRole("button", { name: /Proje çağrıları/ }),
    ).toBeInTheDocument();

    // Accessible tabs with live counts
    const tablist = screen.getByRole("tablist");
    const recordsTab = within(tablist).getByRole("tab", { name: /Kayıtlar/ });
    const changesTab = within(tablist).getByRole("tab", {
      name: /Değişiklikler/,
    });
    expect(recordsTab).toHaveAttribute("aria-selected", "true");
    expect(recordsTab).toHaveTextContent("4");
    expect(changesTab).toHaveAttribute("aria-selected", "false");
    expect(changesTab).toHaveTextContent("3");

    // Schema-driven table renders tracked fields and excludes views_text
    const table = screen.getByRole("table");
    expect(
      within(table).queryByText(/görüntülenme/i),
    ).not.toBeInTheDocument();
    expect(
      within(table).getByText("Kuantum Ağları Bursu"),
    ).toBeInTheDocument();
    expect(
      within(table).getByText("Temiz Enerji Araştırma Desteği"),
    ).toBeInTheDocument();

    // Inline diff rendered on changed stipend cell (1.500 -> 1.850)
    const changedRow = table.querySelector('tr[data-record-key="SCH-2026-02"]');
    expect(changedRow).not.toBeNull();
    expect(changedRow).toHaveAttribute("data-accent", "mark");
    expect(changedRow?.textContent).toContain("1.500");
    expect(changedRow?.textContent).toContain("1.850");

    // Toolbar summary shows latest-run counts
    const summaryButton = screen.getByRole("button", {
      name: /Son kontrolde: 1 yeni · 1 değişti · 1 kalktı/,
    });
    expect(summaryButton).toBeInTheDocument();

    // Zero manual theme toggle anywhere
    for (const button of screen.getAllByRole("button")) {
      const text = `${button.textContent ?? ""} ${button.getAttribute("aria-label") ?? ""}`;
      expect(text).not.toMatch(/tema|theme|karanlık|aydınlık|dark|light/i);
    }
    expect(container.querySelector("[data-theme-toggle]")).toBeNull();
  });

  it("supports accessible tab switching, keyboard arrows (ArrowRight/ArrowLeft/Home/End), and clickable summary jump", async () => {
    createMockBackend(buildStandardV2Fixture());

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    const recordsTab = screen.getByRole("tab", { name: /Kayıtlar/ });
    const changesTab = screen.getByRole("tab", { name: /Değişiklikler/ });

    // Both tabs declare valid aria-controls pointing to mounted role="tabpanel" elements
    // with matching aria-labelledby; only the active panel is unhidden.
    const recordsPanelId = recordsTab.getAttribute("aria-controls");
    const changesPanelId = changesTab.getAttribute("aria-controls");
    expect(recordsPanelId).toBe("panel-records");
    expect(changesPanelId).toBe("panel-changes");

    const recordsPanel = document.getElementById(recordsPanelId!);
    const changesPanel = document.getElementById(changesPanelId!);
    expect(recordsPanel).not.toBeNull();
    expect(changesPanel).not.toBeNull();
    expect(recordsPanel).toHaveAttribute("role", "tabpanel");
    expect(changesPanel).toHaveAttribute("role", "tabpanel");
    expect(recordsPanel).toHaveAttribute("aria-labelledby", recordsTab.id);
    expect(changesPanel).toHaveAttribute("aria-labelledby", changesTab.id);
    expect(recordsPanel).not.toHaveAttribute("hidden");
    expect(changesPanel).toHaveAttribute("hidden");
    expect(changesPanel?.textContent).toBe("");

    // Roving tabindex on initial state
    expect(recordsTab).toHaveAttribute("tabindex", "0");
    expect(changesTab).toHaveAttribute("tabindex", "-1");

    // Clicking toolbar summary jumps straight to Değişiklikler tab and transfers focus cleanly
    fireEvent.click(
      screen.getByRole("button", {
        name: /Son kontrolde: 1 yeni · 1 değişti · 1 kalktı/,
      }),
    );

    expect(changesTab).toHaveAttribute("aria-selected", "true");
    expect(recordsTab).toHaveAttribute("aria-selected", "false");
    expect(changesTab).toHaveAttribute("tabindex", "0");
    expect(recordsTab).toHaveAttribute("tabindex", "-1");
    expect(document.activeElement).toBe(changesTab);
    expect(changesPanel).not.toHaveAttribute("hidden");
    expect(recordsPanel).toHaveAttribute("hidden");
    expect(recordsPanel?.textContent).toBe("");
    expect(screen.getByRole("tabpanel")).toHaveTextContent(
      "Kuantum Ağları Bursu",
    );
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Sayfada artık yok");

    // ArrowLeft moves back to Kayıtlar and focuses it
    changesTab.focus();
    fireEvent.keyDown(changesTab, { key: "ArrowLeft" });
    expect(recordsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(recordsTab);

    // End jumps to Değişiklikler and focuses it
    fireEvent.keyDown(recordsTab, { key: "End" });
    expect(changesTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(changesTab);

    // Home jumps back to Kayıtlar and focuses it
    fireEvent.keyDown(changesTab, { key: "Home" });
    expect(recordsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(recordsTab);

    // ArrowRight moves forward to Değişiklikler
    fireEvent.keyDown(recordsTab, { key: "ArrowRight" });
    expect(changesTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(changesTab);
  });

  it("filters records via search and segmented controls, resets filters on source switch, and paginates with Daha fazla yükle", async () => {
    const fixture = buildStandardV2Fixture();
    const bursState = fixture.bySource["src_burs"]!;
    bursState.records = {
      ...bursState.records,
      total_count: 5,
      next_cursor: "rec_page_2",
    };
    bursState.recordsByCursor = {
      rec_page_2: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-08",
            data: {
              id: "SCH-2026-08",
              title: "Yapay Zeka Doktora Bursu",
              deadline: "2026-12-20",
              stipend: 3100,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-08",
            },
            status: "active",
            first_seen: T_BASELINE,
            last_seen: T_V2,
          }),
        ],
        total_count: 5,
        next_cursor: null,
      },
    };
    bursState.events = {
      ...bursState.events,
      total_count: 4,
      next_cursor: "evt_page_2",
    };
    bursState.eventsByCursor = {
      evt_page_2: {
        source_id: "src_burs",
        events: [
          makeEvent({
            event_id: "evt_older_01",
            run_id: "run_v1",
            record_key: "SCH-2026-01",
            kind: "new",
            changed_fields: [],
            before: null,
            after: {
              id: "SCH-2026-01",
              title: "Lisansüstü Robotik Bursu",
              deadline: "2026-10-15",
              stipend: 2200,
            },
            created_at: T_BASELINE,
          }),
        ],
        total_count: 4,
        next_cursor: null,
      },
    };

    createMockBackend(fixture);

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Loaded-only scope badge visible while next_cursor !== null
    expect(screen.getByText(/Yüklenenler içinde/)).toBeInTheDocument();

    // Load second page of records
    fireEvent.click(screen.getByRole("button", { name: "Daha fazla yükle" }));
    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Yapay Zeka Doktora Bursu"),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText(/Yüklenenler içinde/)).not.toBeInTheDocument();

    // Search filter narrows loaded records
    const searchInput = screen.getByRole("searchbox");
    fireEvent.change(searchInput, { target: { value: "Kuantum" } });
    expect(
      within(screen.getByRole("table")).getByText("Kuantum Ağları Bursu"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("table")).queryByText("Lisansüstü Robotik Bursu"),
    ).not.toBeInTheDocument();

    // Segmented filter to Kalkanlar + search produces filtered empty state with clear button
    fireEvent.click(screen.getByRole("button", { name: /Kalkanlar/ }));
    expect(
      screen.getByText("Aramanızla eşleşen kayıt yok."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Filtreyi temizle" }));
    expect(
      within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
    ).toBeInTheDocument();

    // Paginate change events in Değişiklikler tab
    fireEvent.click(screen.getByRole("tab", { name: /Değişiklikler/ }));
    fireEvent.click(screen.getByRole("button", { name: "Daha fazla yükle" }));
    await waitFor(() => {
      expect(
        screen.getByRole("tabpanel").querySelector('[data-event-id="evt_older_01"]'),
      ).not.toBeNull();
    });

    // Set a filter again, then switch source in sidebar -> filters & tab reset cleanly
    fireEvent.click(screen.getByRole("tab", { name: /Kayıtlar/ }));
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: "Robotik" },
    });
    const sidebar = screen.getByRole("complementary", { name: "Kaynaklar" });
    fireEvent.click(
      within(sidebar).getByRole("button", { name: /Proje çağrıları/ }),
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Proje çağrıları" }),
      ).toBeInTheDocument();
    });
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(
      within(screen.getByRole("table")).getByText(
        "Ufuk Avrupa Ortaklık Çağrısı",
      ),
    ).toBeInTheDocument();
  });

  it("triggers manual POST /api/sources/{id}/run with JSON body, handles 409 conflict calmly, and lets user dismiss notice", async () => {
    const fixture = buildStandardV2Fixture();
    let triggerCount = 0;

    let resolveFirstRun: ((response: Response) => void) | undefined;
    const harness = createMockBackend(fixture);

    fixture.bySource["src_burs"]!.onTriggerRun = () => {
      triggerCount += 1;
      if (triggerCount === 1) {
        return new Promise<Response>((resolve) => {
          resolveFirstRun = resolve;
        });
      }
      return makeJsonResponse({ detail: "Run already in progress" }, 409);
    };

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    const runButton = screen.getByRole("button", { name: "Şimdi kontrol et" });
    fireEvent.click(runButton);

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Kontrol ediliyor…" }),
      ).toBeDisabled();
    });

    // Verify POST /api/sources/src_burs/run headers and "{}" body
    expect(harness.runRequests).toHaveLength(1);
    const firstReq = harness.runRequests[0]!;
    expect(firstReq.url).toBe("/api/sources/src_burs/run");
    expect(firstReq.init?.method).toBe("POST");
    expect(firstReq.init?.body).toBe("{}");
    expect(firstReq.init?.headers).toEqual({
      "Content-Type": "application/json",
      Accept: "application/json",
    });

    // Backend has a new record ready when the manual run completes
    const updatedSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 4,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
    });
    harness.setSources([updatedSummary]);
    harness.setSourceState("src_burs", {
      ...fixture.bySource["src_burs"]!,
      detail: makeDetail(updatedSummary),
      records: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-09",
            data: {
              id: "SCH-2026-09",
              title: "Fotonik Araştırma Bursu",
              deadline: "2026-12-28",
              stipend: 2900,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-09",
            },
            status: "active",
            first_seen: T_V3,
            last_seen: T_V3,
          }),
          ...fixture.bySource["src_burs"]!.records.records,
        ],
        total_count: 5,
        next_cursor: null,
      },
    });

    await act(async () => {
      resolveFirstRun?.(
        makeJsonResponse({
          run_id: "run_manual_v3",
          source_id: "src_burs",
          status: "ok",
          records_extracted: 4,
          changes_detected: 1,
          health_state: "healthy",
          is_stale: false,
          duration_ms: 55,
        } satisfies RunTriggerResponse),
      );
    });

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Fotonik Araştırma Bursu"),
      ).toBeInTheDocument();
    });

    // Second click gets 409 Conflict -> calm info notice, no danger alert
    fireEvent.click(screen.getByRole("button", { name: "Şimdi kontrol et" }));
    await waitFor(() => {
      expect(screen.getByText("Kontrol zaten sürüyor")).toBeInTheDocument();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // Dismissing notice calls clearRunNotice
    fireEvent.click(screen.getByRole("button", { name: "Kapat" }));
    expect(screen.queryByText("Kontrol zaten sürüyor")).not.toBeInTheDocument();
  });

  it("auto-updates live table and tab counts on SSE run.finished without page reload", async () => {
    const baselineSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 1,
      last_run_at: T_BASELINE,
      last_healthy_at: T_BASELINE,
    });
    const baselineRecord = makeRecord({
      record_key: "SCH-2026-01",
      first_seen: T_BASELINE,
      last_seen: T_BASELINE,
    });

    const harness = createMockBackend({
      sources: [baselineSummary],
      bySource: {
        src_burs: {
          detail: makeDetail(baselineSummary),
          records: {
            source_id: "src_burs",
            is_stale: false,
            records: [baselineRecord],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_burs",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole("tab", { name: /Değişiklikler/ }),
    ).toHaveTextContent("0");

    // Backend completes a new run and SSE broadcasts run.finished
    const nextSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 2,
      last_run_at: T_V2,
      last_healthy_at: T_V2,
    });
    harness.setSources([nextSummary]);
    harness.setSourceState("src_burs", {
      detail: makeDetail(nextSummary),
      records: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-07",
            data: {
              id: "SCH-2026-07",
              title: "Kuantum Ağları Bursu",
              deadline: "2026-12-15",
              stipend: 2600,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
            },
            status: "active",
            first_seen: T_V2,
            last_seen: T_V2,
          }),
          baselineRecord,
        ],
        total_count: 2,
        next_cursor: null,
      },
      events: {
        source_id: "src_burs",
        events: [
          makeEvent({
            event_id: "evt_live_01",
            run_id: "run_live_v2",
            record_key: "SCH-2026-07",
            kind: "new",
            changed_fields: [],
            before: null,
            after: {
              id: "SCH-2026-07",
              title: "Kuantum Ağları Bursu",
              deadline: "2026-12-15",
              stipend: 2600,
            },
            created_at: T_V2,
          }),
        ],
        total_count: 1,
        next_cursor: null,
      },
    });

    act(() => {
      harness.eventSources[0]?.emitOpen();
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000000901",
        ts: T_V2,
        radar_id: null,
        source_id: "src_burs",
        run_id: "run_live_v2",
        type: "run.finished",
        payload: {
          status: "ok",
          records_extracted: 2,
          changes_detected: 1,
          health_state: "healthy",
          is_stale: false,
          duration_ms: 63,
        },
      });
    });

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Kuantum Ağları Bursu"),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("tab", { name: /Kayıtlar/ }),
      ).toHaveTextContent("2");
      expect(
        screen.getByRole("tab", { name: /Değişiklikler/ }),
      ).toHaveTextContent("1");
    });
  });

  it("shows SSE disconnect banner while keeping table readable and performs full reconnect refetch with zero lost changes", async () => {
    const fixture = buildStandardV2Fixture();
    const harness = createMockBackend(fixture);

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
      ).toBeInTheDocument();
    });

    // Connect then disconnect SSE
    act(() => {
      harness.eventSources[0]?.emitOpen();
      harness.eventSources[0]?.emitError(EVENT_SOURCE_CONNECTING);
    });

    const topbar = screen.getByRole("banner");
    expect(within(topbar).getByRole("status")).toHaveTextContent(
      "Bağlantı kesildi",
    );
    expect(screen.getByText(/Canlı güncelleme durdu\./)).toBeInTheDocument();
    // Table remains readable during outage
    expect(
      within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
    ).toBeInTheDocument();

    // Meanwhile, a change occurs on the backend while SSE is disconnected
    const postOutageSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 4,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
    });
    harness.setSources([postOutageSummary]);
    harness.setSourceState("src_burs", {
      detail: makeDetail(postOutageSummary),
      records: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-10",
            data: {
              id: "SCH-2026-10",
              title: "Kesinti Sırasında Gelen Burs",
              deadline: "2026-12-30",
              stipend: 3400,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-10",
            },
            status: "active",
            first_seen: T_V3,
            last_seen: T_V3,
          }),
          ...fixture.bySource["src_burs"]!.records.records,
        ],
        total_count: 5,
        next_cursor: null,
      },
      events: {
        source_id: "src_burs",
        events: [
          makeEvent({
            event_id: "evt_missed_10",
            run_id: "run_v3",
            record_key: "SCH-2026-10",
            kind: "new",
            changed_fields: [],
            before: null,
            after: {
              id: "SCH-2026-10",
              title: "Kesinti Sırasında Gelen Burs",
              deadline: "2026-12-30",
              stipend: 3400,
            },
            created_at: T_V3,
          }),
        ],
        total_count: 1,
        next_cursor: null,
      },
    });

    // Reconnect triggers full REST refetch -> zero lost changes
    act(() => {
      harness.eventSources[0]?.emitOpen();
    });

    await waitFor(() => {
      expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");
      expect(
        screen.queryByText(/Canlı güncelleme durdu\./),
      ).not.toBeInTheDocument();
      expect(
        within(screen.getByRole("table")).getByText(
          "Kesinti Sırasında Gelen Burs",
        ),
      ).toBeInTheDocument();
    });
  });

  it("renders key-drift, suspect, bulk-rotation (with Kayıtları gör jump), fetch-error, pre-first-run, empty-workspace, and API error retry states", async () => {
    // 1. Key drift
    const keyDriftSummary = makeSummary({
      source_id: "src_drift",
      name: "Burs duyuruları",
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "needs_attention",
    });
    createMockBackend({
      sources: [keyDriftSummary],
      bySource: {
        src_drift: {
          detail: makeDetail(keyDriftSummary),
          records: {
            source_id: "src_drift",
            is_stale: true,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_drift",
            events: [
              makeEvent({
                event_id: "evt_drift",
                source_id: "src_drift",
                run_id: "run_drift",
                record_key: null,
                kind: "incident",
                changed_fields: [],
                before: null,
                after: { reason: "key_drift" },
                quarantined: true,
                created_at: T_V3,
              }),
            ],
            total_count: 1,
            next_cursor: null,
          },
        },
      },
    });

    const firstRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Sitedeki tüm kayıt kimlikleri birden değişti\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(/elle yeniden temel alma M4'te eklenir/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Bu kayıtlar .* son sağlıklı kontrolden/),
    ).toBeInTheDocument();
    firstRender.unmount();

    // 2. Suspect / silent empty
    const suspectSummary = makeSummary({
      source_id: "src_suspect",
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "quarantined",
    });
    createMockBackend({
      sources: [suspectSummary],
      bySource: {
        src_suspect: {
          detail: makeDetail(suspectSummary),
          records: {
            source_id: "src_suspect",
            is_stale: true,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_suspect",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const secondRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(screen.getByText(/bu 1\.'si\./)).toBeInTheDocument();
    });
    expect(screen.getByText("Bayat")).toBeInTheDocument();
    secondRender.unmount();

    // 3. Bulk rotation -> quiet card in Değişiklikler + Kayıtları gör jumps back to Kayıtlar
    const bulkSummary = makeSummary({
      source_id: "src_bulk",
      health_state: "healthy",
      is_stale: false,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
      last_run_status: "ok",
    });
    createMockBackend({
      sources: [bulkSummary],
      bySource: {
        src_bulk: {
          detail: makeDetail(bulkSummary),
          records: {
            source_id: "src_bulk",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_bulk",
            events: [
              makeEvent({
                event_id: "evt_bulk",
                source_id: "src_bulk",
                run_id: "run_bulk",
                record_key: null,
                kind: "bulk_summary",
                changed_fields: [],
                before: null,
                after: { gone_count: 6, new_count: 6, changed_count: 0 },
                created_at: T_V3,
              }),
            ],
            total_count: 1,
            next_cursor: null,
          },
        },
      },
    });

    const thirdRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Değişiklikler/ }));
    expect(screen.getByText("Dönem listesi yenilendi")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Kayıtları gör" }));
    const bulkRecordsTab = screen.getByRole("tab", { name: /Kayıtlar/ });
    expect(bulkRecordsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(bulkRecordsTab);
    thirdRender.unmount();

    // 4. Fetch error -> Kontrol başarısız beside preserved Sağlıklı + sanitized error line
    const fetchErrSummary = makeSummary({
      source_id: "src_fetch_err",
      health_state: "healthy",
      is_stale: false,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "fetch_error",
    });
    createMockBackend({
      sources: [fetchErrSummary],
      bySource: {
        src_fetch_err: {
          detail: makeDetail({
            ...fetchErrSummary,
            last_error_message:
              "ConnectTimeout:\n127.0.0.1:8765 10 sn içinde yanıt vermedi",
          }),
          records: {
            source_id: "src_fetch_err",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_fetch_err",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const fourthRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Son kontrolde siteye ulaşılamadı\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(
        "ConnectTimeout: 127.0.0.1:8765 10 sn içinde yanıt vermedi",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Kontrol başarısız")).toBeInTheDocument();
    expect(screen.getByText("Sağlıklı")).toBeInTheDocument();
    fourthRender.unmount();

    // 5. Pre-first-run empty
    const preFirstRunSummary = makeSummary({
      source_id: "src_idle",
      name: "Bölüm ilanları",
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    createMockBackend({
      sources: [preFirstRunSummary],
      bySource: {
        src_idle: {
          detail: makeDetail(preFirstRunSummary),
          records: {
            source_id: "src_idle",
            is_stale: false,
            records: [],
            total_count: 0,
            next_cursor: null,
          },
          events: {
            source_id: "src_idle",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const fifthRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Bu kaynakta henüz kayıt yok\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.getAllByRole("button", { name: "Şimdi kontrol et" }).length,
    ).toBeGreaterThanOrEqual(1);
    fifthRender.unmount();

    // 6. Empty workspace (sources: [])
    createMockBackend({ sources: [], bySource: {} });
    const sixthRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Henüz izlenen kaynak yok/i),
      ).toBeInTheDocument();
    });
    sixthRender.unmount();

    // 7. Initial REST error with Tekrar dene retry recovery
    const eventSources: MockEventSource[] = [];
    class RetryEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        eventSources.push(this);
      }
    }
    vi.stubGlobal("EventSource", RetryEventSource);

    let failedOnce = false;
    const retryFetch = vi.fn<typeof fetch>(async () => {
      if (!failedOnce) {
        failedOnce = true;
        return makeJsonResponse({ detail: "Sunucu geçici olarak kapalı" }, 503);
      }
      return makeJsonResponse([]);
    });
    vi.stubGlobal("fetch", retryFetch);

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Sunucu geçici olarak kapalı",
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "Tekrar dene" }));
    await waitFor(() => {
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(
        screen.getByText(/Henüz izlenen kaynak yok/i),
      ).toBeInTheDocument();
    });
  });
});

describe("Static CSS & Component Hygiene Audit", () => {
  it("imports both tokens.css and app.css from main.tsx and verifies app.css has zero hex/rgb/hsl/font/CDN literals and required layout contracts", async () => {
    const { fs, path, srcDir } = await loadNodeModules();

    const mainTsx = fs.readFileSync(path.resolve(srcDir, "main.tsx"), "utf8");
    expect(mainTsx).toMatch(/import\s+["']\.\/styles\/tokens\.css["'];/);
    expect(mainTsx).toMatch(/import\s+["']\.\/styles\/app\.css["'];/);

    const appCssPath = path.resolve(srcDir, "styles/app.css");
    expect(fs.existsSync(appCssPath), "frontend/src/styles/app.css must exist").toBe(
      true,
    );

    const rawCss = fs.readFileSync(appCssPath, "utf8");
    const css = rawCss.replace(/\/\*[\s\S]*?\*\//g, "");

    // ZERO hardcoded hex colors, rgb/rgba/hsl/hsla literals, font names, or external URLs
    expect(css.match(/#[0-9a-fA-F]{3,8}\b/g) ?? []).toEqual([]);
    expect(css.match(/\b(?:rgb|rgba|hsl|hsla)\s*\(/gi) ?? []).toEqual([]);
    expect(
      css.match(
        /\b(?:Atkinson|Inter|Roboto|Segoe UI|Helvetica|Arial|Menlo|Consolas|SFMono|sans-serif|monospace)\b/gi,
      ) ?? [],
    ).toEqual([]);
    expect(css.match(/(?:https?:)?\/\/[^\s"'`)<>]+/gi) ?? []).toEqual([]);

    // Required desktop & mobile layout invariants
    expect(css).toContain("256px");
    expect(css).toContain("56px");
    expect(css).toContain("1180px");
    expect(css).toContain("60px");
    expect(css).toMatch(/@media\s*\(\s*max-width\s*:\s*720px\s*\)/);
    expect(css).toMatch(/min-height\s*:\s*44px/);
    expect(css).toContain(".toolbar-summary-prefix");
    expect(css).toContain(".tbl-wrap");
    expect(css).toContain(".cards");

    // Specific layout & accessibility invariants verified in review:
    // 1. Table cell helpers outrank `.tbl tbody td` / `.tbl thead th` specificity
    expect(css).toMatch(/\.tbl\s+tbody\s+td\.col-seen\s*\{[^}]*color\s*:\s*var\(--muted\)/);
    expect(css).toMatch(
      /\.tbl\s+thead\s+th\.col-action[\s\S]*\.tbl\s+tbody\s+td\.col-action\s*\{[^}]*padding-top\s*:\s*6px/,
    );
    // 2. Search <input> itself meets >= 44px tap-target minimum
    expect(css).toMatch(/\.search-input\s*\{[^}]*min-height\s*:\s*44px/);
    // 3. Banner body uses flex-basis 0% so icon stays inline on mobile wrap
    expect(css).toMatch(/\.state-banner-body\s*\{[^}]*flex\s*:\s*1\s+1\s+0%/);
    // 4. Dark-mode mobile menu option highlight contrasts against var(--surface)
    expect(css).toMatch(
      /\.mbar-option:hover,\s*\.mbar-option\[aria-selected="true"\]\s*\{[^}]*background-color\s*:\s*var\(--surface-alt\)/,
    );
    // 5. Mobile segmented filter uses proportional flex instead of squeezing 3 equal grid columns
    const mobileBlock = css.split(/@media\s*\(\s*max-width\s*:\s*720px\s*\)/)[1] ?? "";
    expect(mobileBlock).toMatch(/\.seg\s*\{[^}]*display\s*:\s*flex/);
    expect(mobileBlock).not.toMatch(/grid-template-columns\s*:\s*repeat\(3/);
    // 6. Desktop table row accent bar uses ::before pseudo-element (avoids Chromium border-collapse inset shadow artifact)
    expect(css).toMatch(
      /\.tbl\s+tbody\s+tr\.row--new\s+td:first-child::before[\s\S]*background-color\s*:\s*var\(--mark\)/,
    );

    // --mark MUST NEVER be assigned to normal text color (only icons .i / svg or non-text properties)
    const ruleRegex = /([^{}]+)\{([^{}]+)\}/g;
    for (const match of css.matchAll(ruleRegex)) {
      const selector = (match[1] ?? "").trim();
      const body = match[2] ?? "";
      if (/(?:^|[;\s])color\s*:\s*var\(\s*--mark\s*\)/i.test(body)) {
        const selectorParts = selector.split(",").map((s) => s.trim());
        for (const part of selectorParts) {
          expect(
            /(?:\.i|svg)\b/.test(part),
            `--mark used as text color in non-icon selector "${part}"`,
          ).toBe(true);
        }
      }
      // Links must NEVER have text-decoration: none in app.css
      if (/(?:^|[\s,+>~])a(?:[:.\s\[]|$)/.test(selector)) {
        expect(
          body,
          `link selector "${selector}" must keep text-decoration: underline`,
        ).not.toMatch(/text-decoration\s*:\s*none/i);
      }
    }
  });

  it("enforces ZERO hardcoded hex/rgb/hsl colors, inline style= attributes, hardcoded font names, or external URLs across all non-test src/**/*.tsx files", async () => {
    const { fs, path, srcDir } = await loadNodeModules();

    const tsxFiles: string[] = [];
    const walk = (dir: string): void => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const fullPath = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          walk(fullPath);
        } else if (
          entry.isFile() &&
          entry.name.endsWith(".tsx") &&
          !entry.name.endsWith(".test.tsx")
        ) {
          tsxFiles.push(fullPath);
        }
      }
    };
    walk(srcDir);

    expect(tsxFiles.length).toBeGreaterThanOrEqual(7);

    const stripJsCommentsPreservingUrls = (source: string): string =>
      source.replace(
        /"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|`(?:\\.|[^`\\])*`|https?:\/\/[^\s"'`)<>]+|\/\*[\s\S]*?\*\/|\/\/[^\r\n]*/gi,
        (match) => (match.startsWith("/") ? "" : match),
      );

    const findExternalUrls = (source: string): string[] =>
      stripJsCommentsPreservingUrls(source).match(
        /(?:https?:)?\/\/[^\s"'`)<>]+/gi,
      ) ?? [];

    // Self-check: ensure the URL detector genuinely flags synthetic external URLs
    // while ignoring ordinary JS line comments.
    expect(findExternalUrls('const u = "https://example.com/a.css";')).toEqual([
      "https://example.com/a.css",
    ]);
    expect(findExternalUrls("const u = 'http://example.com/b';")).toEqual([
      "http://example.com/b",
    ]);
    expect(findExternalUrls('<script src="//cdn.example.com/lib.js" />')).toEqual([
      "//cdn.example.com/lib.js",
    ]);
    expect(findExternalUrls("<p>https://example.com</p>")).toEqual([
      "https://example.com",
    ]);
    expect(findExternalUrls("// ordinary comment with no url\nconst x = 1;")).toEqual(
      [],
    );

    for (const filePath of tsxFiles) {
      const rel = path.relative(srcDir, filePath);
      const raw = fs.readFileSync(filePath, "utf8");
      const stripped = stripJsCommentsPreservingUrls(raw);

      expect(
        stripped.match(/#[0-9a-fA-F]{3,8}\b/g) ?? [],
        `hardcoded hex color in ${rel}`,
      ).toEqual([]);
      expect(
        stripped.match(/\b(?:rgb|rgba|hsl|hsla)\s*\(/gi) ?? [],
        `hardcoded rgb/hsl color in ${rel}`,
      ).toEqual([]);
      expect(
        stripped.match(/\bstyle\s*=\s*\{/g) ?? [],
        `inline style= attribute in ${rel}`,
      ).toEqual([]);
      expect(
        stripped.match(
          /\b(?:Atkinson|Inter|Roboto|Segoe UI|Helvetica|Arial|Menlo|Consolas)\b/gi,
        ) ?? [],
        `hardcoded font name in ${rel}`,
      ).toEqual([]);
      expect(findExternalUrls(raw), `external URL in ${rel}`).toEqual([]);
    }
  });
});
