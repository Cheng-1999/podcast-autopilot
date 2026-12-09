// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ReviewQueue } from "../src/editor/ReviewQueue";
import type { AutopilotRecord, AutopilotRunResult } from "../src/editor/autopilotApi";
import * as autopilotApi from "../src/editor/autopilotApi";
import type { Join } from "../src/editor/splicesApi";
import * as splicesApi from "../src/editor/splicesApi";
import * as editorialApi from "../src/editor/editorialApi";
import * as client from "../src/api/client";
import type { PlanItem } from "../src/api/types";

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

const items: PlanItem[] = [
  { id: "filler-1", kind: "filler", start: 12.31, end: 12.62, reason: "filler:um p=0.91", enabled: false },
  { id: "repeat-1", kind: "repeat", start: 20, end: 22.5, reason: "repeat:0.83 duplicate opening", enabled: false },
  { id: "ai-0001", kind: "cut", start: 30, end: 40, reason: "AI: long tangent", enabled: false },
  { id: "cut-pause", kind: "cut", start: 50, end: 51.2, reason: "pause 1.20s", enabled: false },
  // A protect proposal: it has a plan item and an Accept button, but it is not
  // a removal, so no Cut/Mute select belongs on its row.
  { id: "protect-1", kind: "protect", start: 45, end: 48, reason: "editorial keep", enabled: false },
  { id: "keep-1", kind: "keep", start: 0, end: 60, reason: "keep", enabled: true },
];

const record: AutopilotRecord = {
  schema: "podcast-autopilot.autopilot/v1",
  created: "2026-09-10T12:00:00+00:00",
  mode: "assist",
  source_sha256: "abc",
  policy: {},
  decisions: [
    { item_id: "filler-1", kind: "filler", start: 12.31, end: 12.62, reason: "filler:um p=0.91", confidence: 0.91, tier: "auto", rules: ["confidence 0.91 >= 0.85"], consensus: null, reviews: [] },
    {
      item_id: "ai-0001", kind: "cut", start: 30, end: 40, reason: "AI: long tangent", confidence: 0.5, tier: "review",
      rules: ["mode assist keeps AI cuts for human review"], consensus: "disputed",
      reviews: [
        { provider: "claude", decision: "approve", reason: "Off topic" },
        { provider: "codex", decision: "reject", reason: "Relevant banter" },
      ],
    },
    { item_id: "repeat-1", kind: "repeat", start: 20, end: 22.5, reason: "repeat:0.83 duplicate opening", confidence: 0.83, tier: "rejected", rules: ["protected"], consensus: null, reviews: [] },
    { item_id: "protect-1", kind: "protect", start: 45, end: 48, reason: "editorial keep", confidence: 0.7, tier: "review", rules: ["editorial keep"], consensus: null, reviews: [] },
  ],
  summary: { auto: 1, review: 1, rejected: 1, seconds_auto: 0.31, seconds_review: 10, removed_fraction: 0.042, limit_fraction: 0.25 },
};

const runResult: AutopilotRunResult = {
  plan: { schema: "podcast-autopilot.plan/v1", created: "", source: { path: "a.wav", sha256: "abc", duration: 60, sr: 48000, channels: 1 }, items, profile: { name: "default" } } as unknown as AutopilotRunResult["plan"],
  revision: "rev2",
  autopilot: record,
};

function buttons(text: string): HTMLButtonElement[] {
  return Array.from(container.querySelectorAll("button")).filter(b => b.textContent === text);
}

function row(itemId: string): HTMLElement | null {
  return container.querySelector(`[data-item="${itemId}"]`);
}

async function renderQueue(props: Partial<Parameters<typeof ReviewQueue>[0]> = {}) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const handlers = {
    onRun: props.onRun ?? vi.fn(),
    onSelect: props.onSelect ?? vi.fn(),
    onToggle: props.onToggle ?? vi.fn(),
    onAcceptMany: props.onAcceptMany ?? vi.fn(),
    onAudition: props.onAudition ?? vi.fn(),
    onProtect: props.onProtect ?? vi.fn(),
    onSplit: props.onSplit ?? vi.fn(),
    onUseChapters: props.onUseChapters ?? vi.fn(),
  };
  await act(async () => {
    root.render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ReviewQueue
          id="ep1" part="part1" profile="default" revision="rev1"
          items={items} disabled={false} dirty={false} aiReady={false}
          {...handlers}
          {...props}
        />
      </QueryClientProvider>
    );
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  return handlers;
}

