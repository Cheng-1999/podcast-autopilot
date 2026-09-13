// @vitest-environment jsdom
import { act, type ReactElement } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { PlanItem, TranscriptSegment } from "../src/api/types";
import { EditorTranscript, coversUnit, findHits, flattenUnits, hitAfter, hitIndexByUnit, keepMarks, markFor, rangeBetween, segmentUnits, splitBoundaries, structureBoundaries } from "../src/editor/EditorTranscript";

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
  { id: "cut-1", kind: "cut", start: 0.2, end: 1.2, reason: "manual", enabled: true },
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

function search() {
  return container.querySelector<HTMLInputElement>(".tx-head input")!;
}

/** Type into the search box the way React reads it: the native value setter,
 * then the input event its onChange listens for. */
function type(value: string) {
  const box = search();
  act(() => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(box, value);
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });
  return box;
}

function counter() {
  return container.querySelector(".tx-count")!.textContent;
}

function navButton(label: string) {
  return container.querySelector<HTMLButtonElement>(`.tx-step[aria-label="${label}"]`)!;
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

  it("marks a muted span grey rather than cut: the words keep their time", () => {
    const muted = items.map(item => item.id === "cut-1" ? { ...item, mode: "mute" as const } : item);
    expect(markFor(0, 0.5, muted)).toEqual({ className: "tx-mute", itemId: "cut-1" });
    // Mode only matters once the removal is enabled.
    const proposed = muted.map(item => item.id === "cut-1" ? { ...item, enabled: false } : item);
    expect(markFor(0, 0.5, proposed)).toEqual({ className: "tx-proposal", itemId: "cut-1" });
  });

  it("paints words red when a cut and a mute both cover them", () => {
    // Order in the plan must not decide this: audio a cut removes is gone,
    // whatever a mute listed before it says about the same words.
    const muteFirst: PlanItem[] = [
      { id: "mute-1", kind: "filler", start: 0, end: 0.5, reason: "filler:um p=0.91", enabled: true, mode: "mute" },
      ...items,
    ];
    expect(markFor(0, 0.5, muteFirst)).toEqual({ className: "tx-cut", itemId: "cut-1" });
    // With no cut over them the same words stay grey.
    expect(markFor(0, 0.5, muteFirst.filter(item => item.id !== "cut-1"))).toEqual({ className: "tx-mute", itemId: "mute-1" });
  });

  it("renders .tx-mute on the muted words of the transcript", () => {
    const muted = items.map(item => item.id === "cut-1" ? { ...item, mode: "mute" as const } : item);
    render(<EditorTranscript segments={segments} items={muted} currentTime={0} disabled={false}
      onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    expect(container.querySelectorAll(".tx-mute")).toHaveLength(2);
    expect(container.querySelectorAll(".tx-cut")).toHaveLength(0);
  });

  it("spans a selection between two units in either drag direction", () => {
    const units = flattenUnits(segments);
    expect(rangeBetween(units, 1, 5)).toEqual({ start: 0.5, end: 3.8 });
    expect(rangeBetween(units, 5, 1)).toEqual({ start: 0.5, end: 3.8 });
    expect(rangeBetween(units, 2, 2)).toEqual({ start: 1.1, end: 1.8 });
    expect(rangeBetween(units, 2, 99)).toBeNull();
  });
});

