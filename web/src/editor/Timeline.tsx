import { useEffect, useRef, useState } from "react";
import type { PlanItem } from "../api/types";
import { resampleForView } from "../lib/waveform";
import type { Selection } from "./draft";

interface Props {
  peaks: number[][]; duration: number; items: PlanItem[]; selection: Selection;
  time: number; zoom: number; offset: number; label: string; disabled: boolean;
  onSelect: (range: Selection) => void; onSeek: (time: number) => void;
}
export function Timeline({ peaks, duration, items, selection, time, zoom, offset, label, disabled, onSelect, onSeek }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ anchor: number; kind: "start" | "end" | "range" } | null>(null);
  const [width, setWidth] = useState(800);
  const span = duration / zoom || 1;
  const start = Math.min(offset, Math.max(0, duration - span));
  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(1, Math.floor(entries[0].contentRect.width))));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const element = canvas.current;
    const ctx = element?.getContext("2d");
    if (!element || !ctx) return;
    const dpr = window.devicePixelRatio || 1;
    element.width = width * dpr; element.height = 200 * dpr;
    ctx.scale(dpr, dpr);
    ctx.fillStyle = "#0f1216"; ctx.fillRect(0, 0, width, 200);
    const x = (seconds: number) => (seconds - start) / span * width;
    ctx.fillStyle = "#78a8eb";
    resampleForView(peaks, duration, start, start + span, width).forEach(([low, high], index) => {
      ctx.fillRect(index, 105 - high / 32768 * 70, 1, Math.max(1, (high - low) / 32768 * 70));
    });
    items.filter(item => item.enabled && ["cut", "filler", "repeat"].includes(item.kind)).forEach(item => {
      ctx.fillStyle = "rgba(229,72,77,.30)"; ctx.fillRect(x(item.start), 30, x(item.end) - x(item.start), 160);
    });
    ctx.font = "11px monospace"; ctx.fillStyle = "#a4aebb";
    const ticks = Math.max(2, Math.floor(width / 100));
    for (let i = 0; i < ticks; i++) {
      const seconds = start + span * i / ticks;
      ctx.fillText(`${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(1).padStart(4, "0")}`, i * width / ticks + 3, 18);
    }
    ctx.fillStyle = "rgba(79,176,156,.25)";
    ctx.fillRect(x(selection.start), 28, x(selection.end) - x(selection.start), 166);
    ctx.strokeStyle = "#62d5b8"; ctx.lineWidth = 2;
    for (const point of [selection.start, selection.end]) {
      ctx.beginPath(); ctx.moveTo(x(point), 28); ctx.lineTo(x(point), 194); ctx.stroke();
      ctx.fillStyle = "#62d5b8"; ctx.fillRect(x(point) - 4, 28, 8, 10);
    }
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x(time), 24); ctx.lineTo(x(time), 198); ctx.stroke();
  }, [peaks, duration, items, selection, time, width, span, start]);
  function point(clientX: number) {
    const rect = canvas.current!.getBoundingClientRect();
    return Math.max(0, Math.min(duration, start + Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)) * span));
  }
  return <canvas ref={canvas} className="editor-timeline" aria-label={label} role="img"
    onPointerDown={event => {
      if (disabled) return;
      const value = point(event.clientX);
      const tolerance = span * 8 / width;
      const kind = Math.abs(value - selection.start) < tolerance ? "start" : Math.abs(value - selection.end) < tolerance ? "end" : "range";
      drag.current = { anchor: value, kind };
      event.currentTarget.setPointerCapture(event.pointerId);
      if (kind === "range") { onSelect({ start: value, end: value }); onSeek(value); }
    }}
    onPointerMove={event => {
      if (!drag.current || disabled) return;
      const value = point(event.clientX);
      const { anchor, kind } = drag.current;
      if (kind === "start") onSelect({ start: Math.min(value, selection.end), end: selection.end });
      else if (kind === "end") onSelect({ start: selection.start, end: Math.max(value, selection.start) });
      else onSelect({ start: Math.min(anchor, value), end: Math.max(anchor, value) });
    }}
    onPointerUp={event => { drag.current = null; event.currentTarget.releasePointerCapture(event.pointerId); }}
    onPointerCancel={() => { drag.current = null; }} />;
}
