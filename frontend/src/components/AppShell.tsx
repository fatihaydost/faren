import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import type { components } from "../api/generated";
import type { ConnectionStatus } from "../api/sseClient";
import { getConnectionStatusLabelTr, getHealthLabelTr } from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ClockIcon,
  WifiOffIcon,
} from "./Icons";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];

export interface AppShellProps {
  readonly sources: readonly SourceSummaryDTO[];
  readonly selectedSourceId: string | null;
  readonly onSelectSource: (sourceId: string) => void;
  readonly sseStatus: ConnectionStatus;
  readonly children: ReactNode;
}

type SourceStatusTone = "ok" | "warn" | "bad" | "idle";
type SourceStatusIconKind = "check" | "triangle" | "octagon" | "clock";

interface SourceSidebarMeta {
  readonly tone: SourceStatusTone;
  readonly iconKind: SourceStatusIconKind;
  readonly sublabel: string;
}

const TR_COUNT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 0,
});

function formatRecordCountTr(count: number): string {
  return `${TR_COUNT_FORMATTER.format(count)} kayıt`;
}

function getSourceSidebarMeta(source: SourceSummaryDTO): SourceSidebarMeta {
  if (source.health_state === "needs_attention") {
    return {
      tone: "bad",
      iconKind: "octagon",
      sublabel: getHealthLabelTr("needs_attention"),
    };
  }

  if (source.health_state === "suspect") {
    const label = getHealthLabelTr("suspect");
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: source.is_stale ? `${label} · bayat` : label,
    };
  }

  if (source.health_state !== "healthy") {
    const label = getHealthLabelTr(source.health_state);
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: source.is_stale ? `${label} · bayat` : label,
    };
  }

  if (
    source.last_run_status === "fetch_error" ||
    source.last_run_status === "interrupted"
  ) {
    const hasKnownRecords =
      source.baseline_established || source.active_record_count > 0;
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: hasKnownRecords
        ? `Kontrol başarısız · ${formatRecordCountTr(source.active_record_count)}`
        : "Kontrol başarısız",
    };
  }

  if (
    !source.baseline_established &&
    (source.last_run_at === null || source.last_run_at === undefined)
  ) {
    return {
      tone: "idle",
      iconKind: "clock",
      sublabel: "Henüz kontrol edilmedi",
    };
  }

  return {
    tone: "ok",
    iconKind: "check",
    sublabel: `${getHealthLabelTr("healthy")} · ${formatRecordCountTr(source.active_record_count)}`,
  };
}

function renderStatusIcon(iconKind: SourceStatusIconKind): ReactNode {
  switch (iconKind) {
    case "check":
      return <CheckCircleIcon />;
    case "triangle":
      return <AlertTriangleIcon />;
    case "octagon":
      return <AlertOctagonIcon />;
    case "clock":
      return <ClockIcon />;
  }
}

function getConnectionClassName(sseStatus: ConnectionStatus): string {
  switch (sseStatus) {
    case "connected":
      return "live";
    case "connecting":
      return "live connecting";
    case "disconnected":
      return "live off";
  }
}

function renderConnectionGlyph(sseStatus: ConnectionStatus): ReactNode {
  switch (sseStatus) {
    case "connected":
      return <i aria-hidden="true" />;
    case "connecting":
      return <ClockIcon />;
    case "disconnected":
      return <WifiOffIcon />;
  }
}

