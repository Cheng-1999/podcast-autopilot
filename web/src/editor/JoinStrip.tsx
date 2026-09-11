import { useEffect, useState } from "react";
import type { PlanItem, PlanItemSplice } from "../api/types";
import { JOIN_KINDS, postJoins, type Join } from "./splicesApi";
import { useLocale } from "../i18n";
import { formatDecimal } from "../lib/format";

/** One preview per pause in the editing, not one per keystroke. */
const JOIN_DEBOUNCE_MS = 500;
const GAP_SOURCES = ["natural", "room_tone", "none"] as const;

export interface JoinStripProps {
  id: string;
  part: string;
  revision: string;
  items: PlanItem[];
  /** The item the inspector row describes, or null when none is selected. */
  item: PlanItem | null;
  render?: unknown;
  disabled: boolean;
  /** Write `item.splice`; null clears every override on this item. */
  onOverride: (splice: PlanItemSplice | null) => void;
}

type Strip =
  | { status: "idle" }
  | { status: "loading"; join: Join | null }
  | { status: "ready"; join: Join | null }
  | { status: "failed"; error: string; join: Join | null };

/** Per-item override bounds, the same numbers the inputs advertise. A typed
 * value ignores `min`/`max`, so the clamp is here and not only in the markup:
 * an out-of-range override is rejected by the server audit and would fail the
 * next Save, long after the keystroke. */
const BOUNDS: Record<"gap_ms" | "crossfade_ms", [number, number]> = {
  gap_ms: [0, 2000],
  crossfade_ms: [0, 500],
};

/** The join already on screen, but only when it still describes this item:
 * a retained join is always the answer for its own `cut_id`. */
function kept(strip: Strip, targetId: string | null): Join | null {
  if (strip.status === "idle" || !targetId) return null;
  return strip.join && strip.join.cut_id === targetId ? strip.join : null;
}

/** Hold a typed override inside the range the audit accepts. */
function clamp(patch: PlanItemSplice): PlanItemSplice {
  const next: PlanItemSplice = { ...patch };
  for (const key of ["gap_ms", "crossfade_ms"] as const) {
    const value = next[key];
    if (typeof value === "number" && Number.isFinite(value)) {
      const [low, high] = BOUNDS[key];
      next[key] = Math.min(Math.max(value, low), high);
    }
  }
  return next;
}

/** What the splice engine will do to one approved cut, plus the three overrides
 * that change it. Read-only preview; the overrides are plan data and undoable. */
export function JoinStrip({ id, part, revision, items, item, render, disabled, onOverride }: JoinStripProps) {
  const { t, locale } = useLocale();
  const [strip, setStrip] = useState<Strip>({ status: "idle" });
  const target = item && JOIN_KINDS.includes(item.kind) ? item : null;
  const targetId = target?.id ?? null;
  // Keys, not identities: the effect must re-run when the draft changes, never
  // because a parent re-rendered with an equal array or render block.
  const itemsKey = JSON.stringify(items);
  const renderKey = JSON.stringify(render ?? null);

  useEffect(() => {
    // Nothing is fetched until a cut is selected: browsing the waveform costs
    // no analysis on the server.
    if (!targetId) {
      setStrip({ status: "idle" });
      return;
    }
    // The numbers already on screen survive the next preview: only a join for
    // this same cut is kept, so an unrelated draft edit no longer blanks the
    // gap and crossfade boxes for half a second.
    setStrip(previous => ({ status: "loading", join: kept(previous, targetId) }));
    // `/editor/joins` takes the episode edit lock, so a preview scheduled
    // while a save, render or audition is running loses the race and comes
    // back 409. `disabled` is in the deps: the preview runs when the lock
    // clears instead of leaving the error on screen until the next edit.
    if (disabled) return;
    const controller = new AbortController();
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void postJoins(id, part, revision, JSON.parse(itemsKey), JSON.parse(renderKey) ?? undefined, controller.signal)
        .then(result => {
          if (cancelled) return;
          setStrip({ status: "ready", join: result.joins.find(entry => entry.cut_id === targetId) ?? null });
        })
        .catch(error => {
          if (cancelled || (error as Error).name === "AbortError") return;
          setStrip(previous => ({
            status: "failed",
            error: error instanceof Error ? error.message : String(error),
            join: kept(previous, targetId),
          }));
        });
    }, JOIN_DEBOUNCE_MS);
    // A new selection or a new draft cancels the request in flight: the strip
    // never shows the previous cut's join.
    return () => { cancelled = true; window.clearTimeout(timer); controller.abort(); };
  }, [id, part, revision, targetId, itemsKey, renderKey, disabled]);

  if (!target) return null;

  const join = kept(strip, targetId);
  const override = target.splice ?? null;
  const milliseconds = (seconds: number) => Math.round(seconds * 1000);
  const signed = (value: number) => `${value > 0 ? "+" : ""}${formatDecimal(value, locale, 0)}`;

  function write(patch: PlanItemSplice) {
    const next: PlanItemSplice = { ...(override ?? {}), ...clamp(patch) };
    for (const key of Object.keys(next) as Array<keyof PlanItemSplice>) {
      if (next[key] === null || next[key] === undefined) delete next[key];
    }
    onOverride(Object.keys(next).length > 0 ? next : null);
  }

  function line(): string {
    if (strip.status === "loading") return t("editor.join.loading");
    if (strip.status === "failed") return `${t("editor.join.failed")} ${strip.error}`;
    if (!join) return t("editor.join.none");
    const known = GAP_SOURCES.find(entry => entry === join.gap_source);
    const source = known ? t(`editor.join.source.${known}`) : join.gap_source;
    return t("editor.join.strip", {
      start: signed(milliseconds(join.refined[0] - join.requested[0])),
      end: signed(milliseconds(join.refined[1] - join.requested[1])),
      gap: formatDecimal(join.gap_ms, locale, 0),
      source,
      crossfade: formatDecimal(join.crossfade_ms, locale, 0),
      curve: join.curve,
    });
  }

  const numeric = (value: number | null | undefined, fallback: number | null) =>
    typeof value === "number" && Number.isFinite(value) ? value : fallback ?? "";

  return (
    <div className="join-strip">
      {/* A 409 or a 422 is the whole answer the user gets, on a strip nobody is
          watching: it is announced and it is red, not muted body text. */}
      <span
        className="mono join-line"
        data-join-status={strip.status}
        role={strip.status === "failed" ? "status" : undefined}
        title={join && join.rules.length > 0 ? join.rules.join(" · ") : undefined}
      >
        {line()}
      </span>
      <label>
        {t("editor.join.gap")}
        <input
          type="number" min="0" max="2000" step="10" disabled={disabled}
          value={numeric(override?.gap_ms, join ? Math.round(join.gap_ms) : null)}
          onChange={event => {
            const value = event.target.valueAsNumber;
            write({ gap_ms: Number.isFinite(value) ? value : null });
          }}
        />
      </label>
      <label>
        {t("editor.join.crossfade")}
        <input
          type="number" min="0" max="500" step="1" disabled={disabled}
          value={numeric(override?.crossfade_ms, join ? Math.round(join.crossfade_ms) : null)}
          onChange={event => {
            const value = event.target.valueAsNumber;
            write({ crossfade_ms: Number.isFinite(value) ? value : null });
          }}
        />
      </label>
      <label title={t("editor.join.snapHint")}>
        <input
          type="checkbox" disabled={disabled}
          checked={override?.snap !== false}
          onChange={event => write({ snap: event.target.checked ? null : false })}
        />
        {t("editor.join.snap")}
      </label>
    </div>
  );
}
