// @vitest-environment jsdom
// T-0026-P4: dashboard surfacing of live progress data (percent / substep)
// for a running stage. Covers StageGrid (per-part-stage cell) and StatusBar
// (whole-job elapsed counter + active stage substep).
import React from "react";
import ReactDOM from "react-dom/client";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, it, expect, vi } from "vitest";
import { LocaleContext, getMessage, interpolate } from "../src/i18n";
import type { MessageKey } from "../src/i18n/messages";
import { StageGrid } from "../src/components/StageGrid";
import { StatusBar } from "../src/components/StatusBar";
import type { PartStagesMap } from "../src/api/sse";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function localeValue(locale: "en" = "en") {
  return {
    locale,
    setLocale: () => {},
    t: (key: MessageKey, params?: Record<string, string | number>) => interpolate(getMessage(locale, key), params),
  };
}

function mount(children: React.ReactElement) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = ReactDOM.createRoot(container);
  act(() => {
    root.render(
      React.createElement(
        LocaleContext.Provider,
        { value: localeValue() },
        React.createElement(MemoryRouter, null, children)
      )
    );
  });
  return { container, unmount: () => act(() => root.unmount()) };
}

describe("StageGrid live progress", () => {
  it("renders a percent and a progress bar for a running stage with a progress fraction", () => {
    const stagesState: Record<string, PartStagesMap> = {
      part1: {
        transcribe: { status: "running", progress: 0.42, updatedAt: Date.now() },
      },
    };
    const { container, unmount } = mount(
      React.createElement(StageGrid, { parts: [{ stem: "part1" }], stagesState })
    );
    try {
      expect(container.textContent).toContain("42%");
      expect(container.querySelector('[data-testid="stage-progress-bar"]')).not.toBeNull();
    } finally {
      unmount();
    }
  });

  it("renders current/total substep when no fraction is present", () => {
    const stagesState: Record<string, PartStagesMap> = {
      part1: {
        apply: { status: "running", current: 3, total: 12, updatedAt: Date.now() },
      },
    };
    const { container, unmount } = mount(
      React.createElement(StageGrid, { parts: [{ stem: "part1" }], stagesState })
    );
    try {
      expect(container.textContent).toContain("3/12");
      expect(container.querySelector('[data-testid="stage-progress-bar"]')).not.toBeNull();
    } finally {
      unmount();
    }
  });

  it("falls back to the static running label when no progress data is reported", () => {
    const stagesState: Record<string, PartStagesMap> = {
      part1: {
        "plan-fillers": { status: "running", updatedAt: Date.now() },
      },
    };
    const { container, unmount } = mount(
      React.createElement(StageGrid, { parts: [{ stem: "part1" }], stagesState })
    );
    try {
      expect(container.textContent).toContain("running...");
      expect(container.querySelector('[data-testid="stage-progress-bar"]')).toBeNull();
    } finally {
      unmount();
    }
  });
});

