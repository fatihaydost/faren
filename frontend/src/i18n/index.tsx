import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
  type ReactNode,
} from "react";

export type Locale = "tr" | "en";

export const LOCALE_STORAGE_KEY = "faren.locale";

type LocaleListener = () => void;

let activeLocale: Locale = "tr";
let hasExplicitLocale = false;
const listeners = new Set<LocaleListener>();

function normalizeLocale(raw: string | null | undefined): Locale | null {
  if (typeof raw !== "string") {
    return null;
  }
  const lowered = raw.trim().toLowerCase();
  if (lowered === "tr" || lowered.startsWith("tr-")) {
    return "tr";
  }
  if (lowered === "en" || lowered.startsWith("en-")) {
    return "en";
  }
  return null;
}

export interface DetectLocaleOptions {
  readonly search?: string;
  readonly storage?: Pick<Storage, "getItem"> | null;
  readonly navigatorLanguage?: string | null;
}

/**
 * Resolves the initial UI locale in priority order:
 * 1. URL query parameter (`?lang=en` or `?lang=tr`)
 * 2. Persisted `localStorage["faren.locale"]`
 * 3. Browser language (`tr*` -> `"tr"`, anything else -> `"en"`)
 */
export function detectInitialLocale(options: DetectLocaleOptions = {}): Locale {
  const search =
    options.search !== undefined
      ? options.search
      : typeof window !== "undefined"
        ? window.location.search
        : "";
  if (search.length > 0) {
    try {
      const params = new URLSearchParams(search);
      const fromQuery = normalizeLocale(params.get("lang"));
      if (fromQuery !== null) {
        return fromQuery;
      }
    } catch {
      // Ignore malformed query strings.
    }
  }

  try {
    const storage =
      options.storage !== undefined
        ? options.storage
        : typeof window !== "undefined"
          ? window.localStorage
          : null;
    if (storage !== null) {
      const fromStorage = normalizeLocale(storage.getItem(LOCALE_STORAGE_KEY));
      if (fromStorage !== null) {
        return fromStorage;
      }
    }
  } catch {
    // Ignore SecurityError / storage access errors in restricted browsers.
  }

  const navLang =
    options.navigatorLanguage !== undefined
      ? options.navigatorLanguage
      : typeof navigator !== "undefined"
        ? navigator.language
        : null;
  if (typeof navLang === "string" && navLang.trim().length > 0) {
    return navLang.trim().toLowerCase().startsWith("tr") ? "tr" : "en";
  }

  return "tr";
}

export function getActiveLocale(): Locale {
  return activeLocale;
}

export function getIntlLocale(locale: Locale = activeLocale): string {
  return locale === "en" ? "en-US" : "tr-TR";
}

export function setActiveLocale(
  next: Locale,
  options: { readonly persist?: boolean } = {},
): void {
  hasExplicitLocale = true;
  const persist = options.persist ?? false;
  if (persist && typeof window !== "undefined") {
    try {
      window.localStorage.setItem(LOCALE_STORAGE_KEY, next);
    } catch {
      // Ignore storage write failures.
    }
  }
  if (typeof document !== "undefined" && document.documentElement !== null) {
    document.documentElement.lang = next;
  }
  if (activeLocale !== next) {
    activeLocale = next;
    for (const listener of listeners) {
      listener();
    }
  }
}

/**
 * Resets locale state back to default uninitialized Turkish (intended for test cleanup).
 */
export function resetLocaleState(fallback: Locale = "tr"): void {
  hasExplicitLocale = false;
  if (typeof document !== "undefined" && document.documentElement !== null) {
    document.documentElement.lang = fallback;
  }
  if (activeLocale !== fallback) {
    activeLocale = fallback;
    for (const listener of listeners) {
      listener();
    }
  }
}

export function subscribeLocale(listener: LocaleListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Picks between Turkish and English copy using the active (or explicit) locale.
 */
export function tx(
  trText: string,
  enText: string,
  locale: Locale = activeLocale,
): string {
  return locale === "en" ? enText : trText;
}

export interface LocaleContextValue {
  readonly locale: Locale;
  readonly intlLocale: string;
  readonly isEn: boolean;
  readonly setLocale: (next: Locale) => void;
  readonly tx: (trText: string, enText: string) => string;
}

const LocaleContext = createContext<LocaleContextValue | null>(null);

export interface LocaleProviderProps {
  readonly initialLocale?: Locale;
  readonly children: ReactNode;
}

export function LocaleProvider({
  initialLocale,
  children,
}: LocaleProviderProps) {
  useEffect(() => {
    if (initialLocale !== undefined) {
      setActiveLocale(initialLocale, { persist: false });
    } else if (!hasExplicitLocale) {
      setActiveLocale(detectInitialLocale(), { persist: false });
    } else if (
      typeof document !== "undefined" &&
      document.documentElement !== null
    ) {
      document.documentElement.lang = getActiveLocale();
    }
  }, [initialLocale]);

  const locale = useSyncExternalStore<Locale>(
    subscribeLocale,
    getActiveLocale,
    () => initialLocale ?? "tr",
  );

  const setLocale = useCallback((next: Locale) => {
    setActiveLocale(next, { persist: true });
  }, []);

  const translate = useCallback(
    (trText: string, enText: string) => (locale === "en" ? enText : trText),
    [locale],
  );

  const value = useMemo<LocaleContextValue>(
    () => ({
      locale,
      intlLocale: getIntlLocale(locale),
      isEn: locale === "en",
      setLocale,
      tx: translate,
    }),
    [locale, setLocale, translate],
  );

  return (
    <LocaleContext.Provider value={value}>{children}</LocaleContext.Provider>
  );
}

export function useLocale(): LocaleContextValue {
  const ctx = useContext(LocaleContext);
  const storeLocale = useSyncExternalStore<Locale>(
    subscribeLocale,
    getActiveLocale,
    () => "tr",
  );

  const fallbackSetLocale = useCallback((next: Locale) => {
    setActiveLocale(next, { persist: true });
  }, []);

  const fallbackTx = useCallback(
    (trText: string, enText: string) =>
      storeLocale === "en" ? enText : trText,
    [storeLocale],
  );

  return useMemo<LocaleContextValue>(() => {
    if (ctx !== null) {
      return ctx;
    }
    return {
      locale: storeLocale,
      intlLocale: getIntlLocale(storeLocale),
      isEn: storeLocale === "en",
      setLocale: fallbackSetLocale,
      tx: fallbackTx,
    };
  }, [ctx, storeLocale, fallbackSetLocale, fallbackTx]);
}
