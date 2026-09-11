import type { PlanItem, PlanItemMode } from "../api/types";

export interface Selection { start: number; end: number }
export interface History { past: PlanItem[][]; present: PlanItem[]; future: PlanItem[][] }
export function change(history: History, items: PlanItem[]): History {
  return { past: [...history.past.slice(-99), history.present], present: items, future: [] };
}
export function undo(history: History): History {
  if (!history.past.length) return history;
  return { past: history.past.slice(0, -1), present: history.past.at(-1)!, future: [history.present, ...history.future] };
}
export function redo(history: History): History {
  if (!history.future.length) return history;
  return { past: [...history.past, history.present], present: history.future[0], future: history.future.slice(1) };
}

/** Preserve the entire prior plan in history; carve annotations with the keeps
 * so accepted manual ranges remain valid around filler and repeat proposals. */
export function cutSelection(items: PlanItem[], range: Selection, duration: number, id: string, reason = "manual"): PlanItem[] {
  const { start, end } = range;
  if (![start, end].every(Number.isFinite) || start < 0 || end > duration || end - start < 0.01) {
    throw new Error("range");
  }
  if (items.some(item => item.kind === "protect" && item.enabled && item.start < end && item.end > start)) throw new Error("protected");
  if (items.some(item => (item.kind === "fade" || (item.kind === "cut" && item.enabled)) && item.start < end && item.end > start)) {
    throw new Error("overlap");
  }
  const carved = items.flatMap(item => {
    const editable = ["keep", "filler", "repeat"].includes(item.kind) || (item.kind === "cut" && !item.enabled);
    if (!editable || item.end <= start || item.start >= end) return [item];
    const pieces: PlanItem[] = [];
    if (item.start < start) pieces.push({ ...item, id: `${item.id}-${id}-a`, end: start });
    if (item.end > end) pieces.push({ ...item, id: `${item.id}-${id}-b`, start: end });
    return pieces;
  });
  return [...carved, { id, kind: "cut", start, end, reason, enabled: true }].sort((a, b) => a.start - b.start);
}

export function protectSelection(items: PlanItem[], range: Selection, duration: number, id: string, reason: string): PlanItem[] {
  if (![range.start, range.end].every(Number.isFinite) || range.start < 0 || range.end > duration || range.end - range.start < .01) throw new Error("range");
  if (items.some(item => item.enabled && ["cut", "filler", "repeat"].includes(item.kind) && item.start < range.end && item.end > range.start)) throw new Error("overlap");
  return [...items, { id, kind: "protect", ...range, enabled: true, reason }].sort((a, b) => a.start - b.start);
}

export function toggleEdit(items: PlanItem[], id: string): PlanItem[] {
  const item = items.find(row => row.id === id);
  if (!item) return items;
  if (!item.enabled && items.some(other => other.enabled && other.start < item.end && other.end > item.start &&
    ((item.kind === "protect" && ["cut", "filler", "repeat"].includes(other.kind)) ||
     (["cut", "filler", "repeat"].includes(item.kind) && other.kind === "protect")))) throw new Error("protected");
  return items.map(row => row.id === id ? { ...row, enabled: !row.enabled } : row);
}

/** One accepted queue row: the plan item to enable and the removal mode the
 * row's select (or the autopilot decision behind it) chose. */
export interface QueueAccept { id: string; mode?: PlanItemMode }

/** Accept every listed row in one step so the queue's "Accept all auto" is a
 * single undo: each item is enabled *and* carries its row's removal mode, which
 * is what the single-row Accept does too. Items already enabled keep their
 * enabled state but still take the mode; missing ids are left untouched; a
 * conflict with protected audio throws exactly as toggleEdit does.
 * "cut" is the default and is cleared rather than stored, so a plan that was
 * never muted stays byte-identical to the saved one. */
export function acceptRows(items: PlanItem[], rows: QueueAccept[]): PlanItem[] {
  return rows.reduce((current, row) => {
    const item = current.find(entry => entry.id === row.id);
    if (!item) return current;
    const enabled = item.enabled ? current : toggleEdit(current, row.id);
    return row.mode ? updateItem(enabled, row.id, { mode: row.mode === "mute" ? "mute" : undefined }) : enabled;
  }, items);
}

export function updateItem(items: PlanItem[], id: string, patch: Partial<PlanItem>): PlanItem[] {
  return items.map(row => row.id === id ? { ...row, ...patch } : row);
}

export const DEFAULT_CROSSFADE_CURVE = "tri";

/** Crossfade curve stored in a plan's render block, or the apply-stage default. */
export function crossfadeCurveOf(render: unknown): string {
  const value = (render as { crossfade_curve?: unknown } | null | undefined)?.crossfade_curve;
  return typeof value === "string" && value ? value : DEFAULT_CROSSFADE_CURVE;
}

export interface DraftRender { crossfadeCurve: string }

/** A draft is dirty when its items or its render settings differ from the saved
 * plan. Render settings count: the crossfade curve is exported audio, not a
 * viewing preference, so Save, the navigation guard and the project backup all
 * read this one rule. */
export function isDirty(snapshot: { plan: { items: PlanItem[]; render?: unknown } } | null, items: PlanItem[], render: DraftRender): boolean {
  if (!snapshot) return false;
  if (JSON.stringify(items) !== JSON.stringify(snapshot.plan.items)) return true;
  return render.crossfadeCurve !== crossfadeCurveOf(snapshot.plan.render);
}
