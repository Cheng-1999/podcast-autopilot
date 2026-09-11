// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { JoinStrip } from "../src/editor/JoinStrip";
import type { Join, JoinsResponse } from "../src/editor/splicesApi";
import * as splicesApi from "../src/editor/splicesApi";
import type { PlanItem, PlanItemSplice } from "../src/api/types";

vi.mock("../src/i18n", () => ({
  useLocale: () => ({
    locale: "en",
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}[${Object.entries(params).map(([k, v]) => `${k}=${v}`).join(",")}]` : key,
  }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
let container: HTMLDivElement;

const cut: PlanItem = { id: "cut-1", kind: "cut", start: 30, end: 40, reason: "AI: long tangent", enabled: true };
const keep: PlanItem = { id: "keep-1", kind: "keep", start: 0, end: 60, reason: "keep", enabled: true };
const items: PlanItem[] = [keep, cut];

function join(overrides: Partial<Join> = {}): Join {
  return {
    cut_id: "cut-1", kind: "cut", requested: [30, 40], refined: [29.968, 40.018],
    gap_ms: 200, gap_source: "room_tone", crossfade_ms: 25, curve: "qsin", breath: "kept_right",
    rules: ["start snapped -32 ms to zero crossing", "gap 200 ms from room tone"],
    score: null, flags: [],
    ...overrides,
  };
}

function render(props: Partial<Parameters<typeof JoinStrip>[0]> = {}) {
  const onOverride = props.onOverride ?? vi.fn<(splice: PlanItemSplice | null) => void>();
  act(() => {
    root.render(
      <JoinStrip id="ep1" part="part1" revision="rev1" items={items} item={cut} disabled={false} {...props} onOverride={onOverride} />
    );
  });
  return { onOverride };
}

/** Run the debounce out and let the resolved request paint. */
async function settle(ms = 500) {
  await act(async () => { vi.advanceTimersByTime(ms); });
  await act(async () => {});
}

function line(): string {
  return container.querySelector(".join-line")?.textContent ?? "";
}

function field(label: string): HTMLInputElement {
  const match = Array.from(container.querySelectorAll("label")).find(node => node.textContent?.includes(label));
  return match!.querySelector("input") as HTMLInputElement;
}

/** React tracks the last value it wrote, so a plain assignment looks like no
 * change at all. Go through the native setter the way a keystroke does. */
async function type(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  await act(async () => { input.dispatchEvent(new Event("input", { bubbles: true })); });
}

beforeEach(() => {
  vi.useFakeTimers();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("JoinStrip", () => {
  it("renders nothing and asks for no analysis until a cut is selected", async () => {
    const post = vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render({ item: null });
    await settle(2000);
    expect(container.querySelector(".join-strip")).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it("never previews a join for an item that has none", async () => {
    const post = vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render({ item: keep });
    await settle(2000);
    expect(container.querySelector(".join-strip")).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it("debounces the preview by 500 ms and sends the draft with the revision", async () => {
    const post = vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render();
    expect(line()).toBe("editor.join.loading");
    await act(async () => { vi.advanceTimersByTime(499); });
    expect(post).not.toHaveBeenCalled();
    await settle(1);
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toBe("ep1");
    expect(post.mock.calls[0][1]).toBe("part1");
    expect(post.mock.calls[0][2]).toBe("rev1");
    expect(post.mock.calls[0][3]).toEqual(items);
  });

  it("writes one line naming both boundary moves, the gap source and the crossfade", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render();
    await settle();
    expect(line()).toBe(
      "editor.join.strip[start=-32,end=+18,gap=200,source=editor.join.source.room_tone,crossfade=25,curve=qsin]"
    );
    expect(container.querySelector(".join-line")?.getAttribute("title"))
      .toBe("start snapped -32 ms to zero crossing · gap 200 ms from room tone");
    // A line that worked is not an announcement; only the failure is.
    expect(container.querySelector(".join-line")?.getAttribute("role")).toBeNull();
  });

  it("says so when the response carries no join for the selected cut", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join({ cut_id: "another" })] });
    render();
    await settle();
    expect(line()).toBe("editor.join.none");
  });

  it("announces a failed preview and paints it red, never as muted body text", async () => {
    vi.spyOn(splicesApi, "postJoins").mockRejectedValue(new splicesApi.SpliceRequestError("409 Episode is busy", 409));
    render();
    await settle();
    const span = container.querySelector(".join-line") as HTMLElement;
    expect(span.dataset.joinStatus).toBe("failed");
    expect(span.getAttribute("role")).toBe("status");
    // The attribute is only useful if something matches it.
    const css = readFileSync(resolve(process.cwd(), "src/editor/editor.css"), "utf8");
    expect(css).toMatch(/\.join-line\[data-join-status="failed"\]\s*\{[^}]*var\(--semantic-red\)/);
  });

  it("never previews while the editor holds the edit lock, and previews when it clears", async () => {
    const post = vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render({ disabled: true });
    await settle(2000);
    // POST /editor/joins is under the same lock as Save, render and audition:
    // asking now would only earn a 409 that nothing retries.
    expect(post).not.toHaveBeenCalled();
    expect(line()).toBe("editor.join.loading");
    render({ disabled: false });
    await settle();
    expect(post).toHaveBeenCalledTimes(1);
    expect(line()).toContain("editor.join.strip");
  });

  it("reports a failed preview inline and never as an alert", async () => {
    vi.spyOn(splicesApi, "postJoins").mockRejectedValue(new splicesApi.SpliceRequestError("422 removal limit", 422));
    render();
    await settle();
    expect(line()).toBe("editor.join.failed 422 removal limit");
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("cancels the request in flight when the selection moves to another cut", async () => {
    const calls: Array<{ signal?: AbortSignal; resolve: (value: JoinsResponse) => void }> = [];
    vi.spyOn(splicesApi, "postJoins").mockImplementation((_episode, _part, _revision, _items, _render, signal) =>
      new Promise<JoinsResponse>(resolve => { calls.push({ signal, resolve }); }));
    render();
    await settle();
    const other: PlanItem = { id: "cut-2", kind: "cut", start: 50, end: 52, reason: "manual", enabled: true };
    render({ item: other, items: [...items, other] });
    await settle();
    expect(calls).toHaveLength(2);
    expect(calls[0].signal?.aborted).toBe(true);
    // Nothing of the previous cut survives the move, numbers included.
    expect(field("editor.join.gap").value).toBe("");
    // A late answer for the previous cut must never reach the strip.
    await act(async () => { calls[0].resolve({ joins: [join()] }); });
    expect(line()).toBe("editor.join.loading");
    await act(async () => { calls[1].resolve({ joins: [join({ cut_id: "cut-2", requested: [50, 52], refined: [50, 52], gap_ms: 90, gap_source: "natural", crossfade_ms: 5, curve: "tri", rules: [] })] }); });
    expect(line()).toBe("editor.join.strip[start=0,end=0,gap=90,source=editor.join.source.natural,crossfade=5,curve=tri]");
  });

  it("shows the engine's own gap and crossfade until a value is overridden", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render();
    await settle();
    expect(field("editor.join.gap").value).toBe("200");
    expect(field("editor.join.crossfade").value).toBe("25");
    expect((field("editor.join.snap") as HTMLInputElement).checked).toBe(true);
  });

  it("writes gap and crossfade overrides onto the item", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    const { onOverride } = render();
    await settle();
    await type(field("editor.join.gap"), "320");
    expect(onOverride).toHaveBeenCalledWith({ gap_ms: 320 });

    await type(field("editor.join.crossfade"), "12");
    expect(onOverride).toHaveBeenLastCalledWith({ crossfade_ms: 12 });
  });

  it("keeps existing overrides when another field is written", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    const pinned: PlanItem = { ...cut, splice: { gap_ms: 320 } };
    const { onOverride } = render({ item: pinned, items: [keep, pinned] });
    await settle();
    expect(field("editor.join.gap").value).toBe("320");
    const snap = field("editor.join.snap");
    await act(async () => { snap.click(); });
    expect(onOverride).toHaveBeenCalledWith({ gap_ms: 320, snap: false });
  });

  it("clears the override object when the last override is removed", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    const pinned: PlanItem = { ...cut, splice: { snap: false } };
    const { onOverride } = render({ item: pinned, items: [keep, pinned] });
    await settle();
    const snap = field("editor.join.snap");
    expect(snap.checked).toBe(false);
    await act(async () => { snap.click(); });
    expect(onOverride).toHaveBeenCalledWith(null);
  });

  it("clears one numeric override when its field is emptied", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    const pinned: PlanItem = { ...cut, splice: { gap_ms: 320, crossfade_ms: 12 } };
    const { onOverride } = render({ item: pinned, items: [keep, pinned] });
    await settle();
    await type(field("editor.join.gap"), "");
    expect(onOverride).toHaveBeenCalledWith({ crossfade_ms: 12 });
  });

  it("keeps the gap and crossfade on screen while the next preview is in flight", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render();
    await settle();
    expect(field("editor.join.gap").value).toBe("200");
    // An edit somewhere else in the plan re-arms the preview for the same cut.
    const elsewhere: PlanItem = { id: "keep-2", kind: "keep", start: 70, end: 80, reason: "keep", enabled: true };
    render({ items: [...items, elsewhere] });
    await act(async () => { vi.advanceTimersByTime(200); });
    expect(line()).toBe("editor.join.loading");
    expect(field("editor.join.gap").value).toBe("200");
    expect(field("editor.join.crossfade").value).toBe("25");
  });

  it("clamps a typed override to the range the server audit accepts", async () => {
    vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    const { onOverride } = render();
    await settle();
    await type(field("editor.join.gap"), "9999");
    expect(onOverride).toHaveBeenLastCalledWith({ gap_ms: 2000 });
    await type(field("editor.join.crossfade"), "-50");
    expect(onOverride).toHaveBeenLastCalledWith({ crossfade_ms: 0 });
  });

  it("re-previews after the draft changes, once per pause", async () => {
    const post = vi.spyOn(splicesApi, "postJoins").mockResolvedValue({ joins: [join()] });
    render();
    await settle();
    expect(post).toHaveBeenCalledTimes(1);
    const edited: PlanItem = { ...cut, splice: { gap_ms: 320 } };
    render({ item: edited, items: [keep, edited] });
    await act(async () => { vi.advanceTimersByTime(200); });
    const again: PlanItem = { ...cut, splice: { gap_ms: 330 } };
    render({ item: again, items: [keep, again] });
    await settle();
    expect(post).toHaveBeenCalledTimes(2);
    expect((post.mock.calls[1][3] as PlanItem[])[1].splice).toEqual({ gap_ms: 330 });
  });
});
