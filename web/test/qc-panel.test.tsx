// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QCPanel } from "../src/editor/QCPanel";
import type { LoudnessSeries, QcReport } from "../src/editor/qcApi";
import * as qcApi from "../src/editor/qcApi";
import type { Join } from "../src/editor/splicesApi";
import * as splicesApi from "../src/editor/splicesApi";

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

const sourceReport: QcReport = {
  integrated_loudness_lufs: -16.4,
  true_peak_dbtp: -1.05,
  loudness_range_lu: 6.2,
  threshold_lufs: -26.5,
  peak_level_db: -1.2,
  rms_level_db: -19.8,
  clipped_samples: 0,
  dc_offset: 0.0001,
  silence_spans: [{ start: 41.5, end: 45.25, duration: 3.75 }],
  target_loudness_lufs: -16,
  max_true_peak_dbtp: -1,
  compliant: true,
  warnings: [],
  pcm: null,
  analyzed_audio: { variant: "source", filename: "part1.clean.wav", sha256: "abc123" },
};

const editedReport: QcReport = {
  ...sourceReport,
  integrated_loudness_lufs: -12.9,
  true_peak_dbtp: 0.4,
  clipped_samples: 12,
  compliant: false,
  warnings: ["Integrated loudness is outside the target tolerance"],
  analyzed_audio: { variant: "edited", filename: "part1.edited.wav", sha256: "def456" },
  render_receipt: { status: "stale", mismatches: ["plan", "source"] },
};

const series: LoudnessSeries = {
  points: [
    { t: 0, m: -18.2, s: -17.9, i: -17.9, tp: -3.1 },
    { t: 10, m: -15.4, s: -16.1, i: -16.8, tp: -0.4 },
    { t: 20, m: -16.8, s: -16.4, i: -16.5, tp: -1.6 },
  ],
  integrated: -16.5, lra: 5.8, true_peak: -0.4, target_i: -16, target_tp: -1,
};

function stat(key: string): string {
  return (container.querySelector(`[data-stat="${key}"] .mono`) as HTMLElement).textContent ?? "";
}

async function measureLoudness() {
  await click(buttons("editor.qc.loudness.measure")[0]);
}

function buttons(text: string): HTMLButtonElement[] {
  return Array.from(container.querySelectorAll("button")).filter(b => b.textContent === text);
}

function metric(key: string): HTMLTableRowElement {
  return container.querySelector(`[data-metric="${key}"]`) as HTMLTableRowElement;
}

function cells(key: string): string[] {
  return Array.from(metric(key).querySelectorAll("td")).map(td => td.textContent ?? "");
}

function join(overrides: Partial<Join> = {}): Join {
  return {
    cut_id: "cut-1", kind: "cut", requested: [10, 12], refined: [9.968, 12.018],
    gap_ms: 200, gap_source: "room_tone", crossfade_ms: 25, curve: "qsin", breath: "kept_right",
    rules: ["start snapped -32 ms to zero crossing"], score: 0.92, flags: [],
    ...overrides,
  };
}

