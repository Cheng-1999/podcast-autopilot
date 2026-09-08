import type { PlanItem } from "../api/types";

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
  if (items.some(item => ["cut", "fade"].includes(item.kind) && item.start < end && item.end > start)) {
    throw new Error("overlap");
  }
  const carved = items.flatMap(item => {
    if (!["keep", "filler", "repeat"].includes(item.kind) || item.end <= start || item.start >= end) return [item];
    const pieces: PlanItem[] = [];
    if (item.start < start) pieces.push({ ...item, id: `${item.id}-${id}-a`, end: start });
    if (item.end > end) pieces.push({ ...item, id: `${item.id}-${id}-b`, start: end });
    return pieces;
  });
  return [...carved, { id, kind: "cut", start, end, reason, enabled: true }].sort((a, b) => a.start - b.start);
}
