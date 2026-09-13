import type { PlanItem, PlanItemMode, SplitPoint } from "../api/types";

export type { SplitPoint };

export interface Selection { start: number; end: number }

/** Everything one undo step has to take back together: the plan items and the
 * episode split points. Splits share the item stack rather than running a
 * second one beside it, so `change`/`undo`/`redo`, the dirty rule, the tab
 * draft, the project backup and the navigation guard all cover both with the
 * logic they already had. */
export interface DraftState { items: PlanItem[]; splits: SplitPoint[] }

/** The stack is generic in its snapshot so the persisted item-only stack and
 * the in-memory `DraftState` stack share one implementation. */
export interface History<S = DraftState> { past: S[]; present: S; future: S[] }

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
 * call site so the tab draft and the project backup always agree.
 *
 * Item snapshots only. The server validates a backup's `history` as plan items
 * (`editor.DraftHistory`), so the splits travel beside the stack as the draft's
 * current `splits` and are re-attached to every restored snapshot. */
export interface StoredHistory { past: PlanItem[][]; future: PlanItem[][] }

export function boundHistory<S>(history: History<S>): { past: S[]; future: S[] } {
  return {
    past: history.past.slice(-STORED_PAST_LIMIT),
    future: history.future.slice(0, STORED_FUTURE_LIMIT),
  };
}

/** The bounded stack a draft carries, with the splits dropped. */
export function storedHistoryOf(history: History<DraftState>): StoredHistory {
  const bounded = boundHistory(history);
  return { past: bounded.past.map(state => state.items), future: bounded.future.map(state => state.items) };
}

/** The reverse: an item-only stack read back from a draft, with the draft's own
 * splits attached to every snapshot. Undo across a reload therefore walks the
 * items exactly as it did before splits existed, and never resurrects a split
 * list that was never stored per step. */
export function liftStored(stored: StoredHistory | null | undefined, splits: SplitPoint[]): { past: DraftState[]; future: DraftState[] } | null {
  if (!stored) return null;
  const lift = (snapshots: PlanItem[][]) => snapshots.map(items => ({ items, splits }));
  return { past: lift(stored.past), future: lift(stored.future) };
}

/** Adopt a restored draft's undo stack. The items on screen when the restore
 * happened become the newest past entry either way, so the first Undo always
 * undoes the restore itself; behind it lies the restored session's own stack,
 * or -- for a version that carried none -- this session's, exactly as a plain
 * `change` would have left it. */
export function restoreHistory<S>(current: History<S>, present: S, stored?: { past: S[]; future: S[] } | null): History<S> {
  return {
    past: [...(stored ? stored.past : current.past), current.present].slice(-(HISTORY_LIMIT - 1)),
    present,
    future: stored?.future?.slice(0, STORED_FUTURE_LIMIT) ?? [],
  };
}

export function change<S>(history: History<S>, present: S): History<S> {
  return { past: [...history.past.slice(-(HISTORY_LIMIT - 1)), history.present], present, future: [] };
}
export function undo<S>(history: History<S>): History<S> {
  if (!history.past.length) return history;
  return { past: history.past.slice(0, -1), present: history.past.at(-1)!, future: [history.present, ...history.future] };
}
export function redo<S>(history: History<S>): History<S> {
  if (!history.future.length) return history;
  return { past: [...history.past, history.present], present: history.future[0], future: history.future.slice(1) };
}

/** New items, same splits, one step. */
export function changeItems(history: History, items: PlanItem[]): History {
  return change(history, { items, splits: history.present.splits });
}
/** New splits, same items, one step: a split is as undoable as a cut. */
export function changeSplits(history: History, splits: SplitPoint[]): History {
  return change(history, { items: history.present.items, splits });
}

/** Shortest cut worth keeping. A remainder under 10 ms is inaudible and would
 * only leave an unjoinable sliver in the splice engine, so the larger cut
 * swallows it instead. */
