// @vitest-environment jsdom
import { act, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PlanItem, TranscriptSegment } from "../src/api/types";
import { EditorTranscript, flattenUnits, markFor, rangeBetween, segmentUnits } from "../src/editor/EditorTranscript";

vi.mock("../src/i18n", () => ({
  useLocale: () => ({ locale: "en", t: (key: string) => key }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
let container: HTMLDivElement;

const segments: TranscriptSegment[] = [
  {
    id: 1, start: 0, end: 3, text: "we should keep this",
    words: [
      { word: "we", start: 0, end: 0.5, probability: 0.9 },
      { word: "should", start: 0.5, end: 1.1, probability: 0.9 },
      { word: "keep", start: 1.1, end: 1.8, probability: 0.9 },
      { word: "this", start: 1.8, end: 3, probability: 0.9 },
    ],
  },
  { id: 2, start: 3, end: 6, text: "um the second line", words: [{ word: "um", start: 3, end: 3.4, probability: 0.4 }, { word: "the", start: 3.4, end: 3.8, probability: 0.9 }, { word: "second", start: 3.8, end: 4.6, probability: 0.9 }, { word: "line", start: 4.6, end: 6, probability: 0.9 }] },
];

const items: PlanItem[] = [
  { id: "cut-1", kind: "cut", start: 0.4, end: 1.2, reason: "manual", enabled: true },
  { id: "filler-1", kind: "filler", start: 3, end: 3.4, reason: "filler:um p=0.91", enabled: false },
  { id: "protect-1", kind: "protect", start: 4.5, end: 6, reason: "Protected audio", enabled: true },
];

function render(node: ReactElement) {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root.render(node));
}

function words() {
  return [...container.querySelectorAll<HTMLSpanElement>("[data-unit]")];
}

function fire(element: Element, type: string, init: MouseEventInit = {}) {
  act(() => { element.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, ...init })); });
}

function key(element: Element, name: string, init: KeyboardEventInit = {}) {
  act(() => { element.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true, ...init })); });
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
});

describe("transcript units", () => {
  it("falls back to one unit per segment when the transcript has no word timings", () => {
    expect(segmentUnits({ id: 9, start: 2, end: 8, text: "no timings here" })).toEqual([
      { segmentId: 9, text: "no timings here", start: 2, end: 8 },
    ]);
    expect(segmentUnits({ id: 9, start: 2, end: 8, text: "bad", words: [{ word: "bad", start: 5, end: 5, probability: 1 }] })).toHaveLength(1);
    expect(flattenUnits(segments).map(unit => unit.index)).toEqual([0, 1, 2, 3, 4, 5, 6, 7]);
  });

  it("marks words by the edit that covers them, enabled cuts first", () => {
    expect(markFor(0, 0.5, items)).toEqual({ className: "tx-cut", itemId: "cut-1" });
    expect(markFor(1.8, 3, items)).toEqual({ className: "", itemId: null });
    expect(markFor(3, 3.4, items)).toEqual({ className: "tx-proposal", itemId: "filler-1" });
    expect(markFor(4.6, 6, items)).toEqual({ className: "tx-protect", itemId: "protect-1" });
    // A disabled cut is only a proposal; enabling it turns the words red.
    const disabled = items.map(item => item.id === "cut-1" ? { ...item, enabled: false } : item);
    expect(markFor(0, 0.5, disabled)).toEqual({ className: "tx-proposal", itemId: "cut-1" });
  });

  it("spans a selection between two units in either drag direction", () => {
    const units = flattenUnits(segments);
    expect(rangeBetween(units, 1, 5)).toEqual({ start: 0.5, end: 3.8 });
    expect(rangeBetween(units, 5, 1)).toEqual({ start: 0.5, end: 3.8 });
    expect(rangeBetween(units, 2, 2)).toEqual({ start: 1.1, end: 1.8 });
    expect(rangeBetween(units, 2, 99)).toBeNull();
  });
});

