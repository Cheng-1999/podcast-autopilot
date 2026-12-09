// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { EditorialBlock } from "../src/editor/EditorialBlock";
import * as editorialApi from "../src/editor/editorialApi";
import type { EditorialRun } from "../src/editor/editorialApi";
import * as client from "../src/api/client";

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

const run: EditorialRun = {
  run_id: "run-1",
  summary: "Two hosts open with the news, then a long story about a failed launch.",
  structure: [
    { start: 0, end: 312.5, title: "Intro and guest" },
    { start: 312.5, end: 1800, title: "Careers in S&T" },
  ],
  marks: [
    { kind: "keep", start: 1800.2, end: 1846, reason: "the strongest story; do not trim", severity: 3 },
    { kind: "flag", start: 2400, end: 2406, reason: "claims a 40% figure; verify", severity: 1 },
    { kind: "chapter", start: 312.5, end: 312.5, reason: "topic changes to careers", title: "Careers in S&T" },
    { kind: "cut", start: 1302.15, end: 1308.01, reason: "abandoned sentence", severity: 2 },
  ],
  candidates: [],
  dropped: [{ mark: { kind: "tighten", start: 90, end: 95, reason: "long pause" }, reason: "no silence found inside the span" }],
  created: "2026-09-11T09:00:00+00:00",
};

function texts(selector: string): string[] {
  return Array.from(container.querySelectorAll(selector)).map(node => node.textContent ?? "");
}

function group(name: string): HTMLElement | null {
  return container.querySelector(`[data-group="${name}"]`);
}

function button(text: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll("button")).find(node => node.textContent === text);
}

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}

async function renderBlock(props: Partial<Parameters<typeof EditorialBlock>[0]> = {}) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const handlers = {
    onSelect: props.onSelect ?? vi.fn(),
    onProtect: props.onProtect ?? vi.fn(),
    onSplit: props.onSplit ?? vi.fn(),
    onUseChapters: props.onUseChapters ?? vi.fn(),
  };
  await act(async () => {
    root.render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <EditorialBlock
          id="ep1" part="part1" profile="default" revision="rev1" disabled={false} dirty={false}
          {...handlers}
          {...props}
        />
      </QueryClientProvider>
    );
  });
  await settle();
  return handlers;
}

