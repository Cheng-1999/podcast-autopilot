import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import type { PlanItem, SplitPoint, TranscriptSegment } from "../api/types";
import { formatTimeShort } from "../lib/format";
import { useLocale } from "../i18n";
import type { NumberedSplit, Selection } from "./draft";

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

/** One occurrence of the search query: the units it covers and the time span
 * they span, which is what the playhead and the selection move to. */
export interface TranscriptHit {
  units: number[];
  start: number;
  end: number;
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
  return coversSpan(item, start, end);
}

/** Same coverage rule for anything with a start and an end, so an editorial
 * keep mark decorates exactly the words an edit of that span would. */
export function coversSpan(span: { start: number; end: number }, start: number, end: number): boolean {
  const overlap = Math.min(span.end, end) - Math.max(span.start, start);
  if (overlap <= 0) return false;
  const width = end - start;
  return width <= 0 || overlap >= width * MARK_COVERAGE;
}

/** Keep decoration per unit: every covered word is marked, and the first word
 * of each run also opens it, which is where the green border is drawn. */
export function keepMarks(units: TranscriptUnit[], keeps: Array<{ start: number; end: number }>): string[] {
  let previous = false;
  return units.map(unit => {
    const inside = keeps.some(keep => coversSpan(keep, unit.start, unit.end));
    const className = !inside ? "" : previous ? "tx-keep" : "tx-keep tx-keep-open";
    previous = inside;
    return className;
  });
}

/** Structure boundaries grouped by the segment they are drawn above: the first
 * segment that has not ended before the boundary. A boundary past the last
 * word has nothing to sit above and is dropped. */
export function structureBoundaries(
  segments: TranscriptSegment[],
  structure: Array<{ start: number; title: string }>,
): Map<number, Array<{ start: number; title: string }>> {
  return boundariesAt(segments, structure, section => section.start);
}

/** Episode splits grouped the same way, so the split rule and the structure
 * rule land above the same word a boundary at that time would. */
export function splitBoundaries<T extends SplitPoint>(segments: TranscriptSegment[], splits: T[]): Map<number, T[]> {
  return boundariesAt(segments, splits, split => split.at);
}

function boundariesAt<T>(segments: TranscriptSegment[], entries: T[], timeOf: (entry: T) => number): Map<number, T[]> {
  const map = new Map<number, T[]>();
  for (const entry of [...entries].sort((a, b) => timeOf(a) - timeOf(b))) {
    const segment = segments.find(candidate => candidate.end > timeOf(entry));
    if (!segment) continue;
    map.set(segment.id, [...(map.get(segment.id) ?? []), entry]);
  }
  return map;
}

/** A pause cut removes silence between words, never the words themselves. */
function decorates(item: PlanItem): boolean {
  return PROPOSAL_KINDS.includes(item.kind) && !(item.reason ?? "").startsWith(PAUSE_REASON);
}

/** Edit decoration for a time range: enabled cuts win over protection, and a
 * disabled proposal is only a suggestion. */
export function markFor(start: number, end: number, items: PlanItem[]): UnitMark {
  const covers = (item: PlanItem) => coversUnit(item, start, end);
  // Removed audio outranks muted audio: when both cover these words the words
  // are gone, whichever one the plan happens to list first.
  const covering = items.filter(item => item.enabled && decorates(item) && covers(item));
  const cut = covering.find(item => item.mode !== "mute") ?? covering[0];
  // A muted span keeps its words in place and its time on the clock: grey, not
  // the red of audio that will be gone.
  if (cut) return { className: cut.mode === "mute" ? "tx-mute" : "tx-cut", itemId: cut.id };
  const protect = items.find(item => item.enabled && item.kind === "protect" && covers(item));
  if (protect) return { className: "tx-protect", itemId: protect.id };
  const proposal = items.find(item => !item.enabled && decorates(item) && covers(item));
  if (proposal) return { className: "tx-proposal", itemId: proposal.id };
  return { className: "", itemId: null };
}