describe("EditorTranscript", () => {
  it("renders word spans with the edit classes and highlights the active word", () => {
    render(<EditorTranscript segments={segments} items={items} currentTime={1.3} disabled={false}
      onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    const spans = words();
    expect(spans).toHaveLength(8);
    expect(spans[0].className).toContain("tx-cut");
    expect(spans[3].className).toBe("tx-word");
    expect(spans[4].className).toContain("tx-proposal");
    expect(spans[7].className).toContain("tx-protect");
    expect(spans[2].className).toContain("tx-active");
  });

  it("seeks, selects the word range and reports the marked item on click", () => {
    const seek = vi.fn(), select = vi.fn(), selectItem = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={select} onSelectItem={selectItem} />);
    fire(words()[0], "pointerdown");
    expect(seek).toHaveBeenCalledWith(0);
    expect(select).toHaveBeenLastCalledWith({ start: 0, end: 0.5 });
    expect(selectItem).toHaveBeenCalledWith("cut-1");
    // An unmarked word releases the inspector instead of leaving it pinned.
    fire(words()[3], "pointerdown");
    expect(selectItem).toHaveBeenLastCalledWith(null);
  });

  it("keeps the global word index while a search filters the transcript", () => {
    const seek = vi.fn(), select = vi.fn(), selectItem = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={select} onSelectItem={selectItem} />);
    const search = container.querySelector("input")!;
    act(() => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(search, "second");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const visible = words();
    expect(visible).toHaveLength(4);
    // The first visible word is unit 4 ("um"), not unit 0: its time and its
    // mark both come from the second segment.
    fire(visible[0], "pointerdown");
    expect(select).toHaveBeenLastCalledWith({ start: 3, end: 3.4 });
    expect(selectItem).toHaveBeenLastCalledWith("filler-1");
    expect(visible[0].className).toContain("tx-proposal");
    fire(visible[2], "pointerdown");
    expect(select).toHaveBeenLastCalledWith({ start: 3.8, end: 4.6 });
    expect(seek).toHaveBeenLastCalledWith(3.8);
  });

  it("selects and extends word ranges from the keyboard", () => {
    const seek = vi.fn(), select = vi.fn(), selectItem = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={select} onSelectItem={selectItem} />);
    const spans = words();
    expect(spans[0].getAttribute("tabindex")).toBe("0");
    expect(spans[0].getAttribute("role")).toBe("button");
    key(spans[1], "Enter");
    expect(select).toHaveBeenLastCalledWith({ start: 0.5, end: 1.1 });
    expect(seek).toHaveBeenLastCalledWith(0.5);
    key(spans[5], "Enter", { shiftKey: true });
    expect(select).toHaveBeenLastCalledWith({ start: 0.5, end: 3.8 });
    key(spans[3], " ");
    expect(select).toHaveBeenLastCalledWith({ start: 1.8, end: 3 });
  });

  it("selects from the first to the last dragged word across segments", () => {
    const select = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={() => {}} onSelect={select} onSelectItem={() => {}} />);
    fire(words()[1], "pointerdown");
    fire(words()[5], "pointermove");
    expect(select).toHaveBeenLastCalledWith({ start: 0.5, end: 3.8 });
    act(() => { window.dispatchEvent(new MouseEvent("pointerup", { bubbles: true })); });
    fire(words()[7], "pointermove");
    expect(select).toHaveBeenLastCalledWith({ start: 0.5, end: 3.8 });
    // Shift extends from the anchor without moving the playhead again.
    fire(words()[6], "pointerdown", { shiftKey: true });
    expect(select).toHaveBeenLastCalledWith({ start: 0.5, end: 4.6 });
  });

  it("filters segments by the search box and ignores pointer input while disabled", () => {
    const select = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={true}
      onSeek={() => {}} onSelect={select} onSelectItem={() => {}} />);
    fire(words()[0], "pointerdown");
    expect(select).not.toHaveBeenCalled();
    const search = container.querySelector("input")!;
    act(() => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(search, "second");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(container.querySelectorAll(".tx-seg")).toHaveLength(1);
    expect(words()).toHaveLength(4);
  });
});
