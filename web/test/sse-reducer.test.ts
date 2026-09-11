import { describe, it, expect } from "vitest";
import {
  runStateReducer,
  findActiveStage,
  ALL_JOB_STAGES,
  ALL_PART_STAGES,
  ALL_PIPELINE_STAGES,
  INITIAL_RUN_STATE,
  RENDER_STAGES,
  type RunState,
} from "../src/api/sse";

describe("runStateReducer", () => {
  it("initializes stages correctly", () => {
    const state = runStateReducer(INITIAL_RUN_STATE, {
      type: "INIT_STAGES",
      parts: [
        {
          stem: "part1",
          stages: [{ name: "probe", status: "ran", elapsed: 0.8 }],
        },
      ],
      assemblyStatus: "done",
    });

    expect(state.stages["part1"]["probe"]).toEqual({
      status: "ran",
      elapsed: 0.8,
    });
    expect(state.stages["part1"]["clean"]).toEqual({
      status: "pending",
      elapsed: null,
    });
    expect(state.stages["__assemble__"]["assemble"]).toEqual({
      status: "ran",
    });
  });

  it("handles started -> running", () => {
    const startEvent = {
      seq: 1,
      event: "started",
      stage: "probe",
      part: "part1",
    };

    const state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: startEvent,
    });

    expect(state.stages["part1"]["probe"].status).toBe("running");
  });

  it("handles finished -> ran with elapsed", () => {
    // First start
    let state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 1, event: "started", stage: "clean", part: "part1" },
    });
    expect(state.stages["part1"]["clean"].status).toBe("running");

    // Then finish with elapsed
    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: {
        seq: 2,
        event: "finished",
        stage: "clean",
        part: "part1",
        elapsed: 4.25,
      },
    });

    expect(state.stages["part1"]["clean"].status).toBe("ran");
    expect(state.stages["part1"]["clean"].elapsed).toBe(4.25);
  });

  it("handles cached", () => {
    const state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 3, event: "cached", stage: "transcribe", part: "part1" },
    });

    expect(state.stages["part1"]["transcribe"].status).toBe("cached");
  });

  it("handles cancel action and flips running stages to cancelled", () => {
    let state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 1, event: "job_started" },
    });
    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 2, event: "started", stage: "transcribe", part: "part1" },
    });
    expect(state.status).toBe("running");
    expect(state.stages["part1"]["transcribe"].status).toBe("running");

    // Cancel triggered
    state = runStateReducer(state, { type: "CANCEL" });

    expect(state.status).toBe("cancelled");
    expect(state.stages["part1"]["transcribe"].status).toBe("cancelled");
  });

  it("handles job_cancelled SSE event", () => {
    let state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 1, event: "started", stage: "apply", part: "part1" },
    });
    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 2, event: "job_cancelled" },
    });

    expect(state.status).toBe("cancelled");
    expect(state.stages["part1"]["apply"].status).toBe("cancelled");
  });

  it("handles progress events: keeps status running and records fraction/current/total", () => {
    let state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 1, event: "started", stage: "render", part: "part1" },
    });
    expect(state.stages["part1"]["render"].status).toBe("running");

    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 2, event: "progress", stage: "render", part: "part1", progress: 0.25, current: 3, total: 12 },
    });

    expect(state.stages["part1"]["render"]).toEqual({
      status: "running",
      elapsed: undefined,
      progress: 0.25,
      current: 3,
      total: 12,
      updatedAt: expect.any(Number),
    });

    // A later progress event without progress/current/total keeps the prior values.
    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 3, event: "progress", stage: "render", part: "part1" },
    });
    expect(state.stages["part1"]["render"].progress).toBe(0.25);
    expect(state.stages["part1"]["render"].current).toBe(3);
    expect(state.stages["part1"]["render"].total).toBe(12);

    // finished clears the substep -- a fresh stage lifecycle starts clean.
    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 4, event: "finished", stage: "render", part: "part1", elapsed: 9.1 },
    });
    expect(state.stages["part1"]["render"].status).toBe("ran");
    expect(state.stages["part1"]["render"].progress).toBeUndefined();
  });

  it("names render as a job stage without adding it to the pipeline", () => {
    // The status bar reads any running stage; the stage grid and the skip list
    // are built from the pipeline lists, which a render must not join.
    expect(RENDER_STAGES).toContain("render");
    expect(ALL_JOB_STAGES).toContain("render");
    expect(ALL_PART_STAGES as readonly string[]).not.toContain("render");
    expect(ALL_PIPELINE_STAGES as readonly string[]).not.toContain("render");
    const state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 1, event: "progress", stage: "render", part: "part1", progress: 0.25 },
    });
    expect(findActiveStage(state.stages)).toEqual({ stage: "render", progress: 0.25, current: null, total: null });
  });

  it("findActiveStage returns the most recently updated running stage", () => {
    expect(findActiveStage({})).toBeNull();

    let state = runStateReducer(INITIAL_RUN_STATE, {
      type: "SSE_EVENT",
      payload: { seq: 1, event: "started", stage: "transcribe", part: "part1" },
    });
    expect(findActiveStage(state.stages)).toEqual({ stage: "transcribe", progress: undefined, current: undefined, total: undefined });

    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 2, event: "progress", stage: "transcribe", part: "part1", progress: 0.5 },
    });
    expect(findActiveStage(state.stages)).toEqual({ stage: "transcribe", progress: 0.5, current: null, total: null });

    state = runStateReducer(state, {
      type: "SSE_EVENT",
      payload: { seq: 3, event: "finished", stage: "transcribe", part: "part1" },
    });
    expect(findActiveStage(state.stages)).toBeNull();
  });

  it("maintains at most 200 log entries", () => {
    let state: RunState = INITIAL_RUN_STATE;
    for (let i = 0; i < 250; i++) {
      state = runStateReducer(state, {
        type: "SSE_EVENT",
        payload: { seq: i, event: "log", message: `Log line ${i}` },
      });
    }

    expect(state.logs.length).toBe(200);
    expect(state.logs[0]).toBe("Log line 50");
    expect(state.logs[199]).toBe("Log line 249");
  });
});
