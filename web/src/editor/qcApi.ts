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

export async function fetchQc(episode: string, part: string, variant: QcVariant): Promise<QcReport> {
  const response = await fetch(`/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/qc?variant=${variant}`);
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
  return response.json();
}
