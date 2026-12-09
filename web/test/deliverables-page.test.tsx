// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeliverablesPage } from "../src/pages/DeliverablesPage";
import * as client from "../src/api/client";
import type { DeliverablesResponse, EpisodeDetail, ReceiptData } from "../src/api/types";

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

const episode = { id: "ep1", title: "A quiet episode", duration: 3600, lufs: -16.2, report_available: false } as unknown as EpisodeDetail;
const deliverables: DeliverablesResponse = {
  final_mp3: "/api/media/ep1/ep1.mp3",
  receipt: "/api/media/ep1/receipt.json",
  chapters_json: null,
  parts: [],
} as unknown as DeliverablesResponse;

function receipt(loudness: Partial<ReceiptData["loudness"]>): ReceiptData {
  return {
    schema: "podcast-autopilot.receipt/v1",
    created: "2026-09-12T00:00:00Z",
    duration: 3600,
    loudness: { input_i: -16.1, input_tp: -1.4, ...loudness },
    output: { path: "ep1.mp3", sha256: "abc" },
  };
}

async function renderPage(data: ReceiptData | null, list: DeliverablesResponse = deliverables) {
  vi.spyOn(client, "fetchEpisode").mockResolvedValue(episode);
  vi.spyOn(client, "fetchDeliverables").mockResolvedValue(list);
  vi.spyOn(client, "fetchReport").mockResolvedValue("");
  vi.spyOn(client, "fetchJson").mockImplementation(async () => {
    if (!data) throw new Error("no receipt");
    return data as never;
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/episodes/ep1/deliverables"]}>
          <Routes><Route path="/episodes/:id/deliverables" element={<DeliverablesPage />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>
    );
  });
  // Three chained queries: the episode and the deliverables list, then the
  // receipt the list points at. Settle until the last one has landed.
  for (let tick = 0; tick < 20 && !container.textContent?.includes("deliverables.duration"); tick += 1) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
  }
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
}

function presetLine(): HTMLElement | null {
  return container.querySelector('[data-testid="deliverables-loudness-preset"]');
}

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

beforeEach(() => {
  vi.spyOn(console, "error").mockImplementation(() => {});
});

const episodes: DeliverablesResponse = {
  ...deliverables,
  episodes: [
    { episode: 9, title: "First half", mp3: "/api/media/ep1/ep09/ep09.mp3", receipt: "/api/media/ep1/ep09/receipt.json", chapters_json: "/api/media/ep1/ep09/chapters.json", duration: 1800 },
    { episode: 10, title: "Second half", mp3: null, receipt: null, chapters_json: null, duration: null },
  ],
};

function episodeRows(): HTMLTableRowElement[] {
  return Array.from(container.querySelectorAll("tr[data-episode]"));
}

describe("DeliverablesPage episodes", () => {
  it("lists one row per episode with its MP3, chapters and receipt", async () => {
    await renderPage(receipt({}), episodes);
    const rows = episodeRows();
    expect(rows).toHaveLength(2);
    const cells = Array.from(rows[0].querySelectorAll("td")).map(cell => cell.textContent);
    expect(cells.slice(0, 3)).toEqual(["9", "First half", "30:00.0"]);
    expect(Array.from(rows[0].querySelectorAll("a")).map(link => link.getAttribute("href"))).toEqual([
      "/api/media/ep1/ep09/ep09.mp3", "/api/media/ep1/ep09/chapters.json", "/api/media/ep1/ep09/receipt.json",
    ]);
    // The MP3 link is a download; the JSON links open where they are.
    expect(rows[0].querySelector("a")!.hasAttribute("download")).toBe(true);
  });

  it("says what an episode has not produced instead of offering a dead link", async () => {
    await renderPage(receipt({}), episodes);
    const cells = Array.from(episodeRows()[1].querySelectorAll("td")).map(cell => cell.textContent);
    expect(cells).toEqual(["10", "Second half", "-", "deliverables.notProduced", "common.none", "common.none"]);
    expect(episodeRows()[1].querySelector("a")).toBeNull();
  });

  it("lists both rows when a run produced two episodes under one number", async () => {
    // A plan can still reach assemble with two splits numbered the same; the
    // page has to show both rows so the collision is visible, not silently
    // collapse them behind one React key.
    const warnings: unknown[][] = [];
    vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => { warnings.push(args); });
    await renderPage(receipt({}), { ...episodes, episodes: [episodes.episodes![0], { ...episodes.episodes![1], episode: 9 }] });
    expect(episodeRows()).toHaveLength(2);
    expect(episodeRows().map(row => row.getAttribute("data-episode"))).toEqual(["9", "9"]);
    expect(warnings.filter(args => String(args[0]).includes("same key"))).toEqual([]);
  });

  it("shows no episode table for a server that lists none", async () => {
    await renderPage(receipt({}));
    expect(episodeRows()).toHaveLength(0);
    // The single-output panel it always had is still there.
    expect(container.textContent).toContain("deliverables.final");
  });
});

describe("DeliverablesPage loudness preset", () => {
  it("names the preset and the target the episode was normalised to", async () => {
    await renderPage(receipt({ preset: "podcast", target_i_effective: -16 }));
    expect(presetLine()?.textContent).toBe("deliverables.loudnessPreset[preset=podcast,target=-16.0 LUFS]");
  });

  it("says when the target was lowered for a mono output", async () => {
    await renderPage(receipt({ preset: "podcast", target_i_effective: -19, dual_mono_compensated: true }));
    expect(presetLine()?.textContent).toContain("target=-19.0 LUFS");
    expect(presetLine()?.textContent).toContain("deliverables.dualMono");
  });

  it("leaves the compensation note out when none was applied", async () => {
    await renderPage(receipt({ preset: "ebu", target_i_effective: -23, dual_mono_compensated: false }));
    expect(presetLine()?.textContent).toContain("preset=ebu");
    expect(presetLine()?.textContent).not.toContain("deliverables.dualMono");
  });

  it("shows a dash rather than guessing a target the receipt does not carry", async () => {
    await renderPage(receipt({ preset: "custom" }));
    expect(presetLine()?.textContent).toBe("deliverables.loudnessPreset[preset=custom,target=-]");
  });

  it("prints no preset line for a receipt written before presets existed", async () => {
    await renderPage(receipt({}));
    expect(presetLine()).toBeNull();
    // The rest of the panel still reads the same receipt.
    expect(container.textContent).toContain("-16.1");
  });
});
