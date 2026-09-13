// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Overview, offsetFromFraction, viewportRect } from "../src/editor/Overview";
import { paletteFor, withAlpha } from "../src/editor/canvasTokens";
import { splitRules } from "../src/editor/splitRules";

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

describe("split rule offsets", () => {
  const splits = [
    { id: "s2", at: 400, title: "Third", episode: 11 },
    { id: "s1", at: 200, title: "Second", episode: 10 },
  ];

  it("maps every split in the window onto its pixel, in time order", () => {
    // The minimap passes the whole recording: 200 s of 600 lands a third in.
    expect(splitRules(splits, 0, 600, 1200)).toEqual([
      { at: 200, label: "10", x: 400 },
      { at: 400, label: "11", x: 800 },
    ]);
  });

  it("drops the splits outside the detail window rather than clamping them", () => {
    // The detail timeline passes its own window: 180 s to 240 s.
    expect(splitRules(splits, 180, 240, 600)).toEqual([{ at: 200, label: "10", x: 200 }]);
    expect(splitRules(splits, 0, 100, 600)).toEqual([]);
    // A split exactly on an edge belongs to the window.
    expect(splitRules(splits, 200, 260, 600)[0].x).toBe(0);
    expect(splitRules(splits, 140, 200, 600)[0].x).toBe(600);
  });

  it("draws nothing for an empty window, a zero width, or a broken split", () => {
    expect(splitRules(splits, 200, 200, 600)).toEqual([]);
    expect(splitRules(splits, 0, 600, 0)).toEqual([]);
    expect(splitRules([{ id: "bad", at: Number.NaN, title: "", episode: 4 }], 0, 600, 600)).toEqual([]);
    expect(splitRules([], 0, 600, 600)).toEqual([]);
  });
});

describe("Overview canvas", () => {
  it("exposes an accessible name and does not crash without a 2d context", () => {
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    act(() => root.render(<Overview peaks={[[-1000, 1000], [-2000, 2000]]} duration={600}
      items={[{ id: "c1", kind: "cut", start: 10, end: 12, reason: "pause", enabled: true }]}
      splits={[{ id: "s1", at: 200, title: "Second", episode: 10 }]}
      offset={0} span={60} time={5} disabled={false} onOffset={() => {}} />));
    const canvas = container.querySelector("canvas.editor-overview");
    expect(canvas).not.toBeNull();
    expect(canvas!.getAttribute("aria-label")).toBe("editor.overview");
    expect(canvas!.getAttribute("role")).toBe("img");
  });

  it("moves the window from the pointer x only, ignoring y and the canvas origin", () => {
    const offsets: number[] = [];
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    act(() => root.render(<Overview peaks={[]} duration={600} items={[]} offset={0} span={60} time={0}
      disabled={false} onOffset={value => offsets.push(value)} />));
    const canvas = container.querySelector("canvas.editor-overview") as HTMLCanvasElement;
    canvas.getBoundingClientRect = () => ({ left: 100, top: 40, width: 400, height: 44, right: 500, bottom: 84, x: 100, y: 40, toJSON: () => ({}) });
    const down = (clientX: number, clientY: number) => act(() => {
      const event = new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientX, clientY });
      canvas.dispatchEvent(event);
    });
    // Middle of the strip: 300 s centred in a 60 s window.
    down(300, 60);
    // Same x, different y: the same offset.
    down(300, 999);
    // The rectangle's left edge is subtracted, so x=100 is the start.
    down(100, 60);
    expect(offsets[0]).toBeCloseTo(270, 6);
    expect(offsets[1]).toBeCloseTo(270, 6);
    expect(offsets[2]).toBe(0);
  });

});

describe("canvas tokens", () => {
  it("keeps a token colour's hue when an overlay needs alpha", () => {
    expect(withAlpha("#4C8DFF", 0.14)).toBe("rgba(76, 141, 255, 0.14)");
    expect(withAlpha(" #0F1216 ", 1)).toBe("rgba(15, 18, 22, 1)");
    expect(withAlpha("var(--missing)", 0.5)).toBe("var(--missing)");
  });

  it("falls back to the token values when the document defines nothing", () => {
    const palette = paletteFor(document.createElement("canvas"));
    expect(palette["--surface-bg"]).toBe("#0F1216");
    expect(palette["--semantic-red"]).toBe("#E5484D");
    document.documentElement.style.setProperty("--semantic-red", "#123456");
    expect(paletteFor(document.createElement("canvas"))["--semantic-red"]).toBe("#123456");
    document.documentElement.style.removeProperty("--semantic-red");
  });
});
