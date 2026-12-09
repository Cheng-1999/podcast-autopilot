import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { mediaUrl } from "../api/client";
import { loadWavWindow } from "./wavPeaks";
import { useLocale } from "../i18n";
import type { PlanItem } from "../api/types";
import type { NumberedSplit } from "./draft";
import { resampleForView } from "../lib/waveform";
import { splitRules } from "./splitRules";
import type { Selection } from "./draft";

interface Props {
  id: string; part: string;
  peaks: number[][]; duration: number; items: PlanItem[]; selection: Selection;
  /** Episode boundaries inside the window, drawn as dashed rules. */
  splits?: NumberedSplit[];
  time: number; zoom: number; offset: number; label: string; disabled: boolean;
  onSelect: (range: Selection) => void; onSeek: (time: number) => void;
}
export function Timeline({ id, part, peaks, duration, items, splits, selection, time, zoom, offset, label, disabled, onSelect, onSeek }: Props) {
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
  const [channelCount, setChannelCount] = useState(1);
  useEffect(() => { if (detail.data) setChannelCount(detail.data.channels.length); }, [detail.data]);
  const lanes = span > 120 ? 1 : channelCount;
  const height = 32 + lanes * 152;
  const channelLabel = (index: number) => span > 120 ? t("editor.combinedOverview") : lanes === 1 ? t("editor.mono") : lanes === 2 ? t(index === 0 ? "editor.left" : "editor.right") : t("editor.channel", { number: index + 1 });
  const laneLabels = Array.from({ length: lanes }, (_, index) => channelLabel(index)).join(" / ");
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
    element.width = width * dpr; element.height = height * dpr;
    ctx.scale(dpr, dpr);
    ctx.fillStyle = "#0f1216"; ctx.fillRect(0, 0, width, height);
    const x = (seconds: number) => (seconds - start) / span * width;
    for (let lane = 0; lane < lanes; lane++) {
      const top = 32 + lane * 152, center = top + 76, amplitude = 56;
      ctx.strokeStyle = "#28323e"; ctx.lineWidth = 1;
      for (const y of [top, center - amplitude / 2, center, center + amplitude / 2]) {
        ctx.beginPath(); ctx.moveTo(0, y + 0.5); ctx.lineTo(width, y + 0.5); ctx.stroke();
      }
      // Independent channels, identical fixed scale; never duplicate a mono lane.
      const data = detailed ? detail.data!.channels[lane] : undefined;
      const columns = data?.peaks ?? (span > 120 ? resampleForView(peaks, duration, start, start + span, width) : []);
      ctx.fillStyle = "#41638e";
      columns.forEach(([low, high], index) => {
        const upper = Math.min(1, Math.max(-1, high / 32768)) * amplitude;
        const lower = Math.min(1, Math.max(-1, low / 32768)) * amplitude;
        ctx.fillRect(index / columns.length * width, center - upper, width / columns.length, Math.max(0.5, upper - lower));
      });
      ctx.fillStyle = "#8ab7ef";
      data?.rms.forEach((rms, index, values) => {
        const level = Math.min(amplitude, rms / 32768 * amplitude);
        ctx.fillRect(index / values.length * width, center - level, width / values.length, level * 2);
      });
      ctx.font = "11px monospace"; ctx.fillStyle = "#cbd5e1";
      ctx.fillText(laneLabels.split(" / ")[lane], 8, top + 16);
    }
    items.filter(item => item.enabled && item.kind === "protect").forEach(item => {
      ctx.fillStyle = "rgba(226,179,77,.22)"; ctx.fillRect(x(item.start), 32, x(item.end) - x(item.start), height - 32);
    });
    items.filter(item => item.enabled && ["cut", "filler", "repeat"].includes(item.kind)).forEach(item => {
      ctx.fillStyle = "rgba(229,72,77,.30)"; ctx.fillRect(x(item.start), 32, x(item.end) - x(item.start), height - 32);
    });
    ctx.font = "11px monospace"; ctx.fillStyle = "#a4aebb";
    const rawStep = span / Math.max(2, Math.floor(width / 85)), magnitude = 10 ** Math.floor(Math.log10(rawStep));
    const step = [1, 2, 5, 10].find(value => value * magnitude >= rawStep)! * magnitude;
    for (let seconds = Math.ceil(start / step) * step; seconds < start + span; seconds += step) {
      ctx.fillText(`${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(1).padStart(4, "0")}`, x(seconds) + 3, 18);
    }
    // Episode boundaries, in the same white dashed rule the minimap draws.
    const rules = splitRules(splits ?? [], start, start + span, width);
    if (rules.length) {
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1;
      ctx.font = "11px monospace"; ctx.fillStyle = "#ffffff";
      for (const rule of rules) {
        ctx.beginPath(); ctx.moveTo(Math.round(rule.x) + 0.5, 24); ctx.lineTo(Math.round(rule.x) + 0.5, height); ctx.stroke();
        ctx.fillText(rule.label, Math.min(width - 14, rule.x + 4), 30);
      }
      ctx.restore();
    }
    ctx.fillStyle = "rgba(79,176,156,.25)";
    ctx.fillRect(x(selection.start), 28, x(selection.end) - x(selection.start), height - 28);
    ctx.strokeStyle = "#62d5b8"; ctx.lineWidth = 2;
    for (const point of [selection.start, selection.end]) {
      ctx.beginPath(); ctx.moveTo(x(point), 28); ctx.lineTo(x(point), height); ctx.stroke();
      ctx.fillStyle = "#62d5b8"; ctx.fillRect(x(point) - 4, 28, 8, 10);
    }
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x(time), 24); ctx.lineTo(x(time), height); ctx.stroke();
  }, [peaks, duration, items, splits, selection, time, width, span, start, detailed, detail.data, height, lanes, laneLabels]);
  function point(clientX: number) {
    const rect = canvas.current!.getBoundingClientRect();
    return Math.max(0, Math.min(duration, start + Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)) * span));
  }
  return <div data-tour="waveform"><p role="status">{t(span > 120 ? "editor.overviewHint" : detailed ? "editor.detailReady" : detail.isError ? "editor.detailFailed" : "editor.detailLoading")}</p>
    {span <= 120 && detail.isError && <button className="dense-btn" disabled={detail.isFetching} onClick={() => void detail.refetch()}>{t("review.aiSetupRetry")}</button>}
    <canvas ref={canvas} className="editor-timeline" style={{ height }} aria-label={`${label} ${laneLabels}`} data-channels={lanes} role="img"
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