function skipButton(itemId: string): HTMLButtonElement {
  return Array.from(row(itemId)!.querySelectorAll("button")).find(b => b.textContent === "editor.queue.skip")!;
}

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}

function join(overrides: Partial<Join> = {}): Join {
  return {
    cut_id: "filler-1", kind: "filler", requested: [12.31, 12.62], refined: [12.28, 12.64],
    gap_ms: 90, gap_source: "natural", crossfade_ms: 25, curve: "qsin", breath: "none_found",
    rules: [], score: 0.93, flags: [],
    ...overrides,
  };
}

beforeEach(() => {
  sessionStorage.clear();
  // No export yet is the default: the queue must render without a receipt.
  vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue(null);
  // Nor has the editorial pass run: the block above the tiers stays empty.
  vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(null);
  vi.spyOn(client, "fetchAiSuggestStatus").mockResolvedValue({
    profile: "default", profile_config_found: true, configured: true, executable_available: true, reasons: [],
  });
  vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue(record);
  vi.spyOn(autopilotApi, "patchDeclined").mockImplementation(async (_episode, _part, _revision, declined) => ({ ...record, declined }));
  vi.spyOn(window, "confirm").mockReturnValue(true);
});

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

describe("ReviewQueue", () => {
  it("groups decisions by tier with counts and never queues pause cuts", async () => {
    await renderQueue();
    const auto = container.querySelector('[data-tier="auto"]')!;
    const review = container.querySelector('[data-tier="review"]')!;
    const rejected = container.querySelector('[data-tier="rejected"]')!;
    expect(auto.textContent).toContain("editor.queue.tier.auto");
    expect(auto.textContent).toContain("editor.queue.groupCount[count=1]");
    // The AI cut and the editorial protect proposal: both wait for a human.
    expect(review.textContent).toContain("editor.queue.groupCount[count=2]");
    expect(rejected.textContent).toContain("editor.queue.groupCount[count=1]");
    expect(row("filler-1")).not.toBeNull();
    expect(row("cut-pause")).toBeNull();
    expect(row("keep-1")).toBeNull();
  });

  it("shows the summary line with seconds and removal fraction against the limit", async () => {
    await renderQueue();
    expect(container.textContent).toContain("editor.queue.mode.assist");
    expect(container.textContent).toContain("editor.queue.summary[auto=0.3,review=10.0,removed=4.2,limit=25.0]");
  });

  it("shows confidence with two decimals for decisions", async () => {
    await renderQueue();
    expect(row("filler-1")!.textContent).toContain("0.91");
    expect(row("ai-0001")!.textContent).toContain("0.50");
  });

  it("shows the last export's join score after the confidence, and only for rows that have one", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({ joins: [join({ cut_id: "filler-1", score: 0.93 })] });
    await renderQueue();
    const scored = row("filler-1")!.querySelector(".queue-join")!;
    expect(scored.textContent).toBe("0.93");
    expect(scored.className).toContain("mono");
    // The confidence gauge still comes first; the join score follows it.
    expect(row("filler-1")!.querySelector(".queue-conf")!.textContent).toBe("0.910.93");
    expect(row("ai-0001")!.querySelector(".queue-join")).toBeNull();
    expect(row("filler-1")!.querySelector(".queue-conf [data-flags]")).toBeNull();
  });

  it("marks a flagged join with an amber dot titled by its flags", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({
      joins: [join({ cut_id: "ai-0001", kind: "cut", requested: [30, 40], score: 0.52, flags: ["level_jump", "gap_too_short"] })],
    });
    await renderQueue();
    const dot = row("ai-0001")!.querySelector("[data-flags]") as HTMLElement;
    expect(dot.className).toContain("amber");
    expect(dot.title).toBe("editor.qc.joinFlag.level_jump · editor.qc.joinFlag.gap_too_short");
    expect(row("ai-0001")!.querySelector(".queue-join")!.textContent).toBe("0.52");
  });

  it("renders the queue unchanged when the part has never been exported", async () => {
    await renderQueue();
    expect(container.querySelectorAll(".queue-join")).toHaveLength(0);
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("lists undecided proposals under review with confidence parsed from the reason", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue(null);
    await renderQueue();
    const review = container.querySelector('[data-tier="review"]')!;
    expect(review.textContent).toContain("editor.queue.groupCount[count=3]");
    expect(row("filler-1")!.textContent).toContain("0.91");
    expect(row("repeat-1")!.textContent).toContain("0.83");
    expect(row("ai-0001")!.textContent).toContain("0.00");
    expect(row("filler-1")!.textContent).toContain("editor.queue.noDecision");
  });

  it("renders an empty state and keeps the run button when no record exists", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue(null);
    await renderQueue({ items: [] });
    expect(container.textContent).toContain("editor.queue.empty");
    expect(buttons("editor.queue.run").length).toBe(1);
    expect(buttons("editor.queue.run")[0].disabled).toBe(false);
  });

  it("runs autopilot and forwards the result to onRun", async () => {
    const run = vi.spyOn(autopilotApi, "runAutopilot").mockResolvedValue(runResult);
    const { onRun } = await renderQueue({ aiReady: true });
    const checkbox = container.querySelector('input[type="checkbox"]') as HTMLInputElement;
    await act(async () => { checkbox.click(); });
    await act(async () => { buttons("editor.queue.run")[0].click(); });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
    expect(run).toHaveBeenCalledWith("ep1", "part1", "rev1", "default", true);
    expect(onRun).toHaveBeenCalledWith(runResult);
  });

  it("asks for confirmation before every run, including with a clean draft", async () => {
    const run = vi.spyOn(autopilotApi, "runAutopilot").mockResolvedValue(runResult);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    // The run rewrites the plan on disk, so a clean draft is not a free pass.
    await renderQueue({ dirty: false });
    await act(async () => { buttons("editor.queue.run")[0].click(); });
    expect(confirm).toHaveBeenCalledWith("editor.queue.dirtyConfirm");
    expect(run).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    await act(async () => { buttons("editor.queue.run")[0].click(); });
    await settle();
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("reports a failed run in an alert", async () => {
    vi.spyOn(autopilotApi, "runAutopilot").mockRejectedValue(new Error("409 stale revision"));
    await renderQueue();
    await act(async () => { buttons("editor.queue.run")[0].click(); });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("409 stale revision");
  });

  it("reports a failed record fetch in an alert", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockRejectedValue(new Error("qc backend down"));
    await renderQueue();
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("qc backend down");
  });

  it("accepts one row through onToggle, carrying the row's removal mode", async () => {
    const { onToggle } = await renderQueue();
    const accept = Array.from(row("filler-1")!.querySelectorAll("button")).find(b => b.textContent === "editor.queue.accept")!;
    await act(async () => { accept.click(); });
    expect(onToggle).toHaveBeenCalledWith("filler-1", "cut");
  });

  it("accepts a row as a mute when its mode select says so", async () => {
    const { onToggle } = await renderQueue();
    const select = row("filler-1")!.querySelector<HTMLSelectElement>("select.queue-mode")!;
    expect(select.value).toBe("cut");
    await act(async () => {
      select.value = "mute";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const accept = Array.from(row("filler-1")!.querySelectorAll("button")).find(b => b.textContent === "editor.queue.accept")!;
    await act(async () => { accept.click(); });
    expect(onToggle).toHaveBeenCalledWith("filler-1", "mute");
  });

  it("defaults a row's mode to the mode the autopilot decision recorded", async () => {
    // The decision carries the mode; the plan item carries none. Drop
    // `row.decision?.mode` from modeOf and this row falls back to "cut".
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: record.decisions.map(decision =>
        decision.item_id === "filler-1" ? { ...decision, mode: "mute" as const } : decision),
    });
    await renderQueue();
    expect(items.find(item => item.id === "filler-1")?.mode).toBeUndefined();
    expect(row("filler-1")!.querySelector<HTMLSelectElement>("select.queue-mode")!.value).toBe("mute");
  });

  it("falls back to the plan item's mode when the decision recorded none", async () => {
    await renderQueue({
      items: items.map(item => item.id === "filler-1" ? { ...item, mode: "mute" as const } : item),
    });
    expect(record.decisions.find(decision => decision.item_id === "filler-1")?.mode).toBeUndefined();
    expect(row("filler-1")!.querySelector<HTMLSelectElement>("select.queue-mode")!.value).toBe("mute");
  });

  it("offers no mode select on a row that is not a removal", async () => {
    await renderQueue();
    // protect-1 is a real plan item with a real Accept button: only the
    // removable-kind guard keeps the select off it.
    expect(row("protect-1")!.querySelector("select.queue-mode")).toBeNull();
    expect(Array.from(row("protect-1")!.querySelectorAll("button")).some(b => b.textContent === "editor.queue.accept")).toBe(true);
    // A candidate with no plan item has nothing to accept and no select either.
    expect(row("ai:30-40")?.querySelector("select.queue-mode") ?? null).toBeNull();
  });

  it("accepts a non-removable row with no mode at all", async () => {
    const { onToggle } = await renderQueue();
    const accept = Array.from(row("protect-1")!.querySelectorAll("button")).find(b => b.textContent === "editor.queue.accept")!;
    await act(async () => { accept.click(); });
    expect(onToggle).toHaveBeenCalledWith("protect-1", undefined);
  });

  it("shows accepted state for enabled items instead of an accept button", async () => {
    await renderQueue({ items: items.map(item => item.id === "filler-1" ? { ...item, enabled: true } : item) });
    expect(row("filler-1")!.textContent).toContain("editor.queue.accepted");
    expect(Array.from(row("filler-1")!.querySelectorAll("button")).some(b => b.textContent === "editor.queue.accept")).toBe(false);
  });

  it("accepts every disabled auto-tier item in one step", async () => {
    const { onAcceptMany } = await renderQueue();
    await act(async () => { buttons("editor.queue.acceptAll")[0].click(); });
    expect(onAcceptMany).toHaveBeenCalledWith([{ id: "filler-1", mode: "cut" }]);
  });

  it("carries each row's removal mode into accept all", async () => {
    const { onAcceptMany } = await renderQueue();
    const select = row("filler-1")!.querySelector<HTMLSelectElement>("select.queue-mode")!;
    await act(async () => {
      select.value = "mute";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => { buttons("editor.queue.acceptAll")[0].click(); });
    // Accept all is not a weaker Accept: the row's Cut/Mute choice rides along.
    expect(onAcceptMany).toHaveBeenLastCalledWith([{ id: "filler-1", mode: "mute" }]);
  });

  it("carries the decision's mode into accept all when the row was left alone", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: record.decisions.map(decision =>
        decision.item_id === "filler-1" ? { ...decision, mode: "mute" as const } : decision),
    });
    const { onAcceptMany } = await renderQueue();
    await act(async () => { buttons("editor.queue.acceptAll")[0].click(); });
    expect(onAcceptMany).toHaveBeenLastCalledWith([{ id: "filler-1", mode: "mute" }]);
  });

  it("accepts all pending auto rows but never one the user skipped", async () => {
    const twoAuto: AutopilotRecord = {
      ...record,
      decisions: [
        record.decisions[0],
        { ...record.decisions[2], tier: "auto", rules: ["confidence 0.83 >= 0.80"] },
        record.decisions[1],
      ],
    };
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue(twoAuto);
    const { onAcceptMany } = await renderQueue();
    await act(async () => { buttons("editor.queue.acceptAll")[0].click(); });
    // Both auto rows, in confidence order, not just the first one.
    expect(onAcceptMany).toHaveBeenLastCalledWith([{ id: "filler-1", mode: "cut" }, { id: "repeat-1", mode: "cut" }]);
    await act(async () => { skipButton("repeat-1").click(); });
    await settle();
    expect(row("repeat-1")).toBeNull();
    await act(async () => { buttons("editor.queue.acceptAll")[0].click(); });
    expect(onAcceptMany).toHaveBeenLastCalledWith([{ id: "filler-1", mode: "cut" }]);
  });

  it("does not render a tier group with no rows", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({ ...record, decisions: record.decisions.slice(0, 1) });
    await renderQueue({ items: [items[0], items[4]] });
    expect(container.querySelector('[data-tier="auto"]')).not.toBeNull();
    expect(container.querySelector('[data-tier="rejected"]')).toBeNull();
    expect(container.querySelector('[data-tier="review"]')).toBeNull();
  });

  it("lists a candidate that never reached the plan under rejected, with no accept", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: [...record.decisions, {
        item_id: null, kind: "cut", start: 30.5, end: 33.25, reason: "AI: aside", confidence: 0.7,
        tier: "rejected", rules: ["overlaps protected audio"], consensus: "incomplete", reviews: [],
      }],
    });
    await renderQueue();
    const orphan = row("ai:30.500-33.250")!;
    expect(orphan).not.toBeNull();
    expect(container.querySelector('[data-tier="rejected"]')!.contains(orphan)).toBe(true);
    const labels = Array.from(orphan.querySelectorAll("button")).map(button => button.textContent);
    expect(labels).not.toContain("editor.queue.accept");
    expect(labels).not.toContain("editor.queue.auditionCut");
    expect(labels).not.toContain("editor.queue.auditionOriginal");
    expect(orphan.textContent).toContain("editor.queue.notInPlan");
    expect(orphan.textContent).toContain("editor.consensus.incomplete");
    expect(orphan.textContent).toContain("overlaps protected audio");
  });

  it("persists a skip to the project record and offers Undecline", async () => {
    const patch = vi.spyOn(autopilotApi, "patchDeclined").mockImplementation(async (_e, _p, _r, declined) => ({ ...record, declined }));
    await renderQueue();
    await act(async () => { skipButton("ai-0001").click(); });
    await settle();
    expect(patch).toHaveBeenCalledWith("ep1", "part1", "rev1", ["ai-0001"]);
    expect(row("ai-0001")).toBeNull();
    await act(async () => { buttons("editor.queue.showSkipped")[0].click(); });
    expect(row("ai-0001")!.textContent).toContain("editor.queue.declined");
    const undecline = Array.from(row("ai-0001")!.querySelectorAll("button")).find(b => b.textContent === "editor.queue.undecline")!;
    await act(async () => { undecline.click(); });
    await settle();
    expect(patch).toHaveBeenLastCalledWith("ep1", "part1", "rev1", []);
    expect(row("ai-0001")!.textContent).not.toContain("editor.queue.declined");
  });

  it("keeps a skip in this browser and alerts when the project rejects it", async () => {
    vi.spyOn(autopilotApi, "patchDeclined").mockRejectedValue(new autopilotApi.AutopilotRequestError("The plan changed in another session.", 409));
    await renderQueue();
    await act(async () => { skipButton("ai-0001").click(); });
    await settle();
    expect(row("ai-0001")).toBeNull();
    expect(sessionStorage.getItem("autopilot.queue.skipped:ep1:part1")).toBe('["ai-0001"]');
    const alert = container.querySelector('[role="alert"]')!;
    expect(alert.textContent).toContain("editor.queue.declineFailed");
    expect(alert.textContent).toContain("The plan changed in another session.");
  });

  it("keeps a decline recorded by another session out of the queue", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({ ...record, declined: ["filler-1"] });
    await renderQueue();
    expect(row("filler-1")).toBeNull();
    expect(buttons("editor.queue.acceptAll")[0].disabled).toBe(true);
  });

  it("disables accept all when no auto item is pending", async () => {
    await renderQueue({ items: items.map(item => item.id === "filler-1" ? { ...item, enabled: true } : item) });
    expect(buttons("editor.queue.acceptAll")[0].disabled).toBe(true);
  });

  it("hides a skipped row and persists the skip in sessionStorage", async () => {
    await renderQueue();
    await act(async () => { skipButton("ai-0001").click(); });
    expect(row("ai-0001")).toBeNull();
    expect(sessionStorage.getItem("autopilot.queue.skipped:ep1:part1")).toBe('["ai-0001"]');
    expect(container.textContent).toContain("editor.queue.skipped[count=1]");
  });

  it("restores skipped rows from sessionStorage on mount and can show them again", async () => {
    sessionStorage.setItem("autopilot.queue.skipped:ep1:part1", '["filler-1"]');
    await renderQueue();
    expect(row("filler-1")).toBeNull();
    await act(async () => { buttons("editor.queue.showSkipped")[0].click(); });
    expect(row("filler-1")).not.toBeNull();
  });

  it("auditions the cut and the original for a row", async () => {
    const { onAudition } = await renderQueue();
    const rowButtons = Array.from(row("ai-0001")!.querySelectorAll("button"));
    await act(async () => { rowButtons.find(b => b.textContent === "editor.queue.auditionCut")!.click(); });
    await act(async () => { rowButtons.find(b => b.textContent === "editor.queue.auditionOriginal")!.click(); });
    expect(onAudition).toHaveBeenNthCalledWith(1, "cut", "ai-0001");
    expect(onAudition).toHaveBeenNthCalledWith(2, "original", "ai-0001");
  });

  it("selects the range when the row time is clicked", async () => {
    const { onSelect } = await renderQueue();
    const range = row("ai-0001")!.querySelector(".editor-range") as HTMLButtonElement;
    await act(async () => { range.click(); });
    expect(onSelect).toHaveBeenCalledWith({ start: 30, end: 40 }, "ai-0001");
  });

  it("keeps reviewer votes and the tier rule visible on the row", async () => {
    await renderQueue();
    const details = row("ai-0001")!.querySelector("details")!;
    expect(details.querySelector("summary")?.textContent).toBe("editor.queue.votes");
    expect(details.textContent).toContain("Off topic");
    expect(details.textContent).toContain("Relevant banter");
    expect(details.textContent).toContain("editor.vote.approve");
    expect(row("ai-0001")!.textContent).toContain("editor.consensus.disputed");
    expect(row("ai-0001")!.textContent).toContain("mode assist keeps AI cuts for human review");
  });

  it("hides the AI checkbox when no AI reviewer is configured", async () => {
    await renderQueue({ aiReady: false });
    expect(container.querySelector('input[type="checkbox"]')).toBeNull();
  });

  it("badges a candidate from the editorial pass and draws its severity as ticks", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: [{ ...record.decisions[1], origin: "editorial", severity: 3 }],
    });
    await renderQueue();
    const badge = row("ai-0001")!.querySelector(".queue-badge.kind") as HTMLElement;
    expect(badge.textContent).toBe("editor.queue.editorial.cut");
    expect(badge.dataset.kind).toBe("cut");
    const ticks = row("ai-0001")!.querySelector(".severity-ticks") as HTMLElement;
    expect(ticks.dataset.severity).toBe("3");
    expect(ticks.querySelectorAll("i.on")).toHaveLength(3);
    expect(ticks.title).toBe("editor.editorial.severity[level=3]");
  });

  it("reads TIGHTEN off the reason, whatever the origin field says", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: [{ ...record.decisions[1], reason: "tighten: 4.8s -> 0.6s", severity: 1 }],
    });
    await renderQueue({ items: [{ ...items[2], reason: "tighten: 4.8s -> 0.6s" }] });
    const badge = row("ai-0001")!.querySelector(".queue-badge.kind") as HTMLElement;
    expect(badge.textContent).toBe("editor.queue.editorial.tighten");
    expect(badge.dataset.kind).toBe("tighten");
    expect(row("ai-0001")!.querySelectorAll(".severity-ticks i.on")).toHaveLength(1);
  });

  it("keeps every queue row on the grid's own track count, badged or not", async () => {
    // jsdom computes no layout, so the invariant is checked against the source
    // of truth: one child per declared track. An extra child auto-places into
    // an implicit second row and drops the action buttons into a 44px cell.
    const css = readFileSync(resolve(process.cwd(), "src/editor/inspector.css"), "utf8");
    const declared = /\.editor-queue \.queue-row \{[^}]*grid-template-columns:([^;]+);/.exec(css)![1];
    const tracks = declared.trim().split(/\s+(?![^(]*\))/);
    expect(tracks.length).toBe(7);
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: [{ ...record.decisions[1], origin: "editorial", severity: 3 }],
    });
    await renderQueue();
    // `.queue-why` is the one child that spans `1 / -1` on purpose; every other
    // child has to land in a track of its own.
    const placed = (itemId: string) =>
      Array.from(row(itemId)!.children).filter(node => !node.classList.contains("queue-why"));
    expect(row("ai-0001")!.querySelector(".queue-mark .queue-badge.kind")).not.toBeNull();
    expect(placed("ai-0001")).toHaveLength(tracks.length);
    expect(row("filler-1")!.querySelector(".queue-badge.kind")).toBeNull();
    expect(placed("filler-1")).toHaveLength(tracks.length);
    expect(row("ai-0001")!.lastElementChild!.className).toContain("queue-why");
  });

  it("leaves rows that did not come from the pass unbadged", async () => {
    await renderQueue();
    expect(row("filler-1")!.querySelector(".queue-badge.kind")).toBeNull();
    expect(row("filler-1")!.querySelector(".severity-ticks")).toBeNull();
    expect(row("ai-0001")!.querySelector(".queue-badge.kind")).toBeNull();
  });

  it("mounts the editorial block above the tiers and passes its actions through", async () => {
    await renderQueue();
    const block = container.querySelector(".editor-editorial")!;
    expect(block).not.toBeNull();
    // Reading comes before deciding: the block is the first thing in the tab.
    expect(container.querySelector(".editor-queue")!.firstElementChild).toBe(block);
    expect(block.textContent).toContain("editor.editorial.empty");
  });

  it("shows the predicted join beside the rules, with its gap, crossfade and flags", async () => {
    const withJoin: AutopilotRecord = {
      ...record,
      decisions: record.decisions.map(decision => decision.item_id === "ai-0001"
        ? { ...decision, join: { refined: [29.968, 40.018] as [number, number], gap_ms: 200, gap_source: "room_tone", crossfade_ms: 25, predicted_flags: ["speech_at_boundary", "future_flag"] } }
        : decision),
    };
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue(withJoin);
    await renderQueue();
    const summary = row("ai-0001")!.querySelector(".queue-join-summary")!;
    expect(summary.textContent).toContain(
      "editor.queue.joinSummary[gap=200,source=editor.queue.joinGap.room_tone,crossfade=25,refined=00:30.0 – 00:40.0]",
    );
    // Predicted flags, not measured ones: translated where known, passed
    // through where not.
    const flags = summary.querySelector(".queue-join-flags") as HTMLElement;
    expect(flags.dataset.flags).toBe("speech_at_boundary future_flag");
    expect(flags.textContent).toBe("editor.queue.joinPredictedFlags[flags=editor.qc.joinFlag.speech_at_boundary · future_flag]");
    // The summary lives inside the rules details, not on the row itself.
    expect(summary.closest("details")?.className).toContain("queue-why");
  });

  it("reads a join the guard could not fill as no gap at all", async () => {
    vi.spyOn(autopilotApi, "fetchAutopilot").mockResolvedValue({
      ...record,
      decisions: record.decisions.map(decision => decision.item_id === "filler-1"
        ? { ...decision, join: { refined: [12.3, 12.63] as [number, number], gap_ms: null, gap_source: null, crossfade_ms: null, predicted_flags: [] } }
        : decision),
    });
    await renderQueue();
    const summary = row("filler-1")!.querySelector(".queue-join-summary")!;
    expect(summary.textContent).toContain("gap=editor.queue.joinGapNone");
    expect(summary.textContent).toContain("source=editor.queue.joinGapNone");
    expect(summary.textContent).toContain("crossfade=-");
    expect(summary.querySelector(".queue-join-flags")).toBeNull();
  });

  it("shows no join line for a decision the guard never analysed", async () => {
    await renderQueue();
    expect(container.querySelector(".queue-join-summary")).toBeNull();
    // A row with no decision at all still renders its details.
    expect(row("repeat-1")).not.toBeNull();
  });

  it("disables the action buttons when the editor is busy", async () => {
    await renderQueue({ disabled: true });
    expect(buttons("editor.queue.run")[0].disabled).toBe(true);
    expect(buttons("editor.queue.acceptAll")[0].disabled).toBe(true);
    expect(buttons("editor.queue.accept")[0].disabled).toBe(true);
  });
});