export const MIN_CUT_REMAINDER = 0.01;

/** What a removal did to the plan, and which enabled cuts it swallowed. The
 * ids are what the status line counts and what the new item's reason records. */
export interface AbsorbResult { items: PlanItem[]; absorbed: string[]; dropped: string[] }

/** A new removal supersedes the enabled cuts it covers instead of being refused
 * by them: on a real part almost every 30 s span already contains a pause cut,
 * so the old "overlaps an existing cut" rule made a larger removal impossible
 * without first restoring every small cut inside it.
 *
 * Protected audio and fades are still refused -- a fade is not a removal, and
 * protection is the human saying no. A `mute` never absorbs: it keeps the
 * timing it covers, and muting inside audio that is already gone means nothing.
 * Filler and repeat proposals are carved with the keeps, and one left with no
 * audio is dropped rather than disabled in place: the same call carves the
 * enclosing keep out of the range, so a proposal kept there would sit inside no
 * keep span and the apply-stage audit refuses the plan on save -- `enabled` or
 * not. `plan.absorb_for_cut` drops them for the same reason. */
export function absorbCut(items: PlanItem[], range: Selection, id: string, reason = "manual", mode: PlanItemMode = "cut"): AbsorbResult {
  const { start, end } = range;
  const overlaps = (item: PlanItem) => item.start < end && item.end > start;
  if (items.some(item => item.kind === "protect" && item.enabled && overlaps(item))) throw new Error("protected");
  if (items.some(item => item.kind === "fade" && overlaps(item))) throw new Error("overlap");
  const enabledCut = (item: PlanItem) => item.kind === "cut" && item.enabled;
  if (mode === "mute" && items.some(item => enabledCut(item) && overlaps(item))) throw new Error("overlap");
  const absorbed: string[] = [];
  const dropped: string[] = [];
  const carved = items.flatMap((item): PlanItem[] => {
    if (!overlaps(item)) return [item];
    if (enabledCut(item)) {
      // Trimmed to whatever lies outside the new range; a remainder shorter
      // than 10 ms is swallowed with the rest of it. Bare comparisons, no
      // epsilon: `plan.absorb_for_cut` compares the same two floats the same
      // way, and a remainder of "exactly" 10 ms is 0.00999999... on both sides.
      const before = item.start < start && start - item.start >= MIN_CUT_REMAINDER;
      const after = item.end > end && item.end - end >= MIN_CUT_REMAINDER;
      if (!before && !after) { absorbed.push(item.id); return []; }
      // One remainder moves the item's own edge, so the row keeps its identity;
      // a range punched out of the middle has to become two rows.
      if (before && after) return [{ ...item, id: `${item.id}-${id}-a`, end: start }, { ...item, id: `${item.id}-${id}-b`, start: end }];
      return [before ? { ...item, end: start } : { ...item, start: end }];
    }
    const annotation = item.kind === "filler" || item.kind === "repeat";
    const editable = item.kind === "keep" || annotation || (item.kind === "cut" && !item.enabled);
    if (!editable) return [item];
    const pieces: PlanItem[] = [];
    if (item.start < start) pieces.push({ ...item, id: `${item.id}-${id}-a`, end: start });
    if (item.end > end) pieces.push({ ...item, id: `${item.id}-${id}-b`, start: end });
    if (!pieces.length && annotation) dropped.push(item.id);
    return pieces;
  });
  const added: PlanItem = {
    id, kind: "cut", start, end, enabled: true,
    reason: absorbed.length ? `${reason} absorbs: ${absorbed.join(" ")}` : reason,
  };
  if (mode === "mute") added.mode = "mute";
  return { items: [...carved, added].sort((a, b) => a.start - b.start), absorbed, dropped };
}

function checkRange(range: Selection, duration: number): void {
  const { start, end } = range;
  if (![start, end].every(Number.isFinite) || start < 0 || end > duration || end - start < 0.01) throw new Error("range");
}

