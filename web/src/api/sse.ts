import type { JobEventPayload } from "./types";

export type StageRunStatus =
  | "pending"
  | "running"
  | "ran"
  | "cached"
  | "skipped"
  | "failed"
  | "cancelled";

export interface StageInfo {
  status: StageRunStatus;
  elapsed?: number | null;
  progress?: number | null;
  current?: number | null;
  total?: number | null;
  updatedAt?: number;
}

export type PartStagesMap = Record<string, StageInfo>;

export interface RunState {
  jobId: string | null;
  status: "idle" | "queued" | "running" | "done" | "failed" | "cancelled";
  error: string | null;
  stages: Record<string, PartStagesMap>; // partStem -> stageName -> StageInfo
  logs: string[];
}

export type RunAction =
  | { type: "RESET"; jobId?: string | null }
  | { type: "CANCEL" }
  | { type: "SSE_EVENT"; payload: JobEventPayload }
  | {
      type: "INIT_STAGES";
      parts: Array<{
        stem: string;
        stages?: Array<{ name: string; status: string; elapsed?: number | null }>;
      }>;
      assemblyStatus?: string;
    };

export const INITIAL_RUN_STATE: RunState = {
  jobId: null,
  status: "idle",
  error: null,
  stages: {},
  logs: [],
};

/** The per-part pipeline, in the order `run.py` executes it. The stage grid
 * draws one column per entry, so the order here is the order on screen. */
export const ALL_PART_STAGES = [
  "probe",
  "clean",
  "plan-pauses",
  "transcribe",
  "plan-fillers",
  "plan-repeats",
  "autopilot",
  "audit",
  "apply",
] as const;

export const ALL_PIPELINE_STAGES = [...ALL_PART_STAGES, "assemble"] as const;

/** Stages a render job reports. They are not pipeline stages: a render never
 * appears as a stage-grid column and is never skippable, but the reducer
 * records it like any other stage and `findActiveStage` reports it, which is
 * how the status bar shows a preview or export in flight. */
export const RENDER_STAGES = ["render"] as const;

/** Every stage name a job can send, pipeline and render alike. */
export const ALL_JOB_STAGES = [...ALL_PIPELINE_STAGES, ...RENDER_STAGES] as const;

export interface ActiveStageInfo {
  stage: string;
  progress?: number | null;
  current?: number | null;
  total?: number | null;
}

/** The most recently updated "running" stage across all parts, if any --
 * used to show a substep/percent next to the whole-job elapsed counter. */
export function findActiveStage(stages: RunState["stages"]): ActiveStageInfo | null {
  let bestStage: string | null = null;
  let bestInfo: StageInfo | null = null;
  let bestUpdatedAt = -1;
  for (const partStages of Object.values(stages)) {
    for (const [stageName, info] of Object.entries(partStages)) {
      if (info.status !== "running") continue;
      const updatedAt = info.updatedAt ?? 0;
      if (updatedAt >= bestUpdatedAt) {
        bestStage = stageName;
        bestInfo = info;
        bestUpdatedAt = updatedAt;
      }
    }
  }
  if (!bestStage || !bestInfo) return null;
  return { stage: bestStage, progress: bestInfo.progress, current: bestInfo.current, total: bestInfo.total };
}

