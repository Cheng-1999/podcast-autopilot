import type { PlanItem } from "../api/types";
import { STORED_FUTURE_LIMIT, STORED_PAST_LIMIT, type StoredHistory } from "./draft";

export interface StoredDraft {
  version: 1;
  revision: string;
  sourceHash: string;
  items: PlanItem[];
  /** Render settings of the draft (crossfade curve). Absent in drafts written
   * before render settings joined the draft identity; those restore with the
   * saved plan's own settings. */
  render?: Record<string, unknown> | null;
  /** Bounded undo stack, so Undo survives a reload or a change of browser.
   * Absent in drafts written before cross-session undo; those restore with an
   * empty stack, exactly as they did then. */
  history?: StoredHistory | null;
}
export const draftKey = (episode: string, part: string) => `autopilot.editor.draft:${encodeURIComponent(episode)}:${encodeURIComponent(part)}`;

function validItems(items: unknown): items is PlanItem[] {
  return Array.isArray(items) && items.length <= 20000 && items.every((item: PlanItem) =>
    item && typeof item.id === "string" && typeof item.kind === "string" && typeof item.reason === "string" &&
    typeof item.enabled === "boolean" && Number.isFinite(item.start) && Number.isFinite(item.end));
}

/** A damaged or oversized undo stack costs the session its history, never the
 * draft itself: the items on screen are what the human cannot lose. */
function parseHistory(value: unknown): StoredHistory | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "object" || Array.isArray(value)) return null;
  const { past, future } = value as { past?: unknown; future?: unknown };
  if (!Array.isArray(past) || !Array.isArray(future)) return null;
  if (!past.every(validItems) || !future.every(validItems)) return null;
  return { past: past.slice(-STORED_PAST_LIMIT), future: future.slice(0, STORED_FUTURE_LIMIT) };
}

export function parseDraft(raw: string | null): StoredDraft | null {
  if (!raw || raw.length > 4_000_000) return null;
  try {
    const draft = JSON.parse(raw);
    if (draft.version !== 1 || typeof draft.revision !== "string" || typeof draft.sourceHash !== "string" || !Array.isArray(draft.items) || draft.items.length > 20000) return null;
    if (draft.render !== undefined && draft.render !== null && (typeof draft.render !== "object" || Array.isArray(draft.render))) return null;
    if (!validItems(draft.items)) return null;
    const history = parseHistory(draft.history);
    return history ? { ...draft, history } : { ...draft, history: undefined };
  } catch { return null; }
}

export function canRestore(draft: StoredDraft, revision: string, sourceHash: string): boolean {
  return draft.revision === revision && draft.sourceHash === sourceHash;
}