describe("StatusBar live progress", () => {
  it.each([
    [360, "running", true],
    [30, "running", false],
    [360, "done", false],
    [360, "failed", false],
    [360, "cancelled", false],
    [360, "queued", false],
  ])("heartbeat age %is with status %s: stalled=%s", (age, status, expected) => {
    const { container, unmount } = mount(React.createElement(StatusBar, {
      activeJob: { id: "job1", episodeId: "ep1", status,
        lastActivityAt: new Date(Date.now() - age * 1000).toISOString(),
        stage: "transcribe", stageProgress: 0.42 },
    }));
    try {
      expect(!!container.querySelector('[data-testid="status-bar-stalled"]')).toBe(expected);
      if (expected) expect(container.textContent).toContain("No update in 6m — may be stalled");
    } finally { unmount(); }
  });

  it("becomes stale as time passes without another render from the parent", () => {
    vi.useFakeTimers();
    const { container, unmount } = mount(React.createElement(StatusBar, {
      activeJob: { id: "job1", episodeId: "ep1", status: "running",
        lastActivityAt: new Date(Date.now() - 299000).toISOString() },
    }));
    try {
      expect(container.querySelector('[data-testid="status-bar-stalled"]')).toBeNull();
      act(() => vi.advanceTimersByTime(1000));
      expect(container.textContent).toContain("No update in 5m — may be stalled");
    } finally { unmount(); vi.useRealTimers(); }
  });

  it.each([undefined, "invalid"])("does not infer stalling from an unavailable heartbeat (%s)", (lastActivityAt) => {
    const { container, unmount } = mount(React.createElement(StatusBar, {
      activeJob: { id: "job1", episodeId: "ep1", status: "running", lastActivityAt },
    }));
    try { expect(container.querySelector('[data-testid="status-bar-stalled"]')).toBeNull(); }
    finally { unmount(); }
  });

  it("shows the active stage's percent alongside the whole-job elapsed counter", () => {
    const { container, unmount } = mount(
      React.createElement(StatusBar, {
        activeJob: {
          id: "job1",
          episodeId: "ep1",
          status: "running",
          startedAt: Date.now() / 1000,
          stage: "render",
          stageProgress: 0.75,
        },
      })
    );
    try {
      const badge = container.querySelector('[data-testid="status-bar-stage-progress"]');
      expect(badge).not.toBeNull();
      expect(badge!.textContent).toContain("render");
      expect(badge!.textContent).toContain("75%");
      // Whole-job elapsed counter is still rendered alongside it.
      expect(container.textContent).toMatch(/\+\d+s/);
    } finally {
      unmount();
    }
  });

  it("shows a current/total substep when there is no fraction", () => {
    const { container, unmount } = mount(
      React.createElement(StatusBar, {
        activeJob: {
          id: "job1",
          episodeId: "ep1",
          status: "running",
          startedAt: Date.now() / 1000,
          stage: "render",
          stageCurrent: 3,
          stageTotal: 12,
        },
      })
    );
    try {
      const badge = container.querySelector('[data-testid="status-bar-stage-progress"]');
      expect(badge).not.toBeNull();
      expect(badge!.textContent).toContain("3/12");
    } finally {
      unmount();
    }
  });

  it("shows a running render as its own row, named by part, with a Stop that cancels it", () => {
    const cancel = vi.fn();
    const { container, unmount } = mount(
      React.createElement(StatusBar, {
        renderJob: { jobId: "job-9", part: "voice", mode: "preview" as const, progress: 0.42, cancel },
      })
    );
    try {
      const row = container.querySelector('[data-testid="status-bar-render"]');
      expect(row).not.toBeNull();
      expect(row!.textContent).toContain("Rendering voice 42%");
      const stop = row!.querySelector("button") as HTMLButtonElement;
      expect(stop.textContent).toBe("Stop render");
      stop.click();
      expect(cancel).toHaveBeenCalledTimes(1);
      // The render is not a pipeline run: the idle badge still describes the
      // server, and no job badge is invented for it.
      expect(container.textContent).toContain("Idle");
    } finally { unmount(); }
  });

  it("reads a render with no progress report yet as 0%", () => {
    const { container, unmount } = mount(
      React.createElement(StatusBar, {
        renderJob: { jobId: "job-9", part: "intro", mode: "export" as const, progress: null, cancel: () => {} },
      })
    );
    try {
      expect(container.querySelector('[data-testid="status-bar-render"]')!.textContent).toContain("Rendering intro 0%");
    } finally { unmount(); }
  });

  // Finding 6: an unbounded part stem widened the whole bar at phone width.
  it("clips a long part stem to keep the bar narrow, keeping the full name in the tooltip", () => {
    const part = "2026-09-12-interview-with-a-very-long-guest-name";
    const { container, unmount } = mount(
      React.createElement(StatusBar, {
        renderJob: { jobId: "job-9", part, mode: "export" as const, progress: 0.5, cancel: () => {} },
      })
    );
    try {
      const row = container.querySelector('[data-testid="status-bar-render"]') as HTMLElement;
      const label = row.querySelector(".mono") as HTMLElement;
      expect(label.textContent).toContain("… 50%");
      expect(label.textContent).not.toContain(part);
      // Short enough that the bar keeps its shape at 390 px.
      expect(label.textContent!.length).toBeLessThanOrEqual(40);
      expect(label.title).toBe(part);
      // The row wears the same pill as the job badge beside it.
      expect(row.style.borderRadius).toBe("var(--radius-max)");
    } finally { unmount(); }
  });

  it("shows no render row when this tab is following no render", () => {
    const { container, unmount } = mount(
      React.createElement(StatusBar, { activeJob: { id: "job1", episodeId: "ep1", status: "running", startedAt: Date.now() / 1000 } })
    );
    try {
      expect(container.querySelector('[data-testid="status-bar-render"]')).toBeNull();
    } finally { unmount(); }
  });

  it("omits the substep badge when the active job has no stage/progress info", () => {
    const { container, unmount } = mount(
      React.createElement(StatusBar, {
        activeJob: { id: "job1", episodeId: "ep1", status: "running", startedAt: Date.now() / 1000 },
      })
    );
    try {
      expect(container.querySelector('[data-testid="status-bar-stage-progress"]')).toBeNull();
    } finally {
      unmount();
    }
  });
});
