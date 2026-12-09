import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, describe, expect, it } from "vitest";

import { App } from "./App";

afterEach(() => {
  cleanup();
});

describe("App walking skeleton", () => {
  it("renders the neutral walking-skeleton heading", () => {
    render(createElement(App));

    const heading = screen.getByRole("heading", {
      level: 1,
      name: "Faren — M0 Walking Skeleton",
    });
    expect(heading).toBeInTheDocument();
  });
});