describe("editorial marks in the transcript", () => {
  it("opens a keep run on its first word and marks the rest of it", () => {
    const units = flattenUnits(segments);
    expect(keepMarks(units, [{ start: 1.1, end: 3 }])).toEqual([
      "", "", "tx-keep tx-keep-open", "tx-keep", "", "", "", "",
    ]);
    // Two runs each open again; a mark covering less than half a word is none.
    expect(keepMarks(units, [{ start: 0, end: 0.5 }, { start: 3.8, end: 6 }])).toEqual([
      "tx-keep tx-keep-open", "", "", "", "", "", "tx-keep tx-keep-open", "tx-keep",
    ]);
    expect(keepMarks(units, [{ start: 0, end: 0.2 }])).toEqual(["", "", "", "", "", "", "", ""]);
  });

  it("draws keep marks beside the edit marks, never instead of them", () => {
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      keeps={[{ start: 0, end: 1.2 }]} onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    const spans = words();
    expect(spans[0].className).toContain("tx-cut");
    expect(spans[0].className).toContain("tx-keep-open");
    expect(spans[1].className).toContain("tx-keep");
    expect(spans[1].className).not.toContain("tx-keep-open");
    expect(spans[4].className).not.toContain("tx-keep");
  });

  it("puts each structure boundary above the segment it starts, and drops one past the end", () => {
    expect([...structureBoundaries(segments, [{ start: 3.2, title: "Second half" }]).entries()])
      .toEqual([[2, [{ start: 3.2, title: "Second half" }]]]);
    expect(structureBoundaries(segments, [{ start: 99, title: "After the end" }]).size).toBe(0);
    // Two boundaries inside one segment stay in time order above it.
    expect(structureBoundaries(segments, [{ start: 5, title: "B" }, { start: 3.1, title: "A" }]).get(2))
      .toEqual([{ start: 3.1, title: "A" }, { start: 5, title: "B" }]);
  });

  it("renders a structure boundary as a titled rule before the words", () => {
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      structure={[{ start: 0, title: "Intro" }, { start: 3.2, title: "Careers" }]}
      onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    const rules = [...container.querySelectorAll(".tx-structure")];
    expect(rules.map(rule => rule.textContent)).toEqual(["Intro", "Careers"]);
    expect(rules[1].nextElementSibling?.className).toBe("tx-seg");
    // A rule is a label, not a control: nothing in it is clickable.
    expect(rules[1].querySelector("button")).toBeNull();
    expect(words()).toHaveLength(8);
  });

  it("groups an episode split above the segment it starts, like a structure rule", () => {
    const split = { id: "split-1", at: 3.2, title: "EP10 Careers", episode: 10 };
    expect([...splitBoundaries(segments, [split]).entries()]).toEqual([[2, [split]]]);
    expect(splitBoundaries(segments, [{ ...split, at: 99 }]).size).toBe(0);
  });

  it("renders an episode split as a numbered rule of its own", () => {
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      structure={[{ start: 3.2, title: "Careers" }]}
      splits={[{ id: "split-1", at: 3.2, title: "EP10 Careers", episode: 10 }]}
      onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    const split = container.querySelector(".tx-split")!;
    expect(split).not.toBeNull();
    // The number is what tells the two rules apart at a glance.
    expect(split.querySelector(".tx-split-number")?.textContent).toBe("10");
    expect(split.textContent).toBe("10EP10 Careers");
    expect(split.getAttribute("data-episode")).toBe("10");
    // It reuses the structure rule's layout and sits above it.
    expect(split.className).toBe("tx-structure tx-split");
    expect(split.nextElementSibling?.className).toBe("tx-structure");
    expect(container.querySelectorAll(".tx-split")).toHaveLength(1);
    expect(words()).toHaveLength(8);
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

  it("keeps the whole transcript on screen while a search marks its hits", () => {
    const seek = vi.fn(), select = vi.fn(), selectItem = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={select} onSelectItem={selectItem} />);
    type("th");
    // Nothing is hidden: every word of both segments is still printed, and the
    // two hits ("this", "the") are the only decorated ones.
    expect(words()).toHaveLength(8);
    expect([...container.querySelectorAll(".tx-seg")].map(line =>
      [...line.querySelectorAll(".tx-word")].map(word => word.textContent).join(""),
    )).toEqual(segments.map(segment => segmentUnits(segment).map(unit => unit.text).join("")));
    expect(container.querySelectorAll(".tx-hit")).toHaveLength(2);
    expect([...container.querySelectorAll(".tx-hit")].map(word => word.textContent)).toEqual(["this", "the"]);
    expect(container.querySelectorAll(".tx-hit-current")).toHaveLength(1);
    expect(container.querySelector(".tx-hit-current")!.textContent).toBe("this");
    // Words keep their own index and mark: unit 4 is still the filler proposal.
    expect(words()[4].className).toContain("tx-proposal");
  });

  it("counts the hits and walks them with the buttons, wrapping at the ends", () => {
    const seek = vi.fn(), select = vi.fn(), selectItem = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={select} onSelectItem={selectItem} />);
    expect(counter()).toBe("0 / 0");
    type("th");
    expect(counter()).toBe("1 / 2");
    // A fresh query jumps to its first hit: playhead, selection and inspector
    // all move to the words it covers.
    expect(seek).toHaveBeenLastCalledWith(1.8);
    expect(select).toHaveBeenLastCalledWith({ start: 1.8, end: 3 });
    expect(selectItem).toHaveBeenLastCalledWith(null);
    act(() => { navButton("transcript.next").click(); });
    expect(counter()).toBe("2 / 2");
    expect(seek).toHaveBeenLastCalledWith(3.4);
    expect(select).toHaveBeenLastCalledWith({ start: 3.4, end: 3.8 });
    expect(container.querySelector(".tx-hit-current")!.textContent).toBe("the");
    act(() => { navButton("transcript.next").click(); });
    expect(counter()).toBe("1 / 2");
    expect(seek).toHaveBeenLastCalledWith(1.8);
    act(() => { navButton("transcript.previous").click(); });
    expect(counter()).toBe("2 / 2");
    expect(seek).toHaveBeenLastCalledWith(3.4);
  });

  it("walks the hits from the keyboard: Enter forward, Shift+Enter back", () => {
    const seek = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={() => {}} onSelectItem={() => {}} />);
    const box = type("th");
    expect(counter()).toBe("1 / 2");
    key(box, "Enter");
    expect(counter()).toBe("2 / 2");
    expect(seek).toHaveBeenLastCalledWith(3.4);
    key(box, "Enter", { shiftKey: true });
    expect(counter()).toBe("1 / 2");
    expect(seek).toHaveBeenLastCalledWith(1.8);
    // Shift+Enter at the first hit wraps back to the last one.
    key(box, "Enter", { shiftKey: true });
    expect(counter()).toBe("2 / 2");
  });

  it("starts a new query at the first hit after the playhead", () => {
    const seek = vi.fn();
    // The playhead sits at 2 s, past "this" (1.8) and before "the" (3.4).
    render(<EditorTranscript segments={segments} items={items} currentTime={2} disabled={false}
      onSeek={seek} onSelect={() => {}} onSelectItem={() => {}} />);
    type("th");
    expect(counter()).toBe("2 / 2");
    expect(seek).toHaveBeenLastCalledWith(3.4);
    expect(hitAfter(findHits(segments, "th"), 2)).toBe(1);
    // Every hit behind the playhead wraps to the first one.
    expect(hitAfter(findHits(segments, "th"), 59)).toBe(0);
    expect(hitAfter([], 0)).toBe(0);
  });

  it("disables the navigation when nothing matches, and Escape clears the query", () => {
    const seek = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={false}
      onSeek={seek} onSelect={() => {}} onSelectItem={() => {}} />);
    const box = type("nothing here matches");
    expect(counter()).toBe("0 / 0");
    expect(navButton("transcript.next").disabled).toBe(true);
    expect(navButton("transcript.previous").disabled).toBe(true);
    expect(container.querySelectorAll(".tx-hit")).toHaveLength(0);
    // A dead query moves nothing, and Enter on it is a no-op.
    key(box, "Enter");
    expect(seek).not.toHaveBeenCalled();
    expect(words()).toHaveLength(8);
    key(box, "Escape");
    expect(search().value).toBe("");
    expect(counter()).toBe("0 / 0");
    expect(container.querySelectorAll(".tx-hit")).toHaveLength(0);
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

  it("ignores pointer input while disabled, and still searches the words", () => {
    const select = vi.fn();
    render(<EditorTranscript segments={segments} items={items} currentTime={0} disabled={true}
      onSeek={() => {}} onSelect={select} onSelectItem={() => {}} />);
    fire(words()[0], "pointerdown");
    expect(select).toHaveBeenCalledTimes(0);
    type("second");
    // Reading is never disabled: both lines stay, and the one hit is marked.
    expect(container.querySelectorAll(".tx-seg")).toHaveLength(2);
    expect(words()).toHaveLength(8);
    expect(counter()).toBe("1 / 1");
    expect(container.querySelector(".tx-hit-current")!.textContent).toBe("second");
  });
});