async function renderPanel(props: Partial<Parameters<typeof QCPanel>[0]> = {}) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const onSelect = props.onSelect ?? vi.fn();
  const onAudition = props.onAudition ?? vi.fn();
  const auditionable = props.auditionable ?? (() => true);
  await act(async () => {
    root.render(<QCPanel id="ep1" part="part1" disabled={false} editedAvailable {...props}
      auditionable={auditionable} onSelect={onSelect} onAudition={onAudition} />);
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  return { onSelect, onAudition };
}

async function click(button: HTMLButtonElement) {
  await act(async () => { button.click(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}

beforeEach(() => {
  // A part that was never exported has no receipt: that is the default here,
  // and the joins tests opt in to one.
  vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue(null);
});

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

describe("QCPanel", () => {
  it("never fetches on mount and offers both checks", async () => {
    const fetchSpy = vi.spyOn(qcApi, "fetchQc").mockResolvedValue(sourceReport);
    await renderPanel();
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(buttons("editor.qc.checkSource").length).toBe(1);
    expect(buttons("editor.qc.checkExport").length).toBe(1);
    expect(container.textContent).toContain("editor.qc.idle");
  });

  it("disables the export check when no export is available", async () => {
    await renderPanel({ editedAvailable: false });
    expect(buttons("editor.qc.checkExport")[0].disabled).toBe(true);
    expect(buttons("editor.qc.checkSource")[0].disabled).toBe(false);
    expect(container.textContent).toContain("editor.qc.exportUnavailable");
  });

  it("disables both checks while the editor is busy", async () => {
    await renderPanel({ disabled: true });
    expect(buttons("editor.qc.checkSource")[0].disabled).toBe(true);
    expect(buttons("editor.qc.checkExport")[0].disabled).toBe(true);
  });

  it("shows a loading state while measuring", async () => {
    let release: (report: QcReport) => void = () => {};
    vi.spyOn(qcApi, "fetchQc").mockReturnValue(new Promise<QcReport>(resolve => { release = resolve; }));
    await renderPanel();
    await act(async () => { buttons("editor.qc.checkSource")[0].click(); });
    expect(container.querySelector('[role="status"]')?.textContent).toBe("editor.qc.loading");
    await act(async () => { release(sourceReport); await new Promise(resolve => setTimeout(resolve, 0)); });
    expect(container.querySelector('[role="status"]')).toBeNull();
  });

  it("renders every metric with a fixed-precision value, a target and a status", async () => {
    const fetchSpy = vi.spyOn(qcApi, "fetchQc").mockResolvedValue(sourceReport);
    await renderPanel();
    await click(buttons("editor.qc.checkSource")[0]);
    expect(fetchSpy).toHaveBeenCalledWith("ep1", "part1", "source");

    expect(cells("loudness")[1]).toBe("-16.4");
    expect(cells("loudness")[2]).toBe("editor.qc.targetLoudness[value=-16.0]");
    expect(cells("loudness")[3]).toBe("editor.qc.pass");
    expect(metric("loudness").querySelector(".status-dot")?.className).toContain("green");

    expect(cells("truePeak")[1]).toBe("-1.1");
    expect(cells("truePeak")[2]).toBe("editor.qc.targetPeak[value=-1.0]");
    expect(cells("range")[1]).toBe("6.2");
    expect(cells("clipped")[1]).toBe("0");
    expect(cells("rms")[1]).toBe("-19.8");
    expect(container.textContent).toContain("editor.qc.compliant");
    expect(container.textContent).toContain("editor.qc.analyzed[variant=editor.qc.variant.source,filename=part1.clean.wav]");
  });

  it("marks unknown measurements muted instead of passing them", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue({ ...sourceReport, integrated_loudness_lufs: null, clipped_samples: null });
    await renderPanel();
    await click(buttons("editor.qc.checkSource")[0]);
    expect(cells("loudness")[1]).toBe("editor.qc.unknown");
    expect(metric("loudness").querySelector(".status-dot")?.className).toContain("muted");
    expect(cells("clipped")[1]).toBe("editor.qc.unknown");
  });

  it("fails loudness, true peak and clipping when the export is outside target", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue(editedReport);
    await renderPanel();
    await click(buttons("editor.qc.checkExport")[0]);
    expect(cells("loudness")[3]).toBe("editor.qc.fail");
    expect(metric("truePeak").querySelector(".status-dot")?.className).toContain("red");
    expect(cells("clipped")[1]).toBe("12");
    expect(cells("clipped")[3]).toBe("editor.qc.fail");
    expect(container.textContent).toContain("editor.qc.notCompliant");
  });

  it("lists warnings", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue(editedReport);
    await renderPanel();
    await click(buttons("editor.qc.checkExport")[0]);
    expect(container.textContent).toContain("editor.qc.warnings");
    expect(container.textContent).toContain("Integrated loudness is outside the target tolerance");
  });

  it("selects a silence span when its row is clicked", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue(sourceReport);
    const { onSelect } = await renderPanel();
    await click(buttons("editor.qc.checkSource")[0]);
    const span = container.querySelector(".qc-span") as HTMLButtonElement;
    expect(span.textContent).toContain("editor.qc.silenceSpan[duration=3.8]");
    await act(async () => { span.click(); });
    expect(onSelect).toHaveBeenCalledWith({ start: 41.5, end: 45.25 });
  });

  it("says when no long silence was found", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue({ ...sourceReport, silence_spans: [] });
    await renderPanel();
    await click(buttons("editor.qc.checkSource")[0]);
    expect(container.textContent).toContain("editor.qc.silenceEmpty");
    expect(container.querySelector(".qc-span")).toBeNull();
  });

  it("shows export freshness only for the export check", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue(sourceReport);
    await renderPanel();
    await click(buttons("editor.qc.checkSource")[0]);
    expect(container.textContent).not.toContain("editor.qc.freshness");
  });

  it("reports a stale export with the mismatched artifact names", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue(editedReport);
    await renderPanel();
    await click(buttons("editor.qc.checkExport")[0]);
    expect(container.textContent).toContain("editor.qc.freshness.stale[names=editor.qc.mismatch.plan · editor.qc.mismatch.source]");
    expect(container.textContent).toContain("editor.qc.receiptHint");
  });

  it("reports a current export in green", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue({ ...editedReport, render_receipt: { status: "current", mismatches: [] } });
    await renderPanel();
    await click(buttons("editor.qc.checkExport")[0]);
    expect(container.textContent).toContain("editor.qc.freshness.current");
  });

  it("reports an unverified export with its reason", async () => {
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue({ ...editedReport, render_receipt: { status: "unverified", reason: "Unknown receipt format" } });
    await renderPanel();
    await click(buttons("editor.qc.checkExport")[0]);
    expect(container.textContent).toContain("editor.qc.freshness.unverified[reason=Unknown receipt format]");
  });

  it("shows a fetch failure in an alert and keeps no stale report", async () => {
    vi.spyOn(qcApi, "fetchQc").mockRejectedValue(new Error("404 export missing"));
    await renderPanel();
    await click(buttons("editor.qc.checkExport")[0]);
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("404 export missing");
    expect(container.querySelector(".qc-table")).toBeNull();
  });
});

