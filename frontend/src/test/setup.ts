import { afterEach } from "vitest";

import { LOCALE_STORAGE_KEY, setActiveLocale } from "../i18n";

Object.defineProperty(window.navigator, "language", {
  value: "tr-TR",
  configurable: true,
});

setActiveLocale("tr", { persist: false });

afterEach(() => {
  setActiveLocale("tr", { persist: false });
  try {
    window.localStorage.removeItem(LOCALE_STORAGE_KEY);
  } catch {
    // Ignore storage errors in jsdom cleanup.
  }
});