// Real transcripts, word for word: Chinese has no separators at all and Whisper
// keeps the English separator inside the token (" care" + "er" = " career").
const chinese: TranscriptSegment = {
  id: 7, start: 1.23, end: 3.3, text: "大家好,今天我們聊業績。",
  words: [
    { word: "大家", start: 1.23, end: 1.5, probability: 0.9 },
    { word: "好", start: 1.5, end: 1.79, probability: 0.9 },
    { word: ",", start: 1.79, end: 1.9, probability: 0.9 },
    { word: "今天", start: 1.9, end: 2.2, probability: 0.9 },
    { word: "我們", start: 2.2, end: 2.5, probability: 0.9 },
    { word: "聊", start: 2.5, end: 2.7, probability: 0.9 },
    { word: "業績", start: 2.7, end: 3.1, probability: 0.9 },
    { word: "。", start: 3.1, end: 3.3, probability: 0.9 },
  ],
};
const english: TranscriptSegment = {
  id: 8, start: 0, end: 2.4, text: "Sales is a career worth learning.",
  words: [
    { word: "Sales", start: 0, end: 0.5, probability: 0.9 },
    { word: " is", start: 0.5, end: 0.8, probability: 0.9 },
    { word: " a", start: 0.8, end: 0.9, probability: 0.9 },
    { word: " care", start: 0.9, end: 1.2, probability: 0.9 },
    { word: "er", start: 1.2, end: 1.4, probability: 0.9 },
    { word: " worth", start: 1.4, end: 1.8, probability: 0.9 },
    { word: " learning.", start: 1.8, end: 2.4, probability: 0.9 },
  ],
};