/** Every occurrence of the query, in time order. The needle is matched against
 * the segment's own text rather than one token at a time, so a match that runs
 * across two Whisper tokens (" care" + "er" = " career") is still one hit; the
 * units it covers are the ones whose characters fall inside it. Case
 * insensitive, and a plain substring for Chinese, which has no word breaks. */
export function findHits(segments: TranscriptSegment[], query: string): TranscriptHit[] {
  const needle = query.trim().toLowerCase();
  const hits: TranscriptHit[] = [];
  if (!needle) return hits;
  let base = 0;
  for (const segment of segments) {
    const units = segmentUnits(segment);
    // Character range of each unit inside the segment text: unit texts
    // concatenate back to it exactly, separators included.
    const spans: Array<{ from: number; to: number }> = [];
    let cursor = 0;
    for (const unit of units) { spans.push({ from: cursor, to: cursor + unit.text.length }); cursor += unit.text.length; }
    const haystack = segment.text.toLowerCase();
    for (let at = haystack.indexOf(needle); at >= 0; at = haystack.indexOf(needle, at + needle.length)) {
      const stop = at + needle.length;
      const covered: number[] = [];
      spans.forEach((span, position) => { if (span.from < stop && span.to > at) covered.push(position); });
      if (!covered.length) continue;
      hits.push({
        units: covered.map(position => base + position),
        start: units[covered[0]].start,
        end: units[covered[covered.length - 1]].end,
      });
    }
    base += units.length;
  }
  return hits;
}

/** Unit index -> index of the hit covering it, for decorating the words. */
export function hitIndexByUnit(hits: TranscriptHit[]): Map<number, number> {
  const map = new Map<number, number>();
  hits.forEach((hit, at) => { for (const unit of hit.units) map.set(unit, at); });
  return map;
}

/** Where a fresh query starts: the first hit at or after the playhead, so
 * searching runs forward from where you are, wrapping to the top when every
 * hit is behind it. */
export function hitAfter(hits: TranscriptHit[], time: number): number {
  const at = hits.findIndex(hit => hit.start >= time);
  return at >= 0 ? at : 0;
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
  /** Editorial keep marks: read-only, they decorate words and change nothing. */
  keeps?: Array<{ start: number; end: number }>;
  /** Editorial structure boundaries, drawn as a titled rule in the flow. */
  structure?: Array<{ start: number; title: string }>;
  /** Episode splits, drawn as the same rule with the episode number on it. */
  splits?: NumberedSplit[];
}

