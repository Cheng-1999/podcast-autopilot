import type { PlanResponse, PlanItem, AISuggestedCut, SplitPoint } from "../api/types";
import { storedHistoryOf, type DraftState, type History, type StoredHistory } from "./draft";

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

/** A restored version. `history` comes back only for a project draft backup
 * that carried one (`drafts=true`); a saved plan version never has one. */
export async function loadSavedVersion(episode: string, part: string, version: string, revision: string, drafts = false): Promise<{ items: PlanItem[]; revision: string; history?: StoredHistory | null; splits?: SplitPoint[] | null }> {
  return (await checked(await fetch(`${endpoint(episode, part)}/history/${encodeURIComponent(version)}?revision=${encodeURIComponent(revision)}&drafts=${drafts}`))).json();
}

/** The project backup carries the undo stack beside the items, bounded here so
 * a long session never grows the request: Undo then survives a reload, a
 * restarted server, or a different browser.
 *
 * The stack is the expendable half. A plan long enough that 30 snapshots blow
 * the server's 4 MB cap answers 413, and the retry drops `history` and keeps
 * the items -- the same trade the tab-local sessionStorage draft makes, so a
 * big part keeps the crash recovery it had before the stack rode along.
 * Resolves true when the stack was stored, false when only the items were. */
export async function backupProjectDraft(episode: string, part: string, revision: string, items: PlanItem[], splits: SplitPoint[], render?: unknown, history?: History<DraftState> | null): Promise<boolean> {
  const payload: Record<string, unknown> = { revision, items, splits };
  if (render) payload.render = render;
  const put = (body: Record<string, unknown>) => fetch(`${endpoint(episode, part)}/draft-backups`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (history) {
    const response = await put({ ...payload, history: storedHistoryOf(history) });
    if (response.status !== 413) {
      await checked(response);
      return true;
    }
  }
  await checked(await put(payload));
  return !history;
}

export async function loadEditor(episode: string, part: string): Promise<EditorSnapshot> {
  return (await checked(await fetch(endpoint(episode, part)))).json();
}

export async function saveEditor(episode: string, part: string, revision: string, items: PlanItem[], render?: unknown, splits?: SplitPoint[]): Promise<EditorSnapshot> {
  const payload: Record<string, unknown> = { revision, items };
  if (render) payload.render = render;
  // Always sent once the editor knows about splits, including as an empty list:
  // that is how removing the last split reaches the saved plan.
  if (splits) payload.splits = splits;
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
