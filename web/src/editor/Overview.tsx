import { useEffect, useRef, useState } from "react";
import type { PlanItem } from "../api/types";
import type { NumberedSplit } from "./draft";
import { resampleForView } from "../lib/waveform";
import { paletteFor, withAlpha } from "./canvasTokens";
import { splitRules } from "./splitRules";
import { useLocale } from "../i18n";

export const OVERVIEW_HEIGHT = 44;

/** Window start for a pointer at `fraction` of the minimap width: the pointer
 * centres the viewport, clamped to the recording. */
export function offsetFromFraction(fraction: number, duration: number, span: number): number {
  if (!Number.isFinite(fraction) || !Number.isFinite(duration) || duration <= 0) return 0;
  const width = Number.isFinite(span) && span > 0 ? Math.min(span, duration) : duration;
  const centre = Math.max(0, Math.min(1, fraction)) * duration;
  return Math.max(0, Math.min(Math.max(0, duration - width), centre - width / 2));
}

/** Pixel rectangle of the detail viewport inside a minimap `pixels` wide. */
export function viewportRect(offset: number, duration: number, span: number, pixels: number): { x: number; width: number } {
  if (!Number.isFinite(duration) || duration <= 0 || pixels <= 0) return { x: 0, width: 0 };
  const width = Number.isFinite(span) && span > 0 ? Math.min(span, duration) : duration;
  const start = Math.max(0, Math.min(Math.max(0, duration - width), Number.isFinite(offset) ? offset : 0));
  return { x: start / duration * pixels, width: Math.max(2, width / duration * pixels) };
}

interface Props {
  peaks: number[][];
  duration: number;
  items: PlanItem[];
  /** Episode boundaries, drawn as dashed rules over the whole recording. */
  splits?: NumberedSplit[];
  offset: number;
  span: number;
  time: number;
  disabled: boolean;
  onOffset: (offset: number) => void;
}

/** Whole-recording minimap: cut and protect ticks plus the detail viewport. */
export function Overview({ peaks, duration, items, splits, offset, span, time, disabled, onOffset }: Props) {
  const { t } = useLocale();
  const canvas = useRef<HTMLCanvasElement>(null);
  const dragging = useRef(false);
  const [width, setWidth] = useState(800);
  useEffect(() => {
    const element = canvas.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(1, Math.floor(entries[0].contentRect.width))));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const element = canvas.current;
    // A headless or canvas-less environment simply shows no minimap.
    let ctx: CanvasRenderingContext2D | null = null;
    try { ctx = element?.getContext?.("2d") ?? null; } catch { ctx = null; }
    if (!element || !ctx) return;
    const height = OVERVIEW_HEIGHT;
    const dpr = globalThis.devicePixelRatio || 1;
    element.width = Math.max(1, Math.round(width * dpr));
    element.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const palette = paletteFor(element);
    const wave = withAlpha(palette["--semantic-blue"], 0.55);
    ctx.fillStyle = palette["--surface-bg"];
    ctx.fillRect(0, 0, width, height);
    const x = (seconds: number) => duration > 0 ? Math.max(0, Math.min(width, seconds / duration * width)) : 0;
    const centre = height / 2, amplitude = height / 2 - 3;
    const columns = resampleForView(peaks, duration, 0, duration, width);
    ctx.fillStyle = wave;
    columns.forEach(([low, high], index) => {
      const upper = Math.min(1, Math.max(-1, high / 32768)) * amplitude;
      const lower = Math.min(1, Math.max(-1, low / 32768)) * amplitude;
      ctx.fillRect(index / columns.length * width, centre - upper, width / columns.length, Math.max(0.5, upper - lower));
    });
    for (const item of items) {
      if (!item.enabled) continue;
      if (item.kind === "protect") ctx.fillStyle = palette["--semantic-amber"];
      else if (["cut", "filler", "repeat"].includes(item.kind)) ctx.fillStyle = palette["--semantic-red"];
      else continue;
      ctx.fillRect(x(item.start), 0, Math.max(1, x(item.end) - x(item.start)), 4);
    }
    // Episode boundaries: a white dashed rule with the episode number, drawn
    // over the ticks and under the viewport box.
    const rules = splitRules(splits ?? [], 0, duration, width);
    if (rules.length) {
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = palette["--text-primary"];
      ctx.lineWidth = 1;
      ctx.font = "9px monospace";
      ctx.fillStyle = palette["--text-primary"];
      for (const rule of rules) {
        ctx.beginPath();
        ctx.moveTo(Math.round(rule.x) + 0.5, 0);
        ctx.lineTo(Math.round(rule.x) + 0.5, height);
        ctx.stroke();
        ctx.fillText(rule.label, Math.min(width - 10, rule.x + 2), 9);
      }
      ctx.restore();
    }
    ctx.strokeStyle = withAlpha(palette["--text-primary"], 0.7);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x(time) + 0.5, 0);
    ctx.lineTo(x(time) + 0.5, height);
    ctx.stroke();
    const view = viewportRect(offset, duration, span, width);
    ctx.fillStyle = withAlpha(palette["--semantic-blue"], 0.14);
    ctx.fillRect(view.x, 0, view.width, height);
    ctx.strokeStyle = palette["--semantic-blue"];
    ctx.strokeRect(view.x + 0.5, 0.5, Math.max(1, view.width - 1), height - 1);
  }, [peaks, duration, items, splits, offset, span, time, width]);
  function moveTo(clientX: number) {
    const element = canvas.current;
    if (!element || disabled) return;
    const rect = element.getBoundingClientRect();
    onOffset(offsetFromFraction((clientX - rect.left) / (rect.width || 1), duration, span));
  }
  return <canvas
    ref={canvas}
    className="editor-overview"
    style={{ height: OVERVIEW_HEIGHT }}
    role="img"
    aria-label={t("editor.overview")}
    onPointerDown={event => {
      if (disabled) return;
      dragging.current = true;
      event.currentTarget.setPointerCapture?.(event.pointerId);
      moveTo(event.clientX);
    }}
    onPointerMove={event => { if (dragging.current) moveTo(event.clientX); }}
    onPointerUp={event => { dragging.current = false; event.currentTarget.releasePointerCapture?.(event.pointerId); }}
    onPointerCancel={() => { dragging.current = false; }}
  />;
}