/** Preserve the entire prior plan in history; carve annotations with the keeps
 * so accepted manual ranges remain valid around filler and repeat proposals. */
export function cutSelection(items: PlanItem[], range: Selection, duration: number, id: string, reason = "manual", mode: PlanItemMode = "cut"): PlanItem[] {
  return cutSelectionResult(items, range, duration, id, reason, mode).items;
}

/** `cutSelection` for the caller that also has to say how many smaller cuts the
 * new one swallowed. */
export function cutSelectionResult(items: PlanItem[], range: Selection, duration: number, id: string, reason = "manual", mode: PlanItemMode = "cut"): AbsorbResult {
  checkRange(range, duration);
  return absorbCut(items, range, id, reason, mode);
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

/** A collision-free id for a row the human just made. `getRandomValues` also
 * works on the dashboard's plain-HTTP LAN URL, where `randomUUID` does not;
 * the fallback only matters in a test environment with no crypto at all. */
export function editId(prefix: string): string {
  const source = globalThis.crypto;
  const token = source?.getRandomValues
    ? Array.from(source.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, "0")).join("")
    : `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${token}`;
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
export function isDirty(
  snapshot: { plan: { items: PlanItem[]; render?: unknown; splits?: SplitPoint[] } } | null,
  draft: DraftState | PlanItem[],
  render: DraftRender,
): boolean {
  if (!snapshot) return false;
  const state = Array.isArray(draft) ? { items: draft, splits: [] as SplitPoint[] } : draft;
  if (JSON.stringify(state.items) !== JSON.stringify(snapshot.plan.items)) return true;
  // Splits are exported audio too: they decide how many MP3s the assemble
  // stage writes, so Save, the guard and the backup all count them.
  if (JSON.stringify(state.splits) !== JSON.stringify(snapshot.plan.splits ?? [])) return true;
  return render.crossfadeCurve !== crossfadeCurveOf(snapshot.plan.render);
}

/** Shortest gap between two splits. Anything closer is an editing slip, not an
 * episode. */
export const MIN_SPLIT_GAP = 30;

const SPLIT_REMOVALS = ["cut", "filler", "repeat"];

/** Refusal codes a split check can raise; each has a message of its own. */
export const SPLIT_ERRORS = ["splitRange", "splitSpacing", "splitInsideCut", "splitInsideProtect"] as const;
export type SplitError = typeof SPLIT_ERRORS[number];

/** True when a thrown message is one of the split refusals, so the caller can
 * translate it instead of printing a raw code. */
export function isSplitError(reason: string): reason is SplitError {
  return (SPLIT_ERRORS as readonly string[]).includes(reason);
}

/** Where a split may not go, with the same rules the plan audit applies:
 * inside the recording, at least 30 s from its neighbours, and never inside
 * audio that will be removed or that the human protected. Throws
 * `splitRange`, `splitSpacing`, `splitInsideCut` or `splitInsideProtect`; the
 * conflicting item's id rides on the error so the panel can name it. */
export function checkSplit(splits: SplitPoint[], items: PlanItem[], at: number, duration: number, ignoreId?: string): void {
  if (!Number.isFinite(at) || at <= 0 || at >= duration) throw new Error("splitRange");
  if (splits.some(split => split.id !== ignoreId && Math.abs(split.at - at) < MIN_SPLIT_GAP)) throw new Error("splitSpacing");
  // Start-inclusive, end-exclusive -- exactly `audit.py`'s `it.start <= at <
  // it.end`. Clicking a cut row seeks the playhead to that cut's first sample,
  // so a start-exclusive rule here accepts a split the save then refuses.
  const inside = (item: PlanItem) => item.enabled && item.start <= at && item.end > at;
  const removal = items.find(item => SPLIT_REMOVALS.includes(item.kind) && inside(item));
  if (removal) throw Object.assign(new Error("splitInsideCut"), { itemId: removal.id });
  const guarded = items.find(item => item.kind === "protect" && inside(item));
  if (guarded) throw Object.assign(new Error("splitInsideProtect"), { itemId: guarded.id });
}

/** A split whose episode number is known. */
export type NumberedSplit = SplitPoint & { episode: number };

/** The splits in source order with every episode number resolved.
 *
 * `episode` is optional on the wire: `plan.py` declares it `int | None` ("None
 * means one more than the episode before it") and drops the key when it is
 * None, and the CLI's `--episode` defaults to None -- so a split made with
 * `podcast_autopilot splits ... --at 33:00` reaches the browser with no number
 * at all. Resolving it once here is what keeps `undefined` out of the number
 * field, `NaN` out of the next split, and the literal string "undefined" off
 * the minimap, the timeline and the transcript. */
export function numberedSplits(splits: SplitPoint[], baseEpisode: number): NumberedSplit[] {
  let previous = baseEpisode;
  return [...splits].sort((a, b) => a.at - b.at).map(split => {
    const episode = Number.isInteger(split.episode) ? split.episode as number : previous + 1;
    previous = episode;
    return { ...split, episode };
  });
}

/** The number the next split takes: one past the highest episode the recording
 * already produces, so adding splits in playback order numbers them in order. */
export function nextEpisodeNumber(splits: SplitPoint[], baseEpisode: number): number {
  return numberedSplits(splits, baseEpisode).reduce((highest, split) => Math.max(highest, split.episode), baseEpisode) + 1;
}

export function addSplit(splits: SplitPoint[], items: PlanItem[], at: number, duration: number, id: string, episode: number, title = ""): SplitPoint[] {
  checkSplit(splits, items, at, duration);
  return [...splits, { id, at, title, episode }].sort((a, b) => a.at - b.at);
}

/** Inline edits from the Episodes tab. Moving a split re-checks it; renaming or
 * renumbering one never can. */
export function updateSplit(splits: SplitPoint[], items: PlanItem[], id: string, patch: Partial<SplitPoint>, duration: number): SplitPoint[] {
  const current = splits.find(split => split.id === id);
  if (!current) return splits;
  if (patch.at !== undefined && patch.at !== current.at) checkSplit(splits, items, patch.at, duration, id);
  return splits.map(split => split.id === id ? { ...split, ...patch } : split).sort((a, b) => a.at - b.at);
}

export function removeSplit(splits: SplitPoint[], id: string): SplitPoint[] {
  return splits.filter(split => split.id !== id);
}

/** One episode the splits produce. `splitId` is null for the first, which the
 * manifest owns and no split can remove. */
export interface EpisodeRange { episode: number; title: string; start: number; end: number; splitId: string | null }

export function episodesOf(splits: SplitPoint[], duration: number, base: { episode: number; title: string }): EpisodeRange[] {
  const ordered = numberedSplits(splits, base.episode);
  const starts = [{ at: 0, episode: base.episode, title: base.title, id: null as string | null }, ...ordered.map(split => ({ at: split.at, episode: split.episode, title: split.title, id: split.id }))];
  return starts.map((entry, index) => ({
    episode: entry.episode,
    title: entry.title,
    start: entry.at,
    end: index + 1 < starts.length ? starts[index + 1].at : duration,
    splitId: entry.id,
  }));
}

/** How long an episode runs once the enabled cuts inside it are gone. Read from
 * the draft rather than the last receipt, so the number answers to the edit on
 * screen instead of to the last render. A mute keeps its time and is not
 * subtracted. */
export function editedDuration(items: PlanItem[], start: number, end: number): number {
  const removed = items
    .filter(item => item.enabled && item.mode !== "mute" && SPLIT_REMOVALS.includes(item.kind))
    .reduce((total, item) => total + Math.max(0, Math.min(item.end, end) - Math.max(item.start, start)), 0);
  return Math.max(0, end - start - removed);
}
