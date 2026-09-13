// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EpisodesPanel } from "../src/editor/EpisodesPanel";
import type { PlanItem, SplitPoint } from "../src/api/types";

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

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

const keep: PlanItem = { id: "keep", kind: "keep", start: 0, end: 3600, reason: "", enabled: true };
const splits: SplitPoint[] = [{ id: "split-1", at: 1800, title: "EP10 Careers", episode: 10 }];

function renderPanel(props: Partial<Parameters<typeof EpisodesPanel>[0]> = {}) {
  // Always a spy: the panel's two callbacks are what every case reads.
  const onChange = vi.fn();
  const onSeek = vi.fn();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root.render(<EpisodesPanel
      splits={splits} items={[keep]} duration={3600} time={900}
      baseEpisode={9} baseTitle="The whole recording" disabled={false}
      {...props} onChange={onChange} onSeek={onSeek} />);
  });
  return { onChange, onSeek };
}

const rows = () => Array.from(container.querySelectorAll(".episode-row"));
const field = (row: Element, label: string) => row.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
const button = (row: Element, text: string) =>
  Array.from(row.querySelectorAll("button")).find(node => node.textContent === text);

/** Type into a controlled field the way a person does: React tracks the last
 * value it wrote, so the native setter has to be used for the event to land. */
function type(input: HTMLInputElement, value: string) {
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("EpisodesPanel", () => {
  it("derives one row per episode, the first owned by the manifest", () => {
    renderPanel();
    expect(rows()).toHaveLength(2);
    expect(container.querySelector(".episodes-head .mono")?.textContent).toBe("editor.episodes.count[count=2]");
    // The manifest's episode is a label, not a field, and cannot be removed.
    const [first, second] = rows();
    expect(first.getAttribute("data-episode")).toBe("9");
    expect(first.querySelector(".episode-title")?.textContent).toBe("The whole recording");
    expect(field(first, "editor.episodes.number")).toBeNull();
    expect(button(first, "editor.episodes.remove")).toBeUndefined();
    expect(first.querySelector(".episode-source")?.textContent).toBe("editor.episodes.first");
    // The split's row carries its own range, edited length and controls.
    expect(second.getAttribute("data-split")).toBe("split-1");
    expect(field(second, "editor.episodes.number")!.value).toBe("10");
    expect(field(second, "editor.episodes.titleLabel")!.value).toBe("EP10 Careers");
    expect(second.querySelector(".editor-range")?.textContent).toBe("30:00.0 / 60:00.0");
    expect(second.querySelector(".episode-edited")?.textContent).toBe("30:00.0");
  });

  it("adds a split at the playhead with the next episode number and an empty title", () => {
    const { onChange } = renderPanel();
    act(() => { (container.querySelector(".episodes-head button") as HTMLButtonElement).click(); });
    expect(onChange).toHaveBeenCalledTimes(1);
    const next = onChange.mock.calls[0][0] as SplitPoint[];
    // Inserted in source order, numbered one past the highest episode so far.
    expect(next.map(split => [split.at, split.episode, split.title])).toEqual([[900, 11, ""], [1800, 10, "EP10 Careers"]]);
  });

  it("says why a split was refused and leaves the draft alone", () => {
    const { onChange } = renderPanel({ time: 1810 });
    act(() => { (container.querySelector(".episodes-head button") as HTMLButtonElement).click(); });
    expect(onChange).not.toHaveBeenCalled();
    expect(container.querySelector("[role=alert]")?.textContent).toBe("editor.split.splitSpacing[item=]");
  });

  it("names the plan item a split collided with", () => {
    const cut: PlanItem = { id: "cut-7", kind: "cut", start: 880, end: 920, reason: "manual", enabled: true };
    const { onChange } = renderPanel({ items: [keep, cut] });
    act(() => { (container.querySelector(".episodes-head button") as HTMLButtonElement).click(); });
    expect(onChange).not.toHaveBeenCalled();
    expect(container.querySelector("[role=alert]")?.textContent).toBe("editor.split.splitInsideCut[item=cut-7]");
  });

  it("commits an inline title once, when the field is left", () => {
    const { onChange } = renderPanel();
    const input = field(rows()[1], "editor.episodes.titleLabel")!;
    // Typing is local: twelve keystrokes must not leave twelve undo steps.
    type(input, "EP10 Banking");
    expect(onChange).not.toHaveBeenCalled();
    act(() => { input.dispatchEvent(new FocusEvent("focusout", { bubbles: true })); });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect((onChange.mock.calls[0][0] as SplitPoint[])[0].title).toBe("EP10 Banking");
  });

  it("commits an inline episode number on Enter and ignores an unchanged one", () => {
    const { onChange } = renderPanel();
    const input = field(rows()[1], "editor.episodes.number")!;
    type(input, "12");
    act(() => { input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    expect((onChange.mock.calls[0][0] as SplitPoint[])[0].episode).toBe(12);
    // Typing the number it already has commits nothing.
    type(input, "10");
    act(() => { input.dispatchEvent(new FocusEvent("focusout", { bubbles: true })); });
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("removes a split and seeks to an episode without changing the draft", () => {
    const { onChange, onSeek } = renderPanel();
    act(() => { (rows()[1].querySelector(".editor-range") as HTMLButtonElement).click(); });
    expect(onSeek).toHaveBeenCalledWith(1800);
    expect(onChange).not.toHaveBeenCalled();
    act(() => { button(rows()[1], "editor.episodes.remove")!.click(); });
    expect(onChange).toHaveBeenCalledWith([]);
  });

  it("refuses an episode number another episode already carries", () => {
    // Two episodes numbered 10 both assemble to out/<ep>/ep10/ep10.mp3 and one
    // silently overwrites the other; the plan audit only rejects negatives, so
    // the refusal has to live where the number is typed.
    const two: SplitPoint[] = [...splits, { id: "split-2", at: 2700, title: "EP11 Banking", episode: 11 }];
    const { onChange } = renderPanel({ splits: two });
    const input = field(rows()[2], "editor.episodes.number")!;
    type(input, "10");
    act(() => { input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    expect(onChange).not.toHaveBeenCalled();
    expect(container.querySelector("[role=alert]")?.textContent).toBe("editor.episodes.duplicate[episode=10]");
    // The manifest's own episode is taken too.
    type(input, "9");
    act(() => { input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    expect(onChange).not.toHaveBeenCalled();
    expect(container.querySelector("[role=alert]")?.textContent).toBe("editor.episodes.duplicate[episode=9]");
    // A free number still commits.
    type(input, "12");
    act(() => { input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    expect((onChange.mock.calls[0][0] as SplitPoint[])[1].episode).toBe(12);
  });

  it("shows the resolved number for a split the plan left unnumbered", () => {
    // What `podcast_autopilot splits --at 33:00 --title X` writes: no episode
    // key at all. The field must read 10, not "undefined", and the next split
    // must be 11, not NaN.
    const { onChange } = renderPanel({ splits: [{ id: "split-1", at: 1800, title: "EP10 Careers" } as SplitPoint] });
    expect(field(rows()[1], "editor.episodes.number")!.value).toBe("10");
    act(() => { (container.querySelector(".episodes-head button") as HTMLButtonElement).click(); });
    const next = onChange.mock.calls[0][0] as SplitPoint[];
    expect(next.map(split => [split.at, split.episode])).toEqual([[900, 11], [1800, undefined]]);
  });

  it("disables every control while the editor is busy", () => {
    renderPanel({ disabled: true });
    expect(Array.from(container.querySelectorAll("button, input")).every(node => (node as HTMLButtonElement).disabled)).toBe(true);
  });
});
