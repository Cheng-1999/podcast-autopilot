// @vitest-environment jsdom
// T-0026-P4: dashboard surfacing of live progress data (percent / substep)
// for a running stage. Covers StageGrid (per-part-stage cell) and StatusBar
// (whole-job elapsed counter + active stage substep).
import React from "react";
import ReactDOM from "react-dom/client";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, it, expect } from "vitest";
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
