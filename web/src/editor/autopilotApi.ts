import type { PlanItem, PlanResponse } from "../api/types";

export type AutopilotTier = "auto" | "review" | "rejected";
export type AutopilotMode = "off" | "review" | "assist" | "full";

export interface AutopilotReview {
  provider: string;
  decision: "approve" | "reject" | "abstain" | "error" | "unconfigured" | string;
  reason: string;
}

export interface AutopilotDecision {
  item_id: string;
  kind: string;
  start: number;
  end: number;
  reason: string;
  confidence: number;
  tier: AutopilotTier;
  rules: string[];
  consensus?: "approved" | "disputed" | "incomplete" | null;
  reviews?: AutopilotReview[];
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
}

export interface AutopilotRunResult {
  plan: PlanResponse & { profile: { name: string } };
  revision: string;
  autopilot: AutopilotRecord;
}

const endpoint = (episode: string, part: string) =>
  `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/editor/autopilot`;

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

/** Proposal items that belong in the human queue even before any autopilot run. */
export function isQueueCandidate(item: PlanItem): boolean {
  if (item.kind === "filler" || item.kind === "repeat") return true;
  return item.kind === "cut" && !item.reason.startsWith("pause ");
}