beforeEach(() => {
  vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(null);
  vi.spyOn(client, "fetchAiSuggestStatus").mockResolvedValue({
    profile: "default", provider: "claude", profile_config_found: true, configured: true, executable_available: true, reasons: [],
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
});

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

describe("EditorialBlock", () => {
  it("says the part has never been analysed and keeps the button ready", async () => {
    await renderBlock();
    expect(container.textContent).toContain("editor.editorial.empty");
    expect(button("editor.editorial.analyze")!.disabled).toBe(false);
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("names the provider and the transcript in the confirm, and runs nothing when refused", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const start = vi.spyOn(editorialApi, "runEditorial").mockResolvedValue(run);
    await renderBlock();
    await act(async () => { button("editor.editorial.analyze")!.click(); });
    expect(confirm).toHaveBeenCalledWith("editor.editorial.confirm[provider=claude]");
    expect(start).not.toHaveBeenCalled();
  });

  it("refuses to run at all when the browser offers no confirm to answer", async () => {
    // The run sends the whole transcript to an external CLI. No dialog means no
    // consent was given, so the gate has to fail closed, not open.
    const start = vi.spyOn(editorialApi, "runEditorial").mockResolvedValue(run);
    const original = Object.getOwnPropertyDescriptor(window, "confirm");
    Object.defineProperty(window, "confirm", { value: undefined, configurable: true, writable: true });
    try {
      await renderBlock();
      await act(async () => { button("editor.editorial.analyze")!.click(); });
      await settle();
      expect(start).not.toHaveBeenCalled();
    } finally {
      if (original) Object.defineProperty(window, "confirm", original);
    }
  });

  it("falls back to a generic provider name when the status names none", async () => {
    vi.spyOn(client, "fetchAiSuggestStatus").mockResolvedValue({
      profile: "default", profile_config_found: true, configured: true, executable_available: true, reasons: [],
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await renderBlock();
    await act(async () => { button("editor.editorial.analyze")!.click(); });
    expect(confirm).toHaveBeenCalledWith("editor.editorial.confirm[provider=editor.editorial.providerUnknown]");
  });

  it("adds the draft line to the confirm only while the draft is dirty", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await renderBlock({ dirty: true });
    await act(async () => { button("editor.editorial.analyze")!.click(); });
    expect(confirm).toHaveBeenCalledWith(
      "editor.editorial.confirm[provider=claude]\neditor.editorial.confirmDirty"
    );
  });

  it("sends the chosen style with the revision and profile, then paints the run", async () => {
    const start = vi.spyOn(editorialApi, "runEditorial").mockResolvedValue(run);
    await renderBlock();
    const select = container.querySelector("select") as HTMLSelectElement;
    await act(async () => {
      select.value = "tight";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => { button("editor.editorial.analyze")!.click(); });
    await settle();
    expect(start).toHaveBeenCalledWith("ep1", "part1", "rev1", "default", "tight");
    expect(container.querySelector(".editorial-summary")!.textContent).toContain("failed launch");
  });

  it("renders the summary, the structure, the keeps, the flags and the chapters", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    await renderBlock();
    expect(container.querySelector(".editorial-summary")!.textContent).toBe(run.summary);
    expect(texts('[data-group="structure"] .editorial-text')).toEqual(["Intro and guest", "Careers in S&T"]);
    expect(texts('[data-group="keep"] .editorial-text')).toEqual(["the strongest story; do not trim"]);
    expect(texts('[data-group="flag"] .editorial-text')).toEqual(["claims a 40% figure; verify"]);
    expect(texts('[data-group="chapter"] .editorial-text')[0]).toBe("Careers in S&T");
    // A cut mark is a queue candidate, not a row here.
    expect(container.textContent).not.toContain("abandoned sentence");
    expect(group("keep")!.querySelector(".severity-ticks")!.getAttribute("data-severity")).toBe("3");
    // A bare span with an aria-label is not reliably announced; the role is.
    expect(group("keep")!.querySelector(".severity-ticks")!.getAttribute("role")).toBe("img");
  });

  it("protects a keep mark through the parent, never by editing the plan itself", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    const { onProtect } = await renderBlock();
    const protect = group("keep")!.querySelector("button.dense-btn") as HTMLButtonElement;
    expect(protect.textContent).toBe("editor.editorial.protect");
    await act(async () => { protect.click(); });
    expect(onProtect).toHaveBeenCalledWith({ start: 1800.2, end: 1846 });
  });

  it("seeks from a structure row and from a flag row", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    const { onSelect } = await renderBlock();
    await act(async () => { (group("structure")!.querySelector("button") as HTMLButtonElement).click(); });
    expect(onSelect).toHaveBeenCalledWith({ start: 0, end: 312.5 });
    await act(async () => { (group("flag")!.querySelector("button") as HTMLButtonElement).click(); });
    expect(onSelect).toHaveBeenLastCalledWith({ start: 2400, end: 2406 });
  });

  it("starts a new episode from a structure row", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    const { onSplit } = await renderBlock();
    const rows = Array.from(group("structure")!.querySelectorAll(".editorial-row"));
    // Every boundary the pass found offers one, and it hands up the start time
    // of that boundary, not a range.
    const buttons = rows.map(row => Array.from(row.querySelectorAll("button")).find(node => node.textContent === "editor.editorial.splitHere")!);
    expect(buttons.filter(Boolean)).toHaveLength(2);
    await act(async () => { buttons[1].click(); });
    expect(onSplit).toHaveBeenCalledWith(312.5);
  });

  it("hands the chapter points to the parent with one button and writes nothing", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    const { onUseChapters } = await renderBlock();
    const actions = Array.from(group("chapter")!.querySelectorAll("button")).filter(node => node.className.includes("dense-btn"));
    expect(actions).toHaveLength(1);
    await act(async () => { actions[0].click(); });
    expect(onUseChapters).toHaveBeenCalledWith([{ start: 312.5, title: "Careers in S&T" }]);
    // The copy says who writes the manifest: nobody here.
    expect(group("chapter")!.textContent).toContain("editor.editorial.chaptersHint");
  });

  it("counts the cut and tighten candidates and refetches the board that tiers them", async () => {
    // Without both halves the pass looks like it found nothing: the candidates
    // are not rows here, they are rows in the tiers below.
    const invalidate = vi.spyOn(QueryClient.prototype, "invalidateQueries");
    vi.spyOn(editorialApi, "runEditorial").mockResolvedValue({
      ...run,
      candidates: [{ start: 1302.15, end: 1308.01, reason: "abandoned sentence", valid: true, errors: [], origin: "editorial", severity: 2 }],
    });
    await renderBlock();
    await act(async () => { button("editor.editorial.analyze")!.click(); });
    await settle();
    expect(container.querySelector(".editorial-candidates")!.textContent).toBe("editor.editorial.candidates[count=1]");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["autopilot", "ep1", "part1"] });
  });

  it("shows a mark of an unknown kind as text instead of swallowing it", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue({
      ...run,
      marks: [...run.marks, { kind: "music", start: 10, end: 14, reason: "bed under the intro" }],
    });
    await renderBlock();
    expect(texts('[data-group="other"] .editorial-text')).toEqual(["music: bed under the intro"]);
    expect(editorialApi.marksOfUnknownKind(run)).toEqual([]);
  });

  it("keeps dropped marks folded away with their reason", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    await renderBlock();
    const details = container.querySelector("details.editorial-dropped") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.querySelector("summary")!.textContent).toBe("editor.editorial.dropped[count=1]");
    expect(details.textContent).toContain("no silence found inside the span");
  });

  it("announces a failed run in an alert and leaves the previous run on screen", async () => {
    vi.spyOn(editorialApi, "fetchEditorial").mockResolvedValue(run);
    vi.spyOn(editorialApi, "runEditorial").mockRejectedValue(new editorialApi.EditorialRequestError("502 provider failed", 502));
    await renderBlock();
    await act(async () => { button("editor.editorial.analyze")!.click(); });
    await settle();
    expect(container.querySelector('[role="alert"]')!.textContent).toBe("502 provider failed");
    expect(container.querySelector(".editorial-summary")!.textContent).toBe(run.summary);
  });

  it("disables the run controls while the editor holds the edit lock", async () => {
    await renderBlock({ disabled: true });
    expect(button("editor.editorial.analyze")!.disabled).toBe(true);
    expect((container.querySelector("select") as HTMLSelectElement).disabled).toBe(true);
  });
});

