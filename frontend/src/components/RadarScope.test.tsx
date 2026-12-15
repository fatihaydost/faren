import "@testing-library/jest-dom/vitest";
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RadarScope } from "./RadarScope";

describe("RadarScope", () => {
  it("is decorative: aria-hidden, not focusable, and free of inline style attributes", () => {
    const { container } = render(
      <RadarScope blips={[{ key: "a" }]} echoes={[{ key: "b" }]} />,
    );
    const svg = container.querySelector("svg[data-radar-scope]");
    expect(svg).not.toBeNull();
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg).toHaveAttribute("focusable", "false");
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("places marks deterministically by key across renders", () => {
    const marks = [{ key: "src_1" }, { key: "src_2" }];
    const first = render(<RadarScope blips={marks} echoes={marks} />);
    const second = render(<RadarScope blips={marks} echoes={marks} />);
    const coords = (root: HTMLElement) =>
      Array.from(
        root.querySelectorAll(".radar-scope-blip, .radar-scope-echo-core"),
      ).map((node) => `${node.getAttribute("cx")},${node.getAttribute("cy")}`);
    expect(coords(first.container)).toEqual(coords(second.container));
    expect(coords(first.container)).toHaveLength(4);
  });

  it("caps blips and echoes at twelve each so a large source stays legible", () => {
    const many = Array.from({ length: 40 }, (_, i) => ({ key: `k${i}` }));
    const { container } = render(<RadarScope blips={many} echoes={many} />);
    expect(container.querySelectorAll(".radar-scope-blip")).toHaveLength(12);
    expect(container.querySelectorAll(".radar-scope-echo")).toHaveLength(12);
  });

  it("renders the halftone ring field without any marks", () => {
    const { container } = render(<RadarScope />);
    expect(container.querySelectorAll(".radar-scope-dot").length).toBeGreaterThan(100);
    expect(container.querySelector(".radar-scope-echo")).toBeNull();
  });
});
