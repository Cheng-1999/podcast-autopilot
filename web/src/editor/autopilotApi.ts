import type { PlanItem, PlanItemMode, PlanResponse } from "../api/types";

export type AutopilotTier = "auto" | "review" | "rejected";
export type AutopilotMode = "off" | "review" | "assist" | "full";

export interface AutopilotReview {
  provider: string;
  decision: "approve" | "reject" | "abstain" | "error" | "unconfigured" | string;
  reason: string;
}

export interface AutopilotDecision {
  /** null when the tier engine rejected the candidate before it reached the
   * plan: it overlapped protected audio, an existing cut or a pause cut. */
  item_id: string | null;
  kind: string;
  start: number;
  end: number;
  reason: string;
  confidence: number;
  tier: AutopilotTier;
  rules: string[];
  consensus?: "approved" | "disputed" | "incomplete" | null;
  reviews?: AutopilotReview[];
  /** "editorial" when the candidate came from the editorial pass. */
  origin?: string | null;
  /** Severity 1-3 of the editorial mark behind the candidate. */
  severity?: number | null;
  /** Removal mode the run decided on; absent records read as "cut". */
  mode?: PlanItemMode | null;
  /** What the splice guard predicted for this candidate's join, before any
   * render. Absent on records written before the guard existed, and on a run
   * with `autopilot.join_guard: false`. */
  join?: DecisionJoin | null;
}

/** The join the splice engine expects to make for a candidate. Predicted, not
 * measured: there are flags but never a score. */
export interface DecisionJoin {
  /** Span actually removed after snapping, breath and gap rules. */
  refined: [number, number];
  gap_ms: number | null;
  /** "natural" | "room_tone" | "none" */
  gap_source: string | null;
  crossfade_ms: number | null;
  predicted_flags: string[];
}

export interface AutopilotSummary {
  auto: number;
  review: number;
  rejected: number;
  seconds_auto: number;
  seconds_review: number;
  removed_fraction: number;
  limit_fraction: number;
}

export interface AutopilotRecord {
  schema: string;
  created: string;
  mode: AutopilotMode;
  source_sha256: string;
  policy: Record<string, unknown>;
  decisions: AutopilotDecision[];
  summary: AutopilotSummary;
  /** Candidates the human declined. Records written before declines were
   * persisted carry no field at all, which reads as "nothing declined". */
  declined?: string[];
}

export interface AutopilotRunResult {
  plan: PlanResponse & { profile: { name: string } };
  revision: string;
  autopilot: AutopilotRecord;
}

const endpoint = (episode: string, part: string) =>
  `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/editor/autopilot`;

/** Request that failed with a status the caller has to distinguish (409). */
export class AutopilotRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "AutopilotRequestError";
  }
}

/** Decline key for a candidate that never became a plan item: the backend
 * matches on the range, rounded to milliseconds. */
export function declinedKey(decision: { item_id: string | null; start: number; end: number }): string {
  if (decision.item_id) return decision.item_id;
  return `ai:${decision.start.toFixed(3)}-${decision.end.toFixed(3)}`;
}

/** Latest autopilot record for the part, or null when none has been written yet. */
export async function fetchAutopilot(episode: string, part: string): Promise<AutopilotRecord | null> {
  const response = await fetch(endpoint(episode, part));
  if (response.status === 404) return null;
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.json();
}

export async function runAutopilot(episode: string, part: string, revision: string, profile: string, runAi: boolean): Promise<AutopilotRunResult> {
  const response = await fetch(endpoint(episode, part), {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision, profile, run_ai: runAi }),
  });
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.json();
}

/** Persist the declined set. A later autopilot run tiers these candidates no
 * higher than review. 409 means another session moved the plan on. */
export async function patchDeclined(episode: string, part: string, revision: string, declined: string[]): Promise<AutopilotRecord> {
  const response = await fetch(`${endpoint(episode, part)}/declined`, {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision, declined }),
  });
  if (!response.ok) throw new AutopilotRequestError((await response.text()) || `HTTP ${response.status}`, response.status);
  return response.json();
}

/** Proposal items that belong in the human queue even before any autopilot run. */
export function isQueueCandidate(item: PlanItem): boolean {
  if (item.kind === "filler" || item.kind === "repeat") return true;
  return item.kind === "cut" && !item.reason.startsWith("pause ");
}