/** Transcript-driven editing: read the words, select them, cut what you read. */
export function EditorTranscript({ segments, items, currentTime, disabled, viewStart, viewMoveId, keeps, structure, splits, onSeek, onSelect, onSelectItem }: Props) {
  const { t, locale } = useLocale();
  const [query, setQuery] = useState("");
  const body = useRef<HTMLDivElement>(null);
  const activeRef = useRef<HTMLSpanElement>(null);
  const anchor = useRef<number | null>(null);
  const dragging = useRef(false);
  const scrolledAt = useRef(0);
  const programmatic = useRef(false);

  const units = useMemo(() => flattenUnits(segments), [segments]);
  const hits = useMemo(() => findHits(segments, query), [segments, query]);
  const hitOfUnit = useMemo(() => hitIndexByUnit(hits), [hits]);
  const [cursor, setCursor] = useState(0);
  const marks = useMemo(() => units.map(unit => markFor(unit.start, unit.end, items)), [units, items]);
  const keepClasses = useMemo(() => keepMarks(units, keeps ?? []), [units, keeps]);
  const boundaries = useMemo(() => structureBoundaries(segments, structure ?? []), [segments, structure]);
  const splitLines = useMemo(() => splitBoundaries(segments, splits ?? []), [segments, splits]);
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

  // Search is navigation, not a filter: the whole transcript stays on screen
  // and the current hit pulls the pane, the playhead and the selection to it.
  // Reassigned every render so the query effect below always calls the latest
  // hits and callbacks while staying keyed to the query alone.
  const jump = useRef((_index: number) => {});
  jump.current = (index: number) => {
    const hit = hits[index];
    if (!hit) return;
    setCursor(index);
    const element = body.current?.querySelector<HTMLElement>(`[data-unit="${hit.units[0]}"]`);
    // This scroll is ours, so it must not start the three second window that
    // keeps the playhead from stealing the view after a manual scroll.
    if (element) { programmatic.current = true; element.scrollIntoView?.({ block: "nearest" }); }
    onSeek(hit.start);
    onSelect({ start: hit.start, end: hit.end });
    onSelectItem(null);
  };
  const playhead = useRef(currentTime);
  playhead.current = currentTime;
  // Keyed to the query and the transcript length, never to the hit array
  // identity: an identity that changes every render would re-seek every render.
  const queryKey = `${query.trim().toLowerCase()} ${units.length}`;
  useEffect(() => {
    if (!hits.length) { setCursor(0); return; }
    jump.current(hitAfter(hits, playhead.current));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queryKey]);

  function step(delta: number) {
    if (!hits.length) return;
    jump.current((cursor + delta + hits.length) % hits.length);
  }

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
      <div className="tx-search">
        <input type="text" className="dense-input" aria-label={t("transcript.search")} placeholder={t("transcript.search")}
          value={query} onChange={event => setQuery(event.target.value)} onKeyDown={event => {
            // Enter walks the hits the way a browser find bar does; Escape
            // gives the words back without touching the plan.
            if (event.key === "Enter") { event.preventDefault(); event.stopPropagation(); step(event.shiftKey ? -1 : 1); }
            else if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setQuery(""); }
          }} />
        <span className="tx-count mono" role="status"
          aria-label={t("transcript.matchCount", { current: hits.length ? cursor + 1 : 0, total: hits.length })}>
          {hits.length ? cursor + 1 : 0} / {hits.length}
        </span>
        <button type="button" className="dense-btn tx-step" aria-label={t("transcript.previous")}
          disabled={!hits.length} onClick={() => step(-1)}>‹</button>
        <button type="button" className="dense-btn tx-step" aria-label={t("transcript.next")}
          disabled={!hits.length} onClick={() => step(1)}>›</button>
        {query !== "" && <button type="button" className="dense-btn tx-step" aria-label={t("transcript.clear")}
          onClick={() => setQuery("")}>×</button>}
      </div>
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
      {segments.map(segment => {
        const base = offsets.get(segment.id) ?? 0;
        return <Fragment key={segment.id}>
        {(splitLines.get(segment.id) ?? []).map(split => <p className="tx-structure tx-split" key={`split-${split.id}`} data-episode={split.episode}>
          <span className="tx-split-number mono tabular-nums">{split.episode}</span>
          <span className="tx-structure-title">{split.title}</span>
        </p>)}
        {(boundaries.get(segment.id) ?? []).map(section => <p className="tx-structure" key={`structure-${section.start}`}>
          <span className="tx-structure-title">{section.title}</span>
        </p>)}
        <p className="tx-seg">
          <button type="button" className="tx-time mono" onClick={() => onSeek(segment.start)}>{formatTimeShort(segment.start, locale)}</button>
          {segmentUnits(segment).map((unit, position) => {
            const index = base + position;
            const mark = marks[index] ?? { className: "", itemId: null };
            const active = index === activeIndex;
            // Word text is printed exactly as transcribed: Whisper keeps the
            // separator inside the token (" career"), and Chinese has none at
            // all. `.tx-seg` preserves those spaces with `white-space: pre-wrap`.
            const keepClass = keepClasses[index] ?? "";
            const hit = hitOfUnit.get(index);
            const hitClass = hit === undefined ? "" : hit === cursor ? " tx-hit tx-hit-current" : " tx-hit";
            return <span key={index} data-unit={index} ref={active ? activeRef : undefined}
              className={`tx-word${mark.className ? ` ${mark.className}` : ""}${keepClass ? ` ${keepClass}` : ""}${active ? " tx-active" : ""}${hitClass}`}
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
        </p>
        </Fragment>;
      })}
    </div>
  </div>;
}