describe("transcript search hits", () => {
  it("finds every occurrence in time order, across word tokens and without spaces", () => {
    // Whisper splits " career" into " care" + "er": the needle is matched
    // against the segment text, so the hit still covers both tokens.
    expect(findHits([english], "career")).toEqual([{ units: [3, 4], start: 0.9, end: 1.4 }]);
    // Case insensitive, and Chinese matches as a plain substring.
    expect(findHits([english], "SALES")).toEqual([{ units: [0], start: 0, end: 0.5 }]);
    expect(findHits([chinese], "\u4eca\u5929\u6211\u5011")).toEqual([{ units: [3, 4], start: 1.9, end: 2.5 }]);
    expect(findHits([chinese, english], "e")).toEqual([
      { units: [8], start: 0, end: 0.5 }, { units: [11], start: 0.9, end: 1.2 },
      { units: [12], start: 1.2, end: 1.4 }, { units: [14], start: 1.8, end: 2.4 },
    ]);
    expect(findHits([english], "")).toEqual([]);
    expect(findHits([english], "   ")).toEqual([]);
    expect(findHits([english], "nothing")).toEqual([]);
  });

  it("matches a whole segment when the transcript carries no word timings", () => {
    const plain = { id: 3, start: 2, end: 8, text: "no timings here" };
    expect(findHits([plain], "timings")).toEqual([{ units: [0], start: 2, end: 8 }]);
    expect(hitIndexByUnit(findHits([chinese, english], "e"))).toEqual(new Map([[8, 0], [11, 1], [12, 2], [14, 3]]));
  });
});

describe("transcript text and edit coverage", () => {
  it("prints every word exactly as transcribed, adding no separators of its own", () => {
    for (const segment of [chinese, english])
      expect(segmentUnits(segment).map(unit => unit.text).join("")).toBe(segment.text);
    render(<EditorTranscript segments={[chinese, english]} items={[]} currentTime={0} disabled={false}
      onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    expect([...container.querySelectorAll(".tx-seg")].map(line =>
      [...line.querySelectorAll(".tx-word")].map(word => word.textContent).join(""),
    )).toEqual([chinese.text, english.text]);
    // A search navigates, it never filters: with a query live the lines still
    // read back word for word.
    type("career");
    expect(counter()).toBe("1 / 1");
    expect([...container.querySelectorAll(".tx-seg")].map(line =>
      [...line.querySelectorAll(".tx-word")].map(word => word.textContent).join(""),
    )).toEqual([chinese.text, english.text]);
  });

  it("leaves the words alone for a pause cut, which only shortens silence", () => {
    // Whisper starts the first word 0.3 s before the audible onset, so the
    // leading silence cut overlaps it entirely without removing any speech.
    const pause: PlanItem[] = [{ id: "pause-1", kind: "cut", start: 0.3, end: 1.6, reason: "pause 1.30s -> 0.30s", enabled: true }];
    expect(markFor(1.23, 1.5, pause)).toEqual({ className: "", itemId: null });
    render(<EditorTranscript segments={[chinese]} items={pause} currentTime={0} disabled={false}
      onSeek={() => {}} onSelect={() => {}} onSelectItem={() => {}} />);
    expect(container.querySelectorAll(".tx-cut")).toHaveLength(0);
    expect(container.querySelectorAll(".tx-word")).toHaveLength(8);
  });

  it("marks a word only when the edit covers at least half of it", () => {
    const item = (start: number, end: number, kind: string, enabled = true): PlanItem[] =>
      [{ id: "x", kind, start, end, reason: kind === "protect" ? "Protected audio" : "manual", enabled }];
    expect(markFor(10, 11, item(10, 10.4, "cut"))).toEqual({ className: "", itemId: null });
    expect(markFor(10, 11, item(10, 10.6, "cut"))).toEqual({ className: "tx-cut", itemId: "x" });
    // 30% at the tail is still the same word being mostly kept.
    expect(markFor(10, 11, item(10.7, 12, "cut"))).toEqual({ className: "", itemId: null });
    expect(markFor(10, 11, item(10, 10.4, "protect"))).toEqual({ className: "", itemId: null });
    expect(markFor(10, 11, item(10, 10.6, "protect"))).toEqual({ className: "tx-protect", itemId: "x" });
    expect(markFor(10, 11, item(10, 10.4, "filler", false))).toEqual({ className: "", itemId: null });
    expect(markFor(10, 11, item(10, 10.6, "filler", false))).toEqual({ className: "tx-proposal", itemId: "x" });
    expect(coversUnit(item(10, 10.5, "cut")[0], 10, 11)).toBe(true);
    expect(coversUnit(item(9, 10, "cut")[0], 10, 11)).toBe(false);
  });
});
