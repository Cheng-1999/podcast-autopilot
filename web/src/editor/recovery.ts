import type { PlanItem } from "../api/types";

export interface StoredDraft {
  version: 1;
  revision: string;
  sourceHash: string;
  items: PlanItem[];
}
export const draftKey = (episode: string, part: string) => `autopilot.editor.draft:${encodeURIComponent(episode)}:${encodeURIComponent(part)}`;

export function parseDraft(raw: string | null): StoredDraft | null {
  if (!raw || raw.length > 4_000_000) return null;
  try {
    const draft = JSON.parse(raw);
    if (draft.version !== 1 || typeof draft.revision !== "string" || typeof draft.sourceHash !== "string" || !Array.isArray(draft.items) || draft.items.length > 20000) return null;
    if (!draft.items.every((item: PlanItem) => item && typeof item.id === "string" && typeof item.kind === "string" && typeof item.reason === "string" && typeof item.enabled === "boolean" && Number.isFinite(item.start) && Number.isFinite(item.end))) return null;
    return draft;
  } catch { return null; }
}

export function canRestore(draft: StoredDraft, revision: string, sourceHash: string): boolean {
  return draft.revision === revision && draft.sourceHash === sourceHash;
}
