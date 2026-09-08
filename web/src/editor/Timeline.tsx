import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { mediaUrl } from "../api/client";
import { loadWavWindow } from "./wavPeaks";
import { useLocale } from "../i18n";
import type { PlanItem } from "../api/types";
import { resampleForView } from "../lib/waveform";
import type { Selection } from "./draft";

interface Props {
  id: string; part: string;
  peaks: number[][]; duration: number; items: PlanItem[]; selection: Selection;
  time: number; zoom: number; offset: number; label: string; disabled: boolean;
  onSelect: (range: Selection) => void; onSeek: (time: number) => void;
}
export function Timeline({ id, part, peaks, duration, items, selection, time, zoom, offset, label, disabled, onSelect, onSeek }: Props) {
  const { t } = useLocale();
  const canvas = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ anchor: number; kind: "start" | "end" | "range" } | null>(null);
  const [width, setWidth] = useState(800);
  const span = duration / zoom || 1;
  const start = Math.min(offset, Math.max(0, duration - span));
  const [window, setWindow] = useState({ start, end: start + span });
  useEffect(() => {
    const timer = globalThis.setTimeout(() => setWindow({ start, end: start + span }), 200);
    return () => globalThis.clearTimeout(timer);
  }, [start, span]);
  const detail = useQuery({
    queryKey: ["waveform-detail", id, part, window.start, window.end, width],
    queryFn: ({ signal }) => loadWavWindow(mediaUrl(id, `parts/${encodeURIComponent(part)}/${encodeURIComponent(part)}.clean.wav`), window.start, window.end, Math.min(4000, width), signal),
    enabled: duration > 0 && window.end - window.start <= 120,
    staleTime: 60000, gcTime: 60000, retry: false,
  });
  const detailed = detail.data && window.start === start && window.end === start + span && span <= 120;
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
    const dpr = globalThis.devicePixelRatio || 1;
    element.width = width * dpr; element.height = 200 * dpr;
    ctx.scale(dpr, dpr);
    ctx.fillStyle = "#0f1216"; ctx.fillRect(0, 0, width, 200);
    const x = (seconds: number) => (seconds - start) / span * width;
    ctx.strokeStyle = "#28323e"; ctx.lineWidth = 1;
    for (const y of [35, 70, 105, 140, 175]) {
      ctx.beginPath(); ctx.moveTo(0, y + 0.5); ctx.lineTo(width, y + 0.5); ctx.stroke();
    }
    // Linear, fixed full-scale amplitude: no invented gaps or per-bucket gain.
    ctx.fillStyle = "#41638e";
    // Never stretch low-resolution overview buckets into a detail view.
    const columns = detailed ? detail.data!.peaks : span > 120 ? resampleForView(peaks, duration, start, start + span, width) : [];
    columns.forEach(([low, high], index) => {
      const x = index / columns.length * width;
      ctx.fillRect(x, 105 - high / 32768 * 70, width / columns.length, Math.max(0.5, (high - low) / 32768 * 70));
    });
    if (detailed) {
      ctx.fillStyle = "#8ab7ef";
      detail.data!.rms.forEach((rms, index, values) => {
        const height = Math.min(70, rms / 32768 * 70);
        ctx.fillRect(index / values.length * width, 105 - height, width / values.length, height * 2);
      });
    }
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
  }, [peaks, duration, items, selection, time, width, span, start, detailed, detail.data]);
  function point(clientX: number) {
    const rect = canvas.current!.getBoundingClientRect();
    return Math.max(0, Math.min(duration, start + Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)) * span));
  }
  return <div data-tour="waveform"><p role="status">{t(span > 120 ? "editor.overviewHint" : detailed ? "editor.detailReady" : detail.isError ? "editor.detailFailed" : "editor.detailLoading")}</p>
    {span <= 120 && detail.isError && <button className="dense-btn" disabled={detail.isFetching} onClick={() => void detail.refetch()}>{t("review.aiSetupRetry")}</button>}
    <canvas ref={canvas} className="editor-timeline" aria-label={label} role="img"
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
    onPointerCancel={() => { drag.current = null; }} /></div>;
}
