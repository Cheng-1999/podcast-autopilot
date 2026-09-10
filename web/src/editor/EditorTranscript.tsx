import { useEffect, useMemo, useRef, useState } from "react";
import type { PlanItem, TranscriptSegment } from "../api/types";
import { formatTimeShort } from "../lib/format";
import { useLocale } from "../i18n";
import type { Selection } from "./draft";

/** One clickable unit: a transcribed word, or a whole segment when the
 * transcript carries no word timings. */
export interface TranscriptUnit {
  index: number;
  segmentId: number;
  text: string;
  start: number;
  end: number;
}

export interface UnitMark {
  className: string;
  itemId: string | null;
}

const PROPOSAL_KINDS = ["cut", "filler", "repeat"];
/** `plan-pauses` writes this prefix; such a cut only shortens silence between
 * words, so it never means the words around it are gone. */
const PAUSE_REASON = "pause ";
/** Share of a word an edit must cover before the word is decorated. */
const MARK_COVERAGE = 0.5;

/** Units of one segment: word spans when timings exist, else the whole line. */
export function segmentUnits(segment: TranscriptSegment): Array<Omit<TranscriptUnit, "index">> {
  const words = (segment.words ?? []).filter(word => Number.isFinite(word.start) && Number.isFinite(word.end) && word.end > word.start);
  if (!words.length) return [{ segmentId: segment.id, text: segment.text, start: segment.start, end: segment.end }];
  return words.map(word => ({ segmentId: segment.id, text: word.word, start: word.start, end: word.end }));
}

/** Flatten segments into one indexed unit list so a drag can cross segments. */
export function flattenUnits(segments: TranscriptSegment[]): TranscriptUnit[] {
  const units: TranscriptUnit[] = [];
  for (const segment of segments) for (const unit of segmentUnits(segment)) units.push({ ...unit, index: units.length });
  return units;
}

/** True when an edit covers at least half of the word — equivalently, when the
 * word's midpoint falls inside it. Whisper starts a word 0.2–0.4 s before the
 * audible onset, so a silence cut that ends just inside the first word of a
 * sentence must not strike that whole word out. */
export function coversUnit(item: PlanItem, start: number, end: number): boolean {
  const overlap = Math.min(item.end, end) - Math.max(item.start, start);
  if (overlap <= 0) return false;
  const span = end - start;
  return span <= 0 || overlap >= span * MARK_COVERAGE;
}

/** A pause cut removes silence between words, never the words themselves. */
function decorates(item: PlanItem): boolean {
  return PROPOSAL_KINDS.includes(item.kind) && !(item.reason ?? "").startsWith(PAUSE_REASON);
}

/** Edit decoration for a time range: enabled cuts win over protection, and a
 * disabled proposal is only a suggestion. */
export function markFor(start: number, end: number, items: PlanItem[]): UnitMark {
  const covers = (item: PlanItem) => coversUnit(item, start, end);
  const cut = items.find(item => item.enabled && decorates(item) && covers(item));
  if (cut) return { className: "tx-cut", itemId: cut.id };
  const protect = items.find(item => item.enabled && item.kind === "protect" && covers(item));
  if (protect) return { className: "tx-protect", itemId: protect.id };
  const proposal = items.find(item => !item.enabled && decorates(item) && covers(item));
  if (proposal) return { className: "tx-proposal", itemId: proposal.id };
  return { className: "", itemId: null };
}

/** Selection spanning two units in either drag direction. */
export function rangeBetween(units: TranscriptUnit[], from: number, to: number): Selection | null {
  const a = units[Math.min(from, to)], b = units[Math.max(from, to)];
  if (!a || !b) return null;
  return { start: a.start, end: b.end };
}

interface Props {
  segments: TranscriptSegment[];
  items: PlanItem[];
  currentTime: number;
  disabled: boolean;
  /** Start of the waveform window, so a manual window move can bring the same
   * words into view. */
  viewStart?: number;
  /** Bumped once per manual window move; the transcript follows only then. */
  viewMoveId?: number;
  onSeek: (time: number) => void;
  onSelect: (range: Selection) => void;
  /** null when the picked words carry no edit, so the inspector never stays
   * pinned to an item the selection has moved away from. */
  onSelectItem: (itemId: string | null) => void;
}

