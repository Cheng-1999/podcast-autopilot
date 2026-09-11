import type { PlanResponse, PlanItem, AISuggestedCut } from "../api/types";

export interface EditorSnapshot { plan: PlanResponse & { profile: { name: string } }; revision: string }
export interface SavedVersion { revision: string; archived_at: string; compatible: boolean; readable: boolean; edits: number | null }

const endpoint = (episode: string, part: string) => `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/editor`;

/** One error rule for every editor request: a JSON `detail` (string or
 * validation list) reads as itself, anything else as the raw body. */
export async function checked(response: Response) {
  if (!response.ok) {
    const raw = await response.text();
    let message = raw;
    try {
      const body = JSON.parse(raw);
      message = Array.isArray(body.detail) ? body.detail.map((entry: unknown) => typeof entry === "string" ? entry : JSON.stringify(entry)).join("\n") : body.detail ?? raw;
    } catch {
      /* Plain server errors remain readable. */
    }
    throw new Error(message || `HTTP ${response.status}`);
  }
  return response;
}

export async function listSavedVersions(episode: string, part: string, offset: number, drafts = false): Promise<{ versions: SavedVersion[]; has_more: boolean }> {
  return (await checked(await fetch(`${endpoint(episode, part)}/history?offset=${offset}&drafts=${drafts}`))).json();
}

export async function loadSavedVersion(episode: string, part: string, version: string, revision: string, drafts = false): Promise<{ items: PlanItem[]; revision: string }> {
  return (await checked(await fetch(`${endpoint(episode, part)}/history/${encodeURIComponent(version)}?revision=${encodeURIComponent(revision)}&drafts=${drafts}`))).json();
}

export async function backupProjectDraft(episode: string, part: string, revision: string, items: PlanItem[], render?: unknown): Promise<void> {
  const payload: Record<string, unknown> = { revision, items };
  if (render) payload.render = render;
  await checked(await fetch(`${endpoint(episode, part)}/draft-backups`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }));
}

export async function loadEditor(episode: string, part: string): Promise<EditorSnapshot> {
  return (await checked(await fetch(endpoint(episode, part)))).json();
}

export async function saveEditor(episode: string, part: string, revision: string, items: PlanItem[], render?: unknown): Promise<EditorSnapshot> {
  const payload: Record<string, unknown> = { revision, items };
  if (render) payload.render = render;
  return (await checked(await fetch(endpoint(episode, part), { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }))).json();
}

export async function renderPreview(episode: string, part: string, revision: string, items: PlanItem[], render?: unknown): Promise<Blob> {
  const payload: Record<string, unknown> = { revision, items };
  if (render) payload.render = render;
  return (await checked(await fetch(`${endpoint(episode, part)}/preview`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }))).blob();
}

export interface SplicePreviewRequest {
  revision: string;
  cut_id?: string;
  start?: number;
  end?: number;
  pre_roll_s?: number;
  post_roll_s?: number;
  mode?: "cut" | "original";
  crossfade_ms?: number;
  crossfade_curve?: string;
  items?: PlanItem[];
}

export async function auditionSplice(episode: string, part: string, req: SplicePreviewRequest): Promise<Blob> {
  return (await checked(await fetch(`${endpoint(episode, part)}/splice-preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  }))).blob();
}

export interface AIRunReviewerProvenance {
  provider: "claude" | "codex" | "antigravity" | string;
  mode: "builtin" | "command" | string;
  model: string | null;
  identity_verified: boolean;
}

export interface AIRunProvenance {
  schema: string;
  started_at: string;
  completed_at: string;
  profile: string;
  input_fingerprint: string;
  plan_revision: string;
  evidence: string;
  proposer: { mode: string; model: string | null; identity_verified: boolean };
  reviewers: AIRunReviewerProvenance[];
}

export interface AIRunSummary {
  id: string;
  readable: boolean;
  provenance?: AIRunProvenance;
  suggestion_count?: number;
}

export interface AIRunDetail {
  ok: boolean;
  suggestions: AISuggestedCut[];
  source_hash: string;
  provenance?: AIRunProvenance;
}

export async function listAIRuns(episode: string, part: string, profile: string, offset = 0): Promise<{ runs: AIRunSummary[]; total: number; offset: number }> {
  return (await checked(await fetch(`/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/plan/ai-suggest/runs?profile=${encodeURIComponent(profile)}&offset=${offset}`))).json();
}

export async function getAIRun(episode: string, part: string, runId: string, profile: string): Promise<AIRunDetail> {
  return (await checked(await fetch(`/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/plan/ai-suggest/runs/${encodeURIComponent(runId)}?profile=${encodeURIComponent(profile)}`))).json();
}
