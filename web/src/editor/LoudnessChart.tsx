import { useCallback, useEffect, useRef, useState } from "react";
import type { LoudnessPoint } from "./qcApi";
import { paletteFor, withAlpha } from "./canvasTokens";

/** Loudness over time, drawn flat: 1 px lines, gridlines at 8 %, no fills on
 * the data. Short-term is the line to read, momentary the muted one behind it;
 * the target sits on a blue rule inside a ±2 LU band, and every true-peak
 * overshoot is a red tick on the time axis. */

/** Plot inset. Left leaves room for the LUFS labels, bottom for the clock. */
export const CHART_INSET = { left: 44, right: 8, top: 8, bottom: 16 } as const;

/** Anything below this is silence as far as the scale is concerned: ffmpeg
 * reports -120 (or worse) for a gap, and one of those would flatten the chart. */
export const SILENCE_FLOOR = -70;

/** At least this many LU above and below the target stay visible, so a part
 * sitting exactly on target still shows the band it sits in. */
const MIN_MARGIN = 6;

export interface LoudnessScale {
  width: number;
  height: number;
  /** Plot rectangle, in canvas pixels. */
  left: number;
  right: number;
  top: number;
  bottom: number;
  /** First and last second covered. */
  t0: number;
  t1: number;
  /** Loudest and quietest LUFS the axis shows. */
  lo: number;
  hi: number;
  xOf: (t: number) => number;
  yOf: (lufs: number) => number;
  timeAt: (x: number) => number;
}

const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));

/**
 * Maps a series onto a canvas of this size. Returns null when there is nothing
 * to draw (no points, or a box too small to hold a plot), which is also how the
 * caller knows not to paint.
 */
export function loudnessScale(points: LoudnessPoint[], targetI: number, width: number, height: number): LoudnessScale | null {
  if (points.length === 0) return null;
  const left = CHART_INSET.left;
  const right = width - CHART_INSET.right;
  const top = CHART_INSET.top;
  const bottom = height - CHART_INSET.bottom;
  if (right - left < 1 || bottom - top < 1) return null;

  const t0 = points[0].t;
  // A single point, or a series that never advances, still gets a full width.
  const t1 = points.at(-1)!.t > t0 ? points.at(-1)!.t : t0 + 1;

  let lo = targetI - MIN_MARGIN;
  let hi = targetI + MIN_MARGIN;
  for (const point of points) {
    for (const value of [point.m, point.s]) {
      if (!Number.isFinite(value) || value <= SILENCE_FLOOR) continue;
      lo = Math.min(lo, value);
      hi = Math.max(hi, value);
    }
  }
  lo = Math.floor(lo) - 1;
  hi = Math.ceil(hi) + 1;

  const spanX = t1 - t0;
  const spanY = hi - lo;
  return {
    width, height, left, right, top, bottom, t0, t1, lo, hi,
    xOf: t => left + clamp((t - t0) / spanX, 0, 1) * (right - left),
    yOf: lufs => top + clamp((hi - lufs) / spanY, 0, 1) * (bottom - top),
    timeAt: x => t0 + clamp((x - left) / (right - left), 0, 1) * spanX,
  };
}

export interface OvershootMark {
  t: number;
  tp: number;
  x: number;
}

/** Windows whose true peak went over the ceiling, with the x they are marked
 * at. Ticks within a pixel of each other collapse into one: a long overshoot is
 * one mark to look at, not forty stacked on the same column. */
export function overshootMarks(points: LoudnessPoint[], targetTp: number, scale: LoudnessScale | null): OvershootMark[] {
  if (!scale) return [];
  const marks: OvershootMark[] = [];
  for (const point of points) {
    if (!Number.isFinite(point.tp) || point.tp <= targetTp) continue;
    const x = Math.round(scale.xOf(point.t));
    const previous = marks.at(-1);
    if (previous && previous.x === x) {
      // Keep the worst peak of the column, so the tooltip never understates it.
      if (point.tp > previous.tp) marks[marks.length - 1] = { t: point.t, tp: point.tp, x };
      continue;
    }
    marks.push({ t: point.t, tp: point.tp, x });
  }
  return marks;
}

/** Horizontal gridlines: the target, the two band edges, and whole multiples of
 * 6 LU away from the target that still fit the axis. */
export function gridValues(scale: LoudnessScale, targetI: number): number[] {
  const values = new Set<number>([targetI, targetI - 2, targetI + 2]);
  for (let step = 6; step <= 48; step += 6) {
    if (targetI - step >= scale.lo) values.add(targetI - step);
    if (targetI + step <= scale.hi) values.add(targetI + step);
  }
  return [...values].filter(value => value >= scale.lo && value <= scale.hi).sort((a, b) => a - b);
}

function line(context: CanvasRenderingContext2D, points: LoudnessPoint[], value: (point: LoudnessPoint) => number, scale: LoudnessScale, color: string) {
  context.strokeStyle = color;
  context.lineWidth = 1;
  context.beginPath();
  let open = false;
  for (const point of points) {
    const raw = value(point);
    if (!Number.isFinite(raw) || raw <= SILENCE_FLOOR) { open = false; continue; }
    // Half-pixel offsets keep a 1 px stroke one pixel wide, not a grey smear.
    const x = Math.round(scale.xOf(point.t)) + 0.5;
    const y = Math.round(scale.yOf(raw)) + 0.5;
    if (open) context.lineTo(x, y); else context.moveTo(x, y);
    open = true;
  }
  context.stroke();
}