/** Transcript-driven editing: read the words, select them, cut what you read. */
export function EditorTranscript({ segments, items, currentTime, disabled, viewStart, viewMoveId, onSeek, onSelect, onSelectItem }: Props) {
  const { t, locale } = useLocale();
  const [query, setQuery] = useState("");
  const body = useRef<HTMLDivElement>(null);
  const activeRef = useRef<HTMLSpanElement>(null);
  const anchor = useRef<number | null>(null);
  const dragging = useRef(false);
  const scrolledAt = useRef(0);
  const programmatic = useRef(false);

  const units = useMemo(() => flattenUnits(segments), [segments]);
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return segments;
    return segments.filter(segment => segment.text.toLowerCase().includes(needle));
  }, [segments, query]);
  const marks = useMemo(() => units.map(unit => markFor(unit.start, unit.end, items)), [units, items]);
  const activeIndex = useMemo(() => units.findIndex(unit => currentTime >= unit.start && currentTime < unit.end), [units, currentTime]);
  const offsets = useMemo(() => {
    const map = new Map<number, number>();
    let running = 0;
    for (const segment of segments) { map.set(segment.id, running); running += segmentUnits(segment).length; }
    return map;
  }, [segments]);

  useEffect(() => {
    const element = activeRef.current;
    if (!element || Date.now() - scrolledAt.current < 3000) return;
    programmatic.current = true;
    element.scrollIntoView?.({ block: "nearest" });
  }, [activeIndex]);

  // The window move that triggers the scroll carries its own start; reading it
  // from a ref keeps the effect keyed to the move alone.
  const view = useRef({ units, viewStart });
  view.current = { units, viewStart };
  useEffect(() => {
    const pane = body.current;
    if (!viewMoveId || !pane || Date.now() - scrolledAt.current < 3000) return;
    const start = view.current.viewStart ?? 0;
    const index = view.current.units.findIndex(unit => unit.end > start);
    const element = index >= 0 ? pane.querySelector<HTMLElement>(`[data-unit="${index}"]`) : null;
    if (!element) return;
    programmatic.current = true;
    element.scrollIntoView?.({ block: "nearest" });
  }, [viewMoveId]);

  useEffect(() => {
    const stop = () => { dragging.current = false; };
    window.addEventListener("pointerup", stop);
    return () => window.removeEventListener("pointerup", stop);
  }, []);

  function pick(index: number, extend: boolean) {
    const from = extend && anchor.current !== null ? anchor.current : index;
    const range = rangeBetween(units, from, index);
    if (!range) return;
    if (!extend) anchor.current = index;
    onSelect(range);
    if (!extend) onSeek(units[index].start);
    if (!extend) onSelectItem(marks[index]?.itemId ?? null);
  }

  return <div className="editor-transcript-pane">
    <div className="tx-head">
      <span className="label-caps">{t("transcript.heading")}</span>
      <input type="text" className="dense-input" aria-label={t("transcript.search")} placeholder={t("transcript.search")}
        value={query} onChange={event => setQuery(event.target.value)} />
    </div>
    <div className="tx-body" ref={body} onScroll={() => {
      if (programmatic.current) { programmatic.current = false; return; }
      scrolledAt.current = Date.now();
    }} onPointerMove={event => {
      if (!dragging.current || disabled) return;
      const target = (event.target as HTMLElement | null)?.closest?.("[data-unit]");
      const index = target ? Number(target.getAttribute("data-unit")) : NaN;
      if (Number.isInteger(index)) pick(index, true);
    }}>
      {filtered.map(segment => {
        const base = offsets.get(segment.id) ?? 0;
        return <p className="tx-seg" key={segment.id}>
          <button type="button" className="tx-time mono" onClick={() => onSeek(segment.start)}>{formatTimeShort(segment.start, locale)}</button>
          {segmentUnits(segment).map((unit, position) => {
            const index = base + position;
            const mark = marks[index] ?? { className: "", itemId: null };
            const active = index === activeIndex;
            // Word text is printed exactly as transcribed: Whisper keeps the
            // separator inside the token (" career"), and Chinese has none at
            // all. `.tx-seg` preserves those spaces with `white-space: pre-wrap`.
            return <span key={index} data-unit={index} ref={active ? activeRef : undefined}
              className={`tx-word${mark.className ? ` ${mark.className}` : ""}${active ? " tx-active" : ""}`}
              role="button" tabIndex={disabled ? -1 : 0}
              onPointerDown={event => {
                if (disabled) return;
                event.preventDefault();
                dragging.current = true;
                pick(index, event.shiftKey);
              }}
              onKeyDown={event => {
                // Enter or Space picks the word; Shift+Enter extends from the
                // anchor. stopPropagation keeps Space off the transport.
                if (disabled || (event.key !== "Enter" && event.key !== " ")) return;
                event.preventDefault();
                event.stopPropagation();
                pick(index, event.shiftKey);
              }}>{unit.text}</span>;
          })}
        </p>;
      })}
      {filtered.length === 0 && <p className="tx-empty">{t("transcript.noResults")}</p>}
    </div>
  </div>;
}
