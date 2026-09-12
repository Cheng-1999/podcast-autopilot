// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../src/api/client";
import type { JobEventPayload, JobStateResponse } from "../src/api/types";
import { cutlistUrl, startExportJob, startPreviewJob, useRenderJob, type RenderJobHandle } from "../src/editor/renderJobs";
import { clearActiveRender, getActiveRender, setActiveRender } from "../src/api/activeRender";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function jobState(overrides: Partial<JobStateResponse> = {}): JobStateResponse {
  return {
    id: "job-1", episode_id: "ep1", profile: "default", model: "small", force: false, skip: [],
    status: "queued", error: null, created_at: 0, started_at: null, finished_at: null,
    log_path: null, event_count: 0, kind: "render",
    ...overrides,
  };
}

const doneResult = {
  mode: "preview" as const, part: "voice", path: "out/ep1/parts/voice/previews/job-1.wav",
  url: "/api/media/ep1/parts/voice/previews/job-1.wav", duration_s: 58.5, joins_flagged: 2,
};

let root: ReturnType<typeof createRoot>;
let container: HTMLDivElement;
let handle: RenderJobHandle;
let emit: (payload: JobEventPayload) => void;
let close: ReturnType<typeof vi.fn>;

function Host({ pollMs }: { pollMs: number }) {
  handle = useRenderJob(pollMs);
  return null;
}

async function mount(pollMs = 10_000) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root.render(<Host pollMs={pollMs} />); });
}

async function settle(ms = 0) {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, ms)); });
}

/** Waits for a state the hook reaches on its own schedule (a poll), without
 * pinning the test to one interval on a loaded machine. */
async function until(ready: () => boolean, timeoutMs = 3000) {
  const deadline = Date.now() + timeoutMs;
  while (!ready() && Date.now() < deadline) await settle(10);
  expect(ready()).toBe(true);
}

beforeEach(() => {
  close = vi.fn();
  emit = () => { throw new Error("no subscriber yet"); };
  vi.spyOn(client, "createJobEventSource").mockImplementation((_jobId, onEvent) => {
    emit = payload => act(() => onEvent(payload));
    return close;
  });
});

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