export function AppShell({
  sources,
  selectedSourceId,
  onSelectSource,
  sseStatus,
  children,
}: AppShellProps) {
  const [isSwitcherOpen, setIsSwitcherOpen] = useState(false);
  const listboxId = useId();

  const switcherRef = useRef<HTMLDivElement | null>(null);
  const switchButtonRef = useRef<HTMLButtonElement | null>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const pendingFocusIndexRef = useRef<number | null>(null);

  const activeSource =
    selectedSourceId !== null
      ? (sources.find((source) => source.source_id === selectedSourceId) ?? null)
      : null;

  const connectionLabel = getConnectionStatusLabelTr(sseStatus);
  const connectionClassName = getConnectionClassName(sseStatus);

  const closeSwitcher = useCallback((restoreFocus: boolean): void => {
    setIsSwitcherOpen(false);
    if (restoreFocus) {
      switchButtonRef.current?.focus();
    }
  }, []);

  useEffect(() => {
    if (!isSwitcherOpen) {
      return;
    }

    if (pendingFocusIndexRef.current !== null) {
      const targetIndex = pendingFocusIndexRef.current;
      pendingFocusIndexRef.current = null;
      optionRefs.current[targetIndex]?.focus();
    }

    const handleKeyDown = (event: globalThis.KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeSwitcher(true);
      }
    };

    const handleOutsideEvent = (event: Event): void => {
      const target = event.target;
      if (
        target instanceof Node &&
        switcherRef.current !== null &&
        !switcherRef.current.contains(target)
      ) {
        closeSwitcher(false);
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    document.addEventListener("mousedown", handleOutsideEvent);
    document.addEventListener("click", handleOutsideEvent);
    document.addEventListener("focusin", handleOutsideEvent);

    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("mousedown", handleOutsideEvent);
      document.removeEventListener("click", handleOutsideEvent);
      document.removeEventListener("focusin", handleOutsideEvent);
    };
  }, [isSwitcherOpen, closeSwitcher]);

  const handleMobileSelect = useCallback(
    (sourceId: string): void => {
      onSelectSource(sourceId);
      closeSwitcher(true);
    },
    [onSelectSource, closeSwitcher],
  );

  const handleSwitchKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>): void => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
        return;
      }
      if (sources.length === 0) {
        return;
      }
      event.preventDefault();
      const activeIndex = sources.findIndex(
        (source) => source.source_id === selectedSourceId,
      );
      const targetIndex =
        activeIndex >= 0
          ? activeIndex
          : event.key === "ArrowUp"
            ? sources.length - 1
            : 0;
      if (isSwitcherOpen) {
        const optionButton = optionRefs.current[targetIndex];
        if (optionButton !== null && optionButton !== undefined) {
          optionButton.focus();
        }
        return;
      }
      pendingFocusIndexRef.current = targetIndex;
      setIsSwitcherOpen(true);
    },
    [isSwitcherOpen, sources, selectedSourceId],
  );

  const handleListboxKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>): void => {
      if (
        event.key !== "ArrowDown" &&
        event.key !== "ArrowUp" &&
        event.key !== "Home" &&
        event.key !== "End"
      ) {
        return;
      }

      const buttons = optionRefs.current
        .slice(0, sources.length)
        .filter((node): node is HTMLButtonElement => node !== null);

      if (buttons.length === 0) {
        return;
      }

      event.preventDefault();
      const currentIndex = buttons.findIndex(
        (node) => node === document.activeElement,
      );

      let nextIndex: number;
      switch (event.key) {
        case "ArrowDown":
          nextIndex = currentIndex < 0 ? 0 : (currentIndex + 1) % buttons.length;
          break;
        case "ArrowUp":
          nextIndex =
            currentIndex <= 0 ? buttons.length - 1 : currentIndex - 1;
          break;
        case "Home":
          nextIndex = 0;
          break;
        case "End":
          nextIndex = buttons.length - 1;
          break;
      }

      buttons[nextIndex]?.focus();
    },
    [sources.length],
  );

  return (
    <>
      <a className="skip-link" href="#main-content">
        İçeriğe geç
      </a>

      <div className="shell">
        <aside className="sidebar" aria-label="Kaynaklar">
          <div className="brand">
            <picture>
              <source
                media="(prefers-color-scheme: dark)"
                srcSet="/brand/logo-dark.svg"
              />
              <img
                src="/brand/logo-light.svg"
                alt="Faren"
                width={124}
                height={22}
              />
            </picture>
          </div>

          <p className="nav-label">Kaynaklar</p>

          <nav className="nav" aria-label="İzlenen kaynaklar">
            {sources.length === 0 ? (
              <p className="nav-empty">Henüz kaynak yok</p>
            ) : (
              sources.map((source) => {
                const isSelected = source.source_id === selectedSourceId;
                const meta = getSourceSidebarMeta(source);

                return (
                  <button
                    key={source.source_id}
                    type="button"
                    className="nav-item"
                    aria-current={isSelected ? "page" : undefined}
                    onClick={() => onSelectSource(source.source_id)}
                  >
                    <span className={meta.tone}>
                      {renderStatusIcon(meta.iconKind)}
                    </span>
                    <span className="nav-item-text">
                      <span className="nm">{source.name}</span>
                      <span className="mt">{meta.sublabel}</span>
                    </span>
                  </button>
                );
              })
            )}
          </nav>
        </aside>

        <div className="main">
          <div className="mbar">
            <picture className="mbar-brand">
              <source
                media="(prefers-color-scheme: dark)"
                srcSet="/brand/symbol-dark.svg"
              />
              <img
                className="sym"
                src="/brand/symbol-light.svg"
                alt="Faren"
                width={33}
                height={21}
              />
            </picture>

            <div className="mbar-switcher" ref={switcherRef}>
              <button
                ref={switchButtonRef}
                type="button"
                className="switch"
                aria-haspopup="listbox"
                aria-expanded={isSwitcherOpen}
                aria-controls={isSwitcherOpen ? listboxId : undefined}
                onClick={() => setIsSwitcherOpen((open) => !open)}
                onKeyDown={handleSwitchKeyDown}
              >
                <span>{activeSource?.name ?? "Kaynaklar"}</span>
                <ChevronDownIcon />
              </button>

              {isSwitcherOpen ? (
                sources.length === 0 ? (
                  <div
                    id={listboxId}
                    role="region"
                    aria-label="İzlenen kaynaklar"
                    className="mbar-menu"
                  >
                    <p className="mbar-menu-empty">Henüz kaynak yok</p>
                  </div>
                ) : (
                  <div
                    id={listboxId}
                    role="listbox"
                    aria-label="İzlenen kaynaklar"
                    className="mbar-menu"
                    onKeyDown={handleListboxKeyDown}
                  >
                    {sources.map((source, index) => {
                      const isSelected = source.source_id === selectedSourceId;
                      const meta = getSourceSidebarMeta(source);

                      return (
                        <button
                          key={source.source_id}
                          ref={(node) => {
                            optionRefs.current[index] = node;
                          }}
                          type="button"
                          role="option"
                          aria-selected={isSelected}
                          className="mbar-option"
                          onClick={() => handleMobileSelect(source.source_id)}
                        >
                          <span className={meta.tone}>
                            {renderStatusIcon(meta.iconKind)}
                          </span>
                          <span className="mbar-option-text">
                            <span className="nm">{source.name}</span>
                            <span className="mt">{meta.sublabel}</span>
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )
              ) : null}
            </div>

            <span
              className={connectionClassName}
              role="status"
              aria-label={connectionLabel}
              data-status={sseStatus}
            >
              {renderConnectionGlyph(sseStatus)}
            </span>
          </div>

          <header className="topbar">
            <div className="crumb">
              <span>Kaynaklar</span>
              {activeSource !== null ? (
                <>
                  <span aria-hidden="true">/</span>
                  <b>{activeSource.name}</b>
                </>
              ) : null}
            </div>

            <span className="spacer" aria-hidden="true" />

            <span
              className={connectionClassName}
              role="status"
              aria-live="polite"
              data-status={sseStatus}
            >
              {renderConnectionGlyph(sseStatus)}
              <span>{connectionLabel}</span>
            </span>
          </header>

          <main id="main-content" className="content" tabIndex={-1}>
            {children}
          </main>
        </div>
      </div>
    </>
  );
}
