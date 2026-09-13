import type { NumberedSplit } from "./draft";

/** One episode boundary as the canvas draws it: where the rule goes and what
 * number sits beside it. */
export interface SplitRule { x: number; label: string; at: number }

/** Split rules inside a time window, in pixels. The minimap passes the whole
 * recording and the detail timeline passes its window, so both draw the same
 * rule from the same arithmetic; a split outside the window is dropped rather
 * than clamped onto an edge it does not belong to. */
export function splitRules(splits: NumberedSplit[], from: number, to: number, pixels: number): SplitRule[] {
  const span = to - from;
  if (!Number.isFinite(span) || span <= 0 || !(pixels > 0)) return [];
  return splits
    .filter(split => Number.isFinite(split.at) && split.at >= from && split.at <= to)
    .sort((a, b) => a.at - b.at)
    .map(split => ({ at: split.at, label: String(split.episode), x: (split.at - from) / span * pixels }));
}