describe("useRenderJob", () => {
  it("starts queued, runs on progress events and finishes with the job result", async () => {
    const fetchJob = vi.spyOn(client, "fetchJob").mockResolvedValue(jobState());
    await mount();
    await act(async () => { handle.start("job-1", "preview"); });
    expect(handle.status).toBe("queued");
    expect(handle.active).toBe(true);
    expect(handle.mode).toBe("preview");
    await settle();

    emit({ seq: 1, event: "job_started" });
    expect(handle.status).toBe("running");
    emit({ seq: 2, event: "progress", stage: "render", part: "voice", progress: 0.42 });
    expect(handle.progress).toBeCloseTo(0.42);

    fetchJob.mockResolvedValue(jobState({ status: "done", result: doneResult }));
    emit({ seq: 3, event: "job_finished" });
    await settle();
    expect(handle.status).toBe("done");
    expect(handle.progress).toBe(1);
    expect(handle.result?.url).toBe(doneResult.url);
    expect(handle.active).toBe(false);
    // A finished job stops costing anything: the stream is closed, the poll
    // timer with it.
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("publishes the live render to the status bar and retires it when it ends", async () => {
    const fetchJob = vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    await mount();
    expect(getActiveRender()).toBeNull();
    await act(async () => { handle.start("job-1", "preview", "voice"); });
    await settle();
    expect(getActiveRender()).toMatchObject({ jobId: "job-1", part: "voice", mode: "preview", progress: null });

    emit({ seq: 1, event: "progress", stage: "render", part: "voice", progress: 0.42 });
    await settle();
    expect(getActiveRender()?.progress).toBeCloseTo(0.42);

    // The status bar's Stop is the editor's Cancel: the same job, ended once.
    const cancel = vi.spyOn(client, "cancelJob").mockResolvedValue(jobState({ status: "cancelled" }));
    await act(async () => { getActiveRender()!.cancel(); });
    await settle();
    expect(cancel).toHaveBeenCalledWith("job-1");
    expect(getActiveRender()).toBeNull();

    // A finished render leaves no row behind either.
    fetchJob.mockResolvedValue(jobState({ id: "job-2", status: "running" }));
    await act(async () => { handle.start("job-2", "export", "intro"); });
    await settle();
    expect(getActiveRender()).toMatchObject({ jobId: "job-2", part: "intro", mode: "export" });
    fetchJob.mockResolvedValue(jobState({ id: "job-2", status: "done", result: { ...doneResult, mode: "export" } }));
    emit({ seq: 2, event: "job_finished" });
    await settle();
    expect(getActiveRender()).toBeNull();
  });

  it("clears the status-bar row when the editor unmounts mid-render", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    await mount();
    await act(async () => { handle.start("job-1", "preview", "voice"); });
    await settle();
    expect(getActiveRender()).not.toBeNull();
    act(() => root.unmount());
    expect(getActiveRender()).toBeNull();
    container.remove();
    // The afterEach unmount must not double-unmount this root.
    root = undefined as unknown as ReturnType<typeof createRoot>;
  });

  // Finding 8: an idle hook used to clear whichever render was published,
  // because a reset drops the job id before the effect runs. It now retires
  // the id it published and nothing else -- and still retires its own row
  // when a refused cancel resets it mid-render.
  it("retires only the render it published", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    await mount();

    // An idle hook: another publisher's row survives its effects.
    const foreign = { jobId: "job-elsewhere", part: "outro", mode: "export" as const, progress: 0.5, cancel: vi.fn() };
    setActiveRender(foreign);
    await settle();
    expect(getActiveRender()).toMatchObject({ jobId: "job-elsewhere" });
    act(() => root.unmount());
    expect(getActiveRender()).toMatchObject({ jobId: "job-elsewhere" });
    container.remove();
    root = undefined as unknown as ReturnType<typeof createRoot>;
    clearActiveRender("job-elsewhere");

    // Its own row, dropped by a reset that clears the job id first.
    await mount();
    await act(async () => { handle.start("job-1", "preview", "voice"); });
    await settle();
    expect(getActiveRender()).toMatchObject({ jobId: "job-1" });
    await act(async () => { handle.reset(); });
    await settle();
    expect(getActiveRender()).toBeNull();
  });

  it("reports a failed job with the server's reason", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "failed", error: "ffmpeg exited 1" }));
    await mount();
    await act(async () => { handle.start("job-1", "preview"); });
    await settle();
    expect(handle.status).toBe("failed");
    expect(handle.error).toBe("ffmpeg exited 1");
    expect(handle.active).toBe(false);
    expect(handle.result).toBeNull();
  });

  it("cancels through the job endpoint and stops following the job", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    const cancel = vi.spyOn(client, "cancelJob").mockResolvedValue(jobState({ status: "cancelled" }));
    await mount();
    await act(async () => { handle.start("job-1", "export"); });
    await settle();
    expect(handle.status).toBe("running");
    await act(async () => { handle.cancel(); });
    await settle();
    expect(cancel).toHaveBeenCalledWith("job-1");
    expect(handle.status).toBe("cancelled");
    expect(handle.active).toBe(false);
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("finishes from polling when no event arrives", async () => {
    const fetchJob = vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    await mount(10);
    await act(async () => { handle.start("job-1", "preview"); });
    await settle();
    expect(handle.status).toBe("running");
    fetchJob.mockResolvedValue(jobState({ status: "done", result: doneResult }));
    await until(() => handle.status === "done");
    expect(handle.result?.joins_flagged).toBe(2);
  });

  it("closes the event stream and the poll timer when the editor unmounts", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    await mount(10);
    await act(async () => { handle.start("job-1", "preview"); });
    await settle();
    const polls = vi.mocked(client.fetchJob).mock.calls.length;
    act(() => root.unmount());
    await new Promise(resolve => setTimeout(resolve, 40));
    expect(close).toHaveBeenCalledTimes(1);
    expect(vi.mocked(client.fetchJob).mock.calls.length).toBe(polls);
    root = undefined as unknown as ReturnType<typeof createRoot>;
  });

  it("gives up on a job whose polls keep failing instead of waiting forever", async () => {
    // The dashboard server went away mid-render: every read fails and no job
    // status ever arrives. A hook that kept waiting would leave Render and
    // Export disabled until the page was reloaded.
    vi.spyOn(client, "fetchJob").mockRejectedValue(new Error("Failed to fetch"));
    await mount(10);
    await act(async () => { handle.start("job-1", "preview"); });
    await until(() => !handle.active);
    expect(handle.status).toBe("failed");
    expect(handle.error).toBe("Failed to fetch");
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("keeps following a job across a single failed poll", async () => {
    const fetchJob = vi.spyOn(client, "fetchJob")
      .mockRejectedValueOnce(new Error("Failed to fetch"))
      .mockResolvedValue(jobState({ status: "running" }));
    await mount(10);
    await act(async () => { handle.start("job-1", "preview"); });
    await until(() => handle.status === "running");
    expect(handle.active).toBe(true);
    // And the failure count resets: a later run of failures still has to be
    // consecutive to end the job.
    fetchJob.mockResolvedValue(jobState({ status: "done", result: doneResult }));
    await until(() => handle.status === "done");
  });

  it("returns to idle when the cancel itself is refused, so the buttons come back", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    vi.spyOn(client, "cancelJob").mockRejectedValue(new Error("404 job not found"));
    await mount();
    await act(async () => { handle.start("job-1", "export"); });
    await settle();
    await act(async () => { handle.cancel(); });
    await settle();
    expect(handle.status).toBe("idle");
    expect(handle.active).toBe(false);
    expect(handle.jobId).toBeNull();
    // The reason is kept: the editor shows it instead of failing silently.
    expect(handle.error).toBe("404 job not found");
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("reset returns the hook to idle", async () => {
    vi.spyOn(client, "fetchJob").mockResolvedValue(jobState({ status: "running" }));
    await mount();
    await act(async () => { handle.start("job-1", "preview"); });
    await settle();
    await act(async () => { handle.reset(); });
    expect(handle.status).toBe("idle");
    expect(handle.jobId).toBeNull();
    expect(close).toHaveBeenCalledTimes(1);
  });
});

describe("render job requests", () => {
  const items = [{ id: "keep", kind: "keep", start: 0, end: 60, reason: "", enabled: true }];

  it("asks for an async preview and returns the job id on 202", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ job_id: "job-9" }), {
      status: 202, headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const started = await startPreviewJob("ep 1", "voice", "rev1", items, { crossfade_curve: "tri" });
    expect(started).toEqual({ jobId: "job-9", blob: null });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/episodes/ep%201/parts/voice/editor/preview");
    expect((init.headers as Record<string, string>).Prefer).toBe("respond-async");
    expect(JSON.parse(init.body as string)).toEqual({ revision: "rev1", items, render: { crossfade_curve: "tri" } });
    vi.unstubAllGlobals();
  });

  it("reads the job id from a JSON body even when a proxy normalises 202 to 200", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ job_id: "job-9" }), {
      status: 200, headers: { "Content-Type": "application/json" },
    })));
    // The blob path here would hand the player an object URL over JSON.
    expect(await startPreviewJob("ep1", "voice", "rev1", items)).toEqual({ jobId: "job-9", blob: null });
    vi.unstubAllGlobals();
  });

  it("keeps the synchronous path when an older server answers 200 with audio", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("RIFF", { status: 200, headers: { "Content-Type": "audio/wav" } })));
    const started = await startPreviewJob("ep1", "voice", "rev1", items);
    expect(started.jobId).toBeNull();
    expect(await started.blob?.text()).toBe("RIFF");
    vi.unstubAllGlobals();
  });

  it("reports the server's reason when an export is refused", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Plan changed" }), { status: 409 })));
    await expect(startExportJob("ep1", "voice", "rev1")).rejects.toThrow("Plan changed");
    vi.unstubAllGlobals();
  });

  it("builds cut list URLs the browser can download directly", () => {
    expect(cutlistUrl("ep 1", "voice", "json")).toBe("/api/episodes/ep%201/parts/voice/cutlist?format=json");
    expect(cutlistUrl("ep1", "voice", "edl")).toBe("/api/episodes/ep1/parts/voice/cutlist?format=edl");
  });
});