describe("editorial helpers", () => {
  it("orders marks of one kind by time and clamps severity to the three ticks", () => {
    expect(editorialApi.marksOfKind(run, "keep").map(mark => mark.start)).toEqual([1800.2]);
    expect(editorialApi.severityOf({ severity: 9 })).toBe(3);
    expect(editorialApi.severityOf({ severity: 0 })).toBe(1);
    expect(editorialApi.severityOf(null)).toBe(1);
  });

  it("titles a chapter from its title, or its reason when it has none", () => {
    expect(editorialApi.chaptersOf(run)).toEqual([{ start: 312.5, title: "Careers in S&T" }]);
    expect(editorialApi.chaptersOf({ ...run, marks: [{ kind: "chapter", start: 4, end: 4, reason: "topic turn" }] }))
      .toEqual([{ start: 4, title: "topic turn" }]);
    expect(JSON.parse(editorialApi.chaptersJson([{ start: 4, title: "topic turn" }])))
      .toEqual({ chapters: [{ start: 4, title: "topic turn" }] });
  });

  it("hands back the chapter JSON when the browser has no clipboard, and says so", async () => {
    // The dashboard is documented as plain HTTP on the LAN, where
    // `navigator.clipboard` does not exist: the JSON is the deliverable.
    const chapters = [{ start: 4, title: "topic turn" }];
    expect(navigator.clipboard).toBeUndefined();
    await expect(editorialApi.deliverChapters(chapters)).resolves.toEqual({
      copied: false,
      json: editorialApi.chaptersJson(chapters),
    });
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    try {
      await expect(editorialApi.deliverChapters(chapters)).resolves.toMatchObject({ copied: false });
      writeText.mockResolvedValue(undefined);
      await expect(editorialApi.deliverChapters(chapters)).resolves.toMatchObject({ copied: true });
      expect(writeText).toHaveBeenLastCalledWith(editorialApi.chaptersJson(chapters));
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("badges only rows that came from the pass", () => {
    expect(editorialApi.editorialBadge({ origin: "editorial", reason: "AI: tangent" })).toBe("cut");
    expect(editorialApi.editorialBadge({ origin: "editorial", reason: "tighten: 4.8s -> 0.6s" })).toBe("tighten");
    expect(editorialApi.editorialBadge({ reason: "tighten: 4.8s -> 0.6s" })).toBe("tighten");
    expect(editorialApi.editorialBadge({ reason: "filler:um p=0.91" })).toBeNull();
    expect(editorialApi.editorialBadge({ origin: "ai-suggest", reason: "AI: tangent" })).toBeNull();
  });
});
