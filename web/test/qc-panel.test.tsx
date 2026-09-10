// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { QCPanel } from "../src/editor/QCPanel";
import type { QcReport } from "../src/editor/qcApi";
import * as qcApi from "../src/editor/qcApi";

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

function buttons(text: string): HTMLButtonElement[] {
  return Array.from(container.querySelectorAll("button")).filter(b => b.textContent === text);
}

function metric(key: string): HTMLTableRowElement {
  return container.querySelector(`[data-metric="${key}"]`) as HTMLTableRowElement;
}

function cells(key: string): string[] {
  return Array.from(metric(key).querySelectorAll("td")).map(td => td.textContent ?? "");
}

async function renderPanel(props: Partial<Parameters<typeof QCPanel>[0]> = {}) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const onSelect = props.onSelect ?? vi.fn();
  await act(async () => {
    root.render(<QCPanel id="ep1" part="part1" disabled={false} editedAvailable {...props} onSelect={onSelect} />);
  });
  return { onSelect };
}

async function click(button: HTMLButtonElement) {
  await act(async () => { button.click(); });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}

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
