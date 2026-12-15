import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LocaleProvider, getActiveLocale, setActiveLocale } from "../i18n";
import { LanguageSetting } from "./LanguageSetting";

afterEach(() => {
  cleanup();
  setActiveLocale("tr", { persist: false });
});

describe("LanguageSetting", () => {
  it("names each language in itself, marks the active one, and switches on an explicit click", () => {
    setActiveLocale("tr", { persist: false });
    const onLocaleChange = vi.fn();
    render(
      <LocaleProvider>
        <LanguageSetting onLocaleChange={onLocaleChange} />
      </LocaleProvider>,
    );

    expect(screen.getByRole("heading", { level: 2, name: "Arayüz dili" })).toBeInTheDocument();
    const tr = screen.getByRole("button", { name: "Türkçe" });
    const en = screen.getByRole("button", { name: "English" });
    expect(tr).toHaveAttribute("lang", "tr");
    expect(en).toHaveAttribute("lang", "en");
    expect(tr).toHaveAttribute("aria-pressed", "true");
    expect(en).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(en);
    expect(getActiveLocale()).toBe("en");
    expect(onLocaleChange).toHaveBeenCalledWith("en");
    expect(screen.getByRole("heading", { level: 2, name: "Interface language" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "English" })).toHaveAttribute("aria-pressed", "true");
  });

  it("does not resync preferences when the active language is clicked again", () => {
    setActiveLocale("tr", { persist: false });
    const onLocaleChange = vi.fn();
    render(
      <LocaleProvider>
        <LanguageSetting onLocaleChange={onLocaleChange} />
      </LocaleProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Türkçe" }));
    expect(onLocaleChange).not.toHaveBeenCalled();
  });
});
