import type { PlanItem, PlanItemMode } from "../api/types";

export interface Selection { start: number; end: number }
export interface History { past: PlanItem[][]; present: PlanItem[]; future: PlanItem[][] }

/** In-memory undo depth. A long session of small edits is exactly the session
 * that needs a deep stack, and a snapshot is only an item array. */
export const HISTORY_LIMIT = 200;

/** What travels with a draft backup. Far smaller than the in-memory stack:
 * every snapshot rides inside the one 4 MB draft, so the newest few steps are
 * what survives a reload, not the whole session. */
export const STORED_PAST_LIMIT = 30;
export const STORED_FUTURE_LIMIT = 10;

/** The undo stack as it is written to the tab draft and the project backup:
 * newest 30 past and 10 future snapshots, bounded here rather than at each
 * call site so the tab draft and the project backup always agree. */
export interface StoredHistory { past: PlanItem[][]; future: PlanItem[][] }

export function boundHistory(history: History): StoredHistory {
  return {
    past: history.past.slice(-STORED_PAST_LIMIT),
    future: history.future.slice(0, STORED_FUTURE_LIMIT),
  };
}

/** Adopt a restored draft's undo stack. The items on screen when the restore
 * happened become the newest past entry either way, so the first Undo always
 * undoes the restore itself; behind it lies the restored session's own stack,
 * or -- for a version that carried none -- this session's, exactly as a plain
 * `change` would have left it. */
export function restoreHistory(current: History, items: PlanItem[], stored?: StoredHistory | null): History {
  return {
    past: [...(stored ? stored.past : current.past), current.present].slice(-(HISTORY_LIMIT - 1)),
    present: items,
    future: stored?.future?.slice(0, STORED_FUTURE_LIMIT) ?? [],
  };
}

export function change(history: History, items: PlanItem[]): History {
  return { past: [...history.past.slice(-(HISTORY_LIMIT - 1)), history.present], present: items, future: [] };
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

const REMOVALS = ["cut", "filler", "repeat"];

/** True when enabling this row would put a removal over enabled protected audio
 * (or protected audio over an enabled removal). One rule, so every way of
 * enabling a row -- the checkbox, Accept, Revert -- refuses the same states the
 * apply-stage audit would reject with "cut overlaps protected audio". */
export function protectedConflict(items: PlanItem[], item: PlanItem): boolean {
  return items.some(other => other.id !== item.id && other.enabled && other.start < item.end && other.end > item.start &&
    ((item.kind === "protect" && REMOVALS.includes(other.kind)) ||
     (REMOVALS.includes(item.kind) && other.kind === "protect")));
}

export function toggleEdit(items: PlanItem[], id: string): PlanItem[] {
  const item = items.find(row => row.id === id);
  if (!item) return items;
  if (!item.enabled && protectedConflict(items, item)) throw new Error("protected");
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

/** Per-item fields a Revert puts back. The span and the reason are not here on
 * purpose: reverting a row restores the decision taken about it, never moves
 * the audio it points at. */
const REVERTIBLE: Array<keyof PlanItem> = ["enabled", "mode", "gain_db", "fade_in_s", "fade_out_s", "splice"];

/** The saved plan's version of this row, or null when the row is new to the
 * draft (a manual cut, an accepted AI suggestion) and has nothing to go back to. */
function savedRow(saved: PlanItem[], id: string): PlanItem | null {
  return saved.find(row => row.id === id) ?? null;
}

/** True when Revert would change this row: it exists in the saved plan and at
 * least one revertible field differs. Drives the row's button. */
export function canRevertItem(items: PlanItem[], saved: PlanItem[], id: string): boolean {
  const current = items.find(row => row.id === id);
  const original = savedRow(saved, id);
  if (!current || !original) return false;
  return REVERTIBLE.some(field => JSON.stringify(current[field] ?? null) !== JSON.stringify(original[field] ?? null));
}

/** Restore one row's saved state (enabled / mode / gain / fades / splice). The
 * caller wraps it in one `change`, so a Revert is one Undo away.
 *
 * Re-enabling a row goes through the same protected-region rule the checkbox
 * obeys: a cut that was disabled so its span could be protected must not come
 * back enabled underneath that protection. Throws `"protected"` exactly as
 * `toggleEdit` does, which the page shows as the protected-region error. */
export function revertItem(items: PlanItem[], saved: PlanItem[], id: string): PlanItem[] {
  const original = savedRow(saved, id);
  if (!original) return items;
  const current = items.find(row => row.id === id);
  if (current && original.enabled && !current.enabled && protectedConflict(items, current)) throw new Error("protected");
  return items.map(row => {
    if (row.id !== id) return row;
    const next = { ...row };
    // Assigning the saved value, absent included: a field the saved plan does
    // not carry is dropped rather than left at the draft's value, and an
    // undefined field disappears from the JSON the save compares against.
    for (const field of REVERTIBLE) (next as Record<string, unknown>)[field] = original[field];
    return next;
  });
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