describe("QCPanel loudness", () => {
  it("measures nothing until asked, then keeps the series", async () => {
    const fetchSeries = vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue(series);
    vi.spyOn(qcApi, "fetchQc").mockResolvedValue(sourceReport);
    await renderPanel();
    expect(fetchSeries).not.toHaveBeenCalled();
    expect(container.textContent).toContain("editor.qc.loudness.idle");
    expect(container.querySelector(".qc-loudness-canvas")).toBeNull();

    // A QC check is a different measurement: it must not pull the series in.
    await click(buttons("editor.qc.checkSource")[0]);
    expect(fetchSeries).not.toHaveBeenCalled();

    await measureLoudness();
    expect(fetchSeries).toHaveBeenCalledWith("ep1", "part1", "source");
    expect(container.querySelector(".qc-loudness-canvas")).not.toBeNull();
  });

  it("renders the four-cell stat row from the series", async () => {
    vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue(series);
    await renderPanel();
    await measureLoudness();
    expect(stat("integrated")).toBe("-16.5");
    expect(stat("lra")).toBe("5.8");
    expect(stat("truePeak")).toBe("-0.4");
    // The delta is measured against the target the server reported.
    expect(stat("delta")).toBe("-0.5");
    // One window went over the -1 dBTP ceiling, and the line says so.
    expect(container.querySelector(".qc-loudness-stats")?.getAttribute("data-overshoots")).toBe("1");
    expect(container.textContent).toContain("editor.qc.loudness.overshoots[count=1,ceiling=-1.0]");
  });

  // Finding 3: the chart collapses a run of overshooting windows that share a
  // pixel column into one tick, and its width depends on the viewport. The
  // sentence counts windows in the series, so 40 consecutive overshoots never
  // read as "1".
  it("counts every overshooting window, not the ticks the chart collapses", async () => {
    const run: LoudnessSeries = {
      ...series,
      // Forty windows 10 ms apart inside a 40 s part: a handful of pixels on
      // any width, so the ticks collapse; the count must not.
      points: Array.from({ length: 40 }, (_, index) => ({ t: 10 + index * 0.01, m: -14, s: -14, i: -15, tp: -0.2 }))
        .concat([{ t: 30, m: -18, s: -18, i: -16, tp: -4 }, { t: 40, m: -18, s: -18, i: -16, tp: Number.NaN }]),
    };
    vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue(run);
    await renderPanel();
    await measureLoudness();
    expect(container.querySelector(".qc-loudness-stats")?.getAttribute("data-overshoots")).toBe("40");
    expect(container.textContent).toContain("editor.qc.loudness.overshoots[count=40,ceiling=-1.0]");
  });

  // Finding 4: the transport plays the source, so a click on a chart measured
  // on the export would land minutes away once cuts are applied.
  it("seeks from a source chart only, never from the edited one", async () => {
    vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue(series);
    const onSeek = vi.fn();
    await renderPanel({ onSeek, editedAvailable: true });
    await measureLoudness();
    expect(container.querySelector(".qc-loudness-canvas")?.getAttribute("data-seekable")).toBe("true");
    expect(container.querySelector(".qc-loudness-legend")?.textContent).toContain("editor.qc.loudness.seekHint");

    const select = container.querySelector('[aria-label="editor.qc.loudness.variant"]') as HTMLSelectElement;
    await act(async () => {
      select.value = "edited";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await measureLoudness();
    const canvas = container.querySelector(".qc-loudness-canvas") as HTMLCanvasElement;
    expect(canvas.getAttribute("data-seekable")).toBe("false");
    // The copy does not promise a seek the chart will not do.
    expect(container.querySelector(".qc-loudness-legend")?.textContent).not.toContain("editor.qc.loudness.seekHint");
    await act(async () => { canvas.click(); });
    expect(onSeek).not.toHaveBeenCalled();
  });

  it("reports an unmeasurable integrated value instead of a delta", async () => {
    vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue({ ...series, integrated: null, lra: null, true_peak: null });
    await renderPanel();
    await measureLoudness();
    expect(stat("integrated")).toBe("editor.qc.unknown");
    expect(stat("delta")).toBe("editor.qc.unknown");
  });

  it("measures the export when the variant is switched, and forgets the source series", async () => {
    const fetchSeries = vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue(series);
    await renderPanel();
    await measureLoudness();
    expect(container.querySelector(".qc-loudness-canvas")).not.toBeNull();
    const select = container.querySelector('[aria-label="editor.qc.loudness.variant"]') as HTMLSelectElement;
    await act(async () => {
      select.value = "edited";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    // The chart on screen described the source: it goes with the choice.
    expect(container.querySelector(".qc-loudness-canvas")).toBeNull();
    await measureLoudness();
    expect(fetchSeries).toHaveBeenLastCalledWith("ep1", "part1", "edited");
  });

  it("offers the export variant only once an export exists", async () => {
    await renderPanel({ editedAvailable: false });
    const select = container.querySelector('[aria-label="editor.qc.loudness.variant"]') as HTMLSelectElement;
    expect((select.querySelector('option[value="edited"]') as HTMLOptionElement).disabled).toBe(true);
    expect((select.querySelector('option[value="source"]') as HTMLOptionElement).disabled).toBe(false);
  });

  it("says when the measurement came back empty, and shows a failure as an alert", async () => {
    vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue({ ...series, points: [] });
    await renderPanel();
    await measureLoudness();
    expect(container.textContent).toContain("editor.qc.loudness.empty");
    expect(container.querySelector(".qc-loudness-canvas")).toBeNull();

    vi.spyOn(qcApi, "fetchLoudness").mockRejectedValue(new Error("404 export missing"));
    await measureLoudness();
    expect(container.querySelector('.qc-loudness [role="alert"]')?.textContent).toBe("404 export missing");
    expect(container.querySelector(".qc-loudness-stats")).toBeNull();
  });

  it("names the dual-mono compensation when the server applied it", async () => {
    vi.spyOn(qcApi, "fetchLoudness").mockResolvedValue({ ...series, target_i: -19, dual_mono_compensated: true });
    await renderPanel();
    await measureLoudness();
    expect(container.textContent).toContain("editor.qc.loudness.dualMono");
  });

  it("is disabled while the editor is busy", async () => {
    await renderPanel({ disabled: true });
    expect(buttons("editor.qc.loudness.measure")[0].disabled).toBe(true);
  });
});

describe("QCPanel joins", () => {
  const joinRows = (): HTMLElement[] => Array.from(container.querySelectorAll(".qc-joins-list li"));

  it("reads the last receipt once without any measurement and says when there is none", async () => {
    const fetchJoins = vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue(null);
    const fetchQc = vi.spyOn(qcApi, "fetchQc").mockResolvedValue(sourceReport);
    await renderPanel();
    expect(fetchJoins).toHaveBeenCalledTimes(1);
    expect(fetchJoins).toHaveBeenCalledWith("ep1", "part1");
    expect(fetchQc).not.toHaveBeenCalled();
    expect(container.textContent).toContain("editor.qc.joinsEmpty");
    expect(joinRows()).toHaveLength(0);
  });

  it("lists listen-first: flagged and low-scoring joins before the clean ones", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({
      joins: [
        join({ cut_id: "clean-1", requested: [10, 12], score: 0.94 }),
        join({ cut_id: "flagged-1", requested: [30, 31], score: 0.88, flags: ["click"] }),
        join({ cut_id: "clean-2", requested: [5, 6], score: 0.71 }),
        join({ cut_id: "low-1", requested: [50, 52], score: 0.41 }),
      ],
    });
    await renderPanel();
    expect(joinRows().map(row => row.dataset.join)).toEqual(["flagged-1", "low-1", "clean-2", "clean-1"]);
  });

  it("shows the score as a bar and a number, and an unscored join as such", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({
      joins: [join({ cut_id: "scored", score: 0.82 }), join({ cut_id: "unscored", requested: [20, 21], score: null })],
    });
    await renderPanel();
    const [scored, unscored] = joinRows();
    expect(scored.querySelector(".qc-score .mono")?.textContent).toBe("0.82");
    expect((scored.querySelector(".qc-score-bar i") as HTMLElement).style.width).toBe("82%");
    expect(scored.querySelector(".status-dot")?.className).toContain("green");
    expect(unscored.querySelector(".qc-score .mono")?.textContent).toBe("editor.qc.joinUnscored");
    expect(unscored.querySelector(".status-dot")?.className).toContain("muted");
  });

  it("marks a flagged join amber and titles the dot with every flag", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({
      joins: [join({ cut_id: "flagged", score: 0.9, flags: ["click", "level_jump", "future_flag"] })],
    });
    await renderPanel();
    const dot = joinRows()[0].querySelector("[data-flags]") as HTMLElement;
    expect(dot.className).toContain("amber");
    expect(dot.dataset.flags).toBe("click level_jump future_flag");
    // Unknown flags are shown as the backend wrote them, never dropped.
    expect(dot.title).toBe("editor.qc.joinFlag.click · editor.qc.joinFlag.level_jump · future_flag");
  });

  it("selects the cut and auditions it when a join row is clicked", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({ joins: [join({ cut_id: "cut-7", requested: [12.5, 14.25], score: 0.4 })] });
    const { onSelect, onAudition } = await renderPanel();
    await act(async () => { (joinRows()[0].querySelector(".qc-span") as HTMLButtonElement).click(); });
    expect(onSelect).toHaveBeenCalledWith({ start: 12.5, end: 14.25 }, "cut-7");
    expect(onAudition).toHaveBeenCalledWith("cut", "cut-7");
  });

  it("never auditions a join that belongs to no plan item", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({ joins: [join({ cut_id: null, kind: "filler", requested: [3, 3.4], score: 0.5 })] });
    const { onSelect, onAudition } = await renderPanel();
    await act(async () => { (joinRows()[0].querySelector(".qc-span") as HTMLButtonElement).click(); });
    expect(onSelect).toHaveBeenCalledWith({ start: 3, end: 3.4 }, undefined);
    expect(onAudition).not.toHaveBeenCalled();
  });

  it("never auditions a join whose cut has left the draft", async () => {
    // The receipt outlives the plan: this join was measured on an export, then
    // its cut was deleted. Auditioning it would 404 into the error banner.
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({ joins: [join({ cut_id: "gone-1", requested: [12.5, 14.25], score: 0.4 })] });
    const { onSelect, onAudition } = await renderPanel({ auditionable: (itemId: string) => itemId !== "gone-1" });
    await act(async () => { (joinRows()[0].querySelector(".qc-span") as HTMLButtonElement).click(); });
    expect(onSelect).toHaveBeenCalledWith({ start: 12.5, end: 14.25 }, undefined);
    expect(onAudition).not.toHaveBeenCalled();
  });

  it("marks a flagged join amber even when the receipt scored nothing", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockResolvedValue({ joins: [join({ cut_id: "flagged", score: null, flags: ["click"] })] });
    await renderPanel();
    expect(joinRows()[0].querySelector(".status-dot")?.className).toContain("amber");
    // Nothing was measured, so the hint about the last export's scores is out.
    expect(container.textContent).not.toContain("editor.qc.joinsHint");
  });

  it("reports a joins failure without hiding the rest of the panel", async () => {
    vi.spyOn(splicesApi, "fetchLastJoins").mockRejectedValue(new Error("500 receipt unreadable"));
    await renderPanel();
    expect(container.querySelector(".qc-joins [role=\"alert\"]")?.textContent).toBe("500 receipt unreadable");
    expect(buttons("editor.qc.checkSource")[0].disabled).toBe(false);
  });
});
