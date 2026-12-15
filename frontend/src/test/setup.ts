import { afterEach } from "vitest";

import { LOCALE_STORAGE_KEY, resetLocaleState } from "../i18n";

Object.defineProperty(window.navigator, "language", {
  value: "tr-TR",
  configurable: true,
});

resetLocaleState("tr");

afterEach(() => {
  resetLocaleState("tr");
  // App mirrors its view into location.hash; start every test from a clean address.
  window.history.replaceState(null, "", "/");
  try {
    window.localStorage.removeItem(LOCALE_STORAGE_KEY);
  } catch {
    // Ignore storage errors in jsdom cleanup.
  }
});