export function runStateReducer(state: RunState, action: RunAction): RunState {
  switch (action.type) {
    case "RESET": {
      return {
        ...INITIAL_RUN_STATE,
        jobId: action.jobId ?? null,
      };
    }

    case "INIT_STAGES": {
      const newStages: Record<string, PartStagesMap> = {};
      for (const part of action.parts) {
        newStages[part.stem] = {};
        for (const stage of ALL_PART_STAGES) {
          const existing = part.stages?.find((s) => s.name === stage);
          let status: StageRunStatus = "pending";
          let elapsed: number | null = null;
          if (existing) {
            const rawStatus = existing.status.toLowerCase();
            if (rawStatus === "ran" || rawStatus === "done") status = "ran";
            else if (rawStatus === "cached") status = "cached";
            else if (rawStatus === "skipped") status = "skipped";
            else if (rawStatus === "running") status = "running";
            else if (rawStatus === "failed") status = "failed";
            elapsed = existing.elapsed ?? null;
          }
          newStages[part.stem][stage] = { status, elapsed };
        }
      }

      // Initialize assembly stage
      const assemblyStatusRaw = (action.assemblyStatus || "").toLowerCase();
      let assemblyStatus: StageRunStatus = "pending";
      if (assemblyStatusRaw === "done" || assemblyStatusRaw === "ran") {
        assemblyStatus = "ran";
      } else if (assemblyStatusRaw === "cached") {
        assemblyStatus = "cached";
      } else if (assemblyStatusRaw === "skipped") {
        assemblyStatus = "skipped";
      }
      newStages["__assemble__"] = {
        assemble: { status: assemblyStatus },
      };

      return {
        ...state,
        stages: newStages,
      };
    }

    case "CANCEL": {
      // Set job status to cancelled and any running stages to cancelled
      const updatedStages = { ...state.stages };
      for (const partKey of Object.keys(updatedStages)) {
        const partStages = { ...updatedStages[partKey] };
        for (const stageKey of Object.keys(partStages)) {
          if (partStages[stageKey].status === "running") {
            partStages[stageKey] = {
              ...partStages[stageKey],
              status: "cancelled",
              updatedAt: Date.now(),
            };
          }
        }
        updatedStages[partKey] = partStages;
      }
      return {
        ...state,
        status: "cancelled",
        stages: updatedStages,
      };
    }

    case "SSE_EVENT": {
      const evt = action.payload;
      const eventName = evt.event;

      if (eventName === "job_started") {
        return {
          ...state,
          status: "running",
          error: null,
        };
      }

      if (eventName === "job_finished") {
        return {
          ...state,
          status: "done",
        };
      }

      if (eventName === "job_cancelled") {
        return runStateReducer(state, { type: "CANCEL" });
      }

      if (eventName === "job_failed") {
        const updatedStages = { ...state.stages };
        for (const partKey of Object.keys(updatedStages)) {
          const partStages = { ...updatedStages[partKey] };
          for (const stageKey of Object.keys(partStages)) {
            if (partStages[stageKey].status === "running") {
              partStages[stageKey] = {
                ...partStages[stageKey],
                status: "failed",
                updatedAt: Date.now(),
              };
            }
          }
          updatedStages[partKey] = partStages;
        }
        return {
          ...state,
          status: "failed",
          error: evt.message || "執行失敗",
          stages: updatedStages,
        };
      }

      if (eventName === "log") {
        if (!evt.message) return state;
        const nextLogs = [...state.logs, evt.message];
        if (nextLogs.length > 200) {
          nextLogs.splice(0, nextLogs.length - 200);
        }
        return {
          ...state,
          logs: nextLogs,
        };
      }

      // Stage events: started, finished, cached, skipped, progress
      if (
        eventName === "started" ||
        eventName === "finished" ||
        eventName === "cached" ||
        eventName === "skipped" ||
        eventName === "progress"
      ) {
        const stageName = evt.stage || "";
        const partKey = evt.part || (stageName === "assemble" ? "__assemble__" : "unknown");
        const currentPartStages = state.stages[partKey] || {};
        const existing = currentPartStages[stageName];

        if (eventName === "progress") {
          // Sub-progress within a running stage -- does not itself claim the
          // stage started or finished, so status stays/becomes "running".
          const updatedPartStages = {
            ...currentPartStages,
            [stageName]: {
              status: "running" as StageRunStatus,
              elapsed: existing?.elapsed,
              progress: evt.progress !== undefined ? evt.progress : existing?.progress ?? null,
              current: evt.current !== undefined ? evt.current : existing?.current ?? null,
              total: evt.total !== undefined ? evt.total : existing?.total ?? null,
              updatedAt: Date.now(),
            },
          };
          return {
            ...state,
            stages: {
              ...state.stages,
              [partKey]: updatedPartStages,
            },
          };
        }

        let nextStatus: StageRunStatus = "pending";
        if (eventName === "started") nextStatus = "running";
        else if (eventName === "finished") nextStatus = "ran";
        else if (eventName === "cached") nextStatus = "cached";
        else if (eventName === "skipped") nextStatus = "skipped";

        const updatedPartStages = {
          ...currentPartStages,
          [stageName]: {
            status: nextStatus,
            elapsed: evt.elapsed !== undefined ? evt.elapsed : existing?.elapsed,
            updatedAt: Date.now(),
          },
        };

        return {
          ...state,
          stages: {
            ...state.stages,
            [partKey]: updatedPartStages,
          },
        };
      }

      return state;
    }

    default:
      return state;
  }
}
