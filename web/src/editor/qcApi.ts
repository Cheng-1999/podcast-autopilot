export type QcVariant = "source" | "edited";

export interface QcSilenceSpan { start: number; end: number; duration: number }

export interface QcReport {
  integrated_loudness_lufs: number | null;
  true_peak_dbtp: number | null;
  loudness_range_lu: number | null;
  threshold_lufs: number | null;
  peak_level_db: number | null;
  rms_level_db: number | null;
  clipped_samples: number | null;
  dc_offset: number | null;
  silence_spans: QcSilenceSpan[];
  target_loudness_lufs: number;
  max_true_peak_dbtp: number;
  compliant: boolean;
  warnings: string[];
  pcm: Record<string, unknown> | null;
  analyzed_audio: { variant: QcVariant; filename: string; sha256: string };
  render_receipt?: { status: "current" | "stale" | "unverified"; mismatches?: string[]; reason?: string };
}

/** One 100 ms window of `ebur128`, downsampled by the server to at most 2,000
 * points: momentary (400 ms), short-term (3 s), the running integrated value
 * and the window's true peak. */
export interface LoudnessPoint {
  t: number;
  m: number;
  s: number;
  i: number;
  tp: number;
}

export interface LoudnessSeries {
  points: LoudnessPoint[];
  integrated: number | null;
  lra: number | null;
  true_peak: number | null;
  target_i: number;
  target_tp: number;
  /** True when the target was lowered 3 LU because the output is mono. */
  dual_mono_compensated?: boolean;
}

/** Runs `ebur128` over the part once and caches the result per file sha, so a
 * second press is free. Never called on mount: the human asks for it. */
export async function fetchLoudness(episode: string, part: string, variant: QcVariant): Promise<LoudnessSeries> {
  const response = await fetch(`/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/loudness?variant=${variant}`);
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.json();
}

export async function fetchQc(episode: string, part: string, variant: QcVariant): Promise<QcReport> {
  const response = await fetch(`/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/qc?variant=${variant}`);
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.json();
}
