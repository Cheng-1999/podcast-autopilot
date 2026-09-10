// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Overview, offsetFromFraction, viewportRect } from "../src/editor/Overview";

vi.mock("../src/i18n", () => ({
  useLocale: () => ({ locale: "en", t: (key: string) => key }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
let container: HTMLDivElement;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
});

describe("overview offset math", () => {
  it("centres the clicked point in the window and clamps to the recording", () => {
    // 600 s recording, 60 s window: the middle click centres on 300 s.
    expect(offsetFromFraction(0.5, 600, 60)).toBeCloseTo(270, 6);
    expect(offsetFromFraction(0, 600, 60)).toBe(0);
    expect(offsetFromFraction(1, 600, 60)).toBeCloseTo(540, 6);
    // Outside the canvas the pointer is clamped, never negative or past the end.
    expect(offsetFromFraction(-0.4, 600, 60)).toBe(0);
    expect(offsetFromFraction(1.8, 600, 60)).toBeCloseTo(540, 6);
  });

  it("returns zero for a window at least as long as the recording", () => {
    expect(offsetFromFraction(0.5, 600, 600)).toBe(0);
    expect(offsetFromFraction(0.5, 600, 5000)).toBe(0);
    expect(offsetFromFraction(0.5, 0, 60)).toBe(0);
    expect(offsetFromFraction(Number.NaN, 600, 60)).toBe(0);
  });

  it("maps the viewport rectangle onto the minimap pixels", () => {
    expect(viewportRect(270, 600, 60, 1200)).toEqual({ x: 540, width: 120 });
    expect(viewportRect(0, 600, 600, 1200)).toEqual({ x: 0, width: 1200 });
    // A very short window still leaves a grabbable 2px marker.
    expect(viewportRect(300, 600, 0.5, 100).width).toBe(2);
    // Offsets past the end clamp back onto the strip.
    expect(viewportRect(9000, 600, 60, 1200).x).toBe(1080);
    expect(viewportRect(0, 0, 60, 1200)).toEqual({ x: 0, width: 0 });
  });
});

describe("Overview canvas", () => {
  it("exposes an accessible name and does not crash without a 2d context", () => {
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    act(() => root.render(<Overview peaks={[[-1000, 1000], [-2000, 2000]]} duration={600}
      items={[{ id: "c1", kind: "cut", start: 10, end: 12, reason: "pause", enabled: true }]}
      offset={0} span={60} time={5} disabled={false} onOffset={() => {}} />));
    const canvas = container.querySelector("canvas.editor-overview");
    expect(canvas).not.toBeNull();
    expect(canvas!.getAttribute("aria-label")).toBe("editor.overview");
    expect(canvas!.getAttribute("role")).toBe("img");
  });
});