export function drawLoudness(
  canvas: HTMLCanvasElement,
  points: LoudnessPoint[],
  targetI: number,
  targetTp: number,
  formatTime: (seconds: number) => string,
): LoudnessScale | null {
  const context = canvas.getContext?.("2d");
  if (!context) return null;
  const scale = loudnessScale(points, targetI, canvas.width, canvas.height);
  context.clearRect(0, 0, canvas.width, canvas.height);
  if (!scale) return null;
  const palette = paletteFor(canvas);

  // The tolerance band first, so every line sits on top of it.
  context.fillStyle = withAlpha(palette["--semantic-blue"], 0.08);
  const bandTop = scale.yOf(targetI + 2);
  context.fillRect(scale.left, bandTop, scale.right - scale.left, scale.yOf(targetI - 2) - bandTop);

  context.font = "10px ui-monospace, SFMono-Regular, Menlo, monospace";
  context.textBaseline = "middle";
  for (const value of gridValues(scale, targetI)) {
    const y = Math.round(scale.yOf(value)) + 0.5;
    context.strokeStyle = value === targetI ? palette["--semantic-blue"] : withAlpha(palette["--text-muted"], 0.08);
    context.lineWidth = 1;
    context.beginPath();
    context.moveTo(scale.left, y);
    context.lineTo(scale.right, y);
    context.stroke();
    context.fillStyle = value === targetI ? palette["--semantic-blue"] : palette["--text-muted"];
    context.textAlign = "right";
    context.fillText(String(value), scale.left - 6, y);
  }

  line(context, points, point => point.m, scale, palette["--text-muted"]);
  line(context, points, point => point.s, scale, palette["--text-primary"]);

  // True-peak overshoots: red ticks standing on the time axis.
  context.strokeStyle = palette["--semantic-red"];
  context.lineWidth = 1;
  for (const mark of overshootMarks(points, targetTp, scale)) {
    const x = mark.x + 0.5;
    context.beginPath();
    context.moveTo(x, scale.bottom);
    context.lineTo(x, scale.bottom - 6);
    context.stroke();
  }

  context.strokeStyle = withAlpha(palette["--text-muted"], 0.3);
  context.beginPath();
  context.moveTo(scale.left, Math.round(scale.bottom) + 0.5);
  context.lineTo(scale.right, Math.round(scale.bottom) + 0.5);
  context.stroke();

  context.fillStyle = palette["--text-muted"];
  context.textAlign = "left";
  context.fillText(formatTime(scale.t0), scale.left, scale.bottom + 8);
  context.textAlign = "right";
  context.fillText(formatTime(scale.t1), scale.right, scale.bottom + 8);
  return scale;
}

export interface LoudnessChartProps {
  points: LoudnessPoint[];
  targetI: number;
  targetTp: number;
  label: string;
  formatTime: (seconds: number) => string;
  /** Clicking the plot seeks: x becomes a second on the part's timeline. Left
   * out when the series does not share the transport's timeline (an edited
   * export), and the plot then does not seek at all rather than seek wrong. */
  onSeek?: (seconds: number) => void;
}

/** The canvas itself. Sizing comes from a ResizeObserver so the plot follows the
 * inspector column; a browser (or a test document) without one draws once at the
 * width it first measured. */
export function LoudnessChart({ points, targetI, targetTp, label, formatTime, onSeek }: LoudnessChartProps) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ width: 0, height: 140 });

  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const measure = () => {
      const width = Math.round(element.parentElement?.clientWidth ?? element.clientWidth);
      if (width > 0) setSize(current => (current.width === width ? current : { ...current, width }));
    };
    measure();
    if (typeof ResizeObserver === "undefined" || !element.parentElement) return;
    const observer = new ResizeObserver(measure);
    observer.observe(element.parentElement);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const element = canvas.current;
    if (!element || size.width <= 0) return;
    element.width = size.width;
    element.height = size.height;
    drawLoudness(element, points, targetI, targetTp, formatTime);
  }, [points, targetI, targetTp, size, formatTime]);

  const seek = useCallback((event: React.MouseEvent<HTMLCanvasElement>) => {
    const element = event.currentTarget;
    const box = element.getBoundingClientRect();
    if (box.width <= 0) return;
    const scale = loudnessScale(points, targetI, element.width || box.width, element.height || size.height);
    if (!scale) return;
    onSeek?.(scale.timeAt((event.clientX - box.left) * ((element.width || box.width) / box.width)));
  }, [points, targetI, onSeek, size.height]);

  return (
    <div className="qc-loudness-plot">
      <canvas ref={canvas} className="qc-loudness-canvas" role="img" aria-label={label}
        data-seekable={onSeek ? "true" : "false"} onClick={onSeek ? seek : undefined} />
    </div>
  );
}
