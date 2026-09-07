// @vitest-environment jsdom
// T-0026-P4-F2: regression for the StrictMode double-invoke bug where the
// active-job progress SSE subscription in App.tsx was closed by the
// dev-mode mount/cleanup/remount cycle and never reopened, leaving
// StatusBar stuck showing no live progress.
import React from "react";
import ReactDOM from "react-dom/client";
import { act } from "react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, it, expect, afterEach, vi } from "vitest";
import { LocaleContext, getMessage, interpolate } from "../src/i18n";
import type { MessageKey } from "../src/i18n/messages";
import type { EpisodeSummary, HealthResponse } from "../src/api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../src/api/client", () => ({
  fetchHealth: vi.fn(),
  fetchEpisodes: vi.fn(),
  fetchJob: vi.fn(),
  createJobEventSource: vi.fn(),
}));

import { fetchHealth, fetchEpisodes, fetchJob, createJobEventSource } from "../src/api/client";
import { App } from "../src/App";

function t(key: MessageKey, params?: Record<string, string | number>) {
  return interpolate(getMessage("en", key), params);
}

const HEALTH: HealthResponse = {
  ffmpeg: "/usr/bin/ffmpeg",
  ffprobe: "/usr/bin/ffprobe",
  ffmpeg_ok: true,
  whisper_models: { small: true, medium: true, "large-v3": true },
  free_disk_gb: 100,
};

const RUNNING_EPISODE: EpisodeSummary = {
  id: "ep1",
  path: "ep1",
  example: false,
  title: "Ep 1",
  episode: 1,
  parts: ["part1.wav"],
  status: "running",
  last_run_time: Date.now() / 1000,
  final_mp3: null,
  duration: null,
  lufs: null,
  job_id: "job-abc",
};

let container: HTMLDivElement | null = null;
let root: ReactDOM.Root | null = null;

afterEach(() => {
  if (root) act(() => root!.unmount());
  if (container) container.remove();
  root = null;
  container = null;
  vi.clearAllMocks();
});

async function flush() {
  for (let i = 0; i < 5; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

describe("App active-job SSE subscription under StrictMode", () => {
  it("leaves the progress subscription open after the dev-mode mount/cleanup/remount cycle", async () => {
    vi.mocked(fetchHealth).mockResolvedValue(HEALTH);
    vi.mocked(fetchEpisodes).mockResolvedValue([RUNNING_EPISODE]);
    vi.mocked(fetchJob).mockResolvedValue({
      id: "job-abc", episode_id: "ep1", status: "running",
      last_activity_at: new Date(Date.now() - 360000).toISOString(),
      profile: "default", model: "small", force: false, skip: [], error: null,
      created_at: 0, started_at: Date.now() / 1000 - 600, finished_at: null,
      log_path: null, event_count: 1,
    });

    const closeFns: Array<() => void> = [];
    vi.mocked(createJobEventSource).mockImplementation(() => {
      const close = vi.fn();
      closeFns.push(close);
      return close;
    });

    container = document.createElement("div");
    document.body.appendChild(container);
    root = ReactDOM.createRoot(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const localeValue = { locale: "en" as const, setLocale: () => {}, t };

    act(() => {
      root!.render(
        React.createElement(
          React.StrictMode,
          null,
          React.createElement(
            QueryClientProvider,
            { client: queryClient },
            React.createElement(
              LocaleContext.Provider,
              { value: localeValue },
              React.createElement(MemoryRouter, { initialEntries: ["/episodes"] }, React.createElement(App))
            )
          )
        )
      );
    });

    await flush();

    expect(vi.mocked(createJobEventSource)).toHaveBeenCalledWith("job-abc", expect.any(Function));

    const openCount = closeFns.length;
    const closedCount = closeFns.filter((fn) => vi.mocked(fn).mock.calls.length > 0).length;
    // StrictMode's simulated mount/cleanup/remount must net out to exactly
    // one live connection: every extra open has a matching close, and the
    // final open is never closed.
    expect(openCount - closedCount).toBe(1);
    expect(fetchJob).toHaveBeenCalledWith("job-abc");
    expect(container.textContent).toContain("No update in 6m — may be stalled");
    act(() => {
      queryClient.setQueryData(["job", "job-abc"], {
        ...queryClient.getQueryData(["job", "job-abc"]),
        last_activity_at: new Date().toISOString(),
      });
    });
    await flush();
    expect(container.querySelector('[data-testid="status-bar-stalled"]')).toBeNull();
  });
});
