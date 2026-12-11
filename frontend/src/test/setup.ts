import { afterEach } from "vitest";

import { LOCALE_STORAGE_KEY, resetLocaleState } from "../i18n";

Object.defineProperty(window.navigator, "language", {
  value: "tr-TR",
  configurable: true,
});

resetLocaleState("tr");

afterEach(() => {
  resetLocaleState("tr");
  try {
    window.localStorage.removeItem(LOCALE_STORAGE_KEY);
  } catch {
    // Ignore storage errors in jsdom cleanup.
  }
});
