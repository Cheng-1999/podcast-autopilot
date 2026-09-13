export type EpisodeStatus =
  | "never-run"
  | "running"
  | "needs-review"
  | "done"
  | "failed"
  | "invalid";

export interface EpisodeSummary {
  id: string;
  path: string;
  example: boolean;
  title: string | null;
  episode: number | null;
  parts: string[];
  status: EpisodeStatus;
  last_run_time: number | null;
  final_mp3: string | null;
  duration: number | null;
  lufs: number | null;
  job_id: string | null;
  error?: string | null;
  tags?: { artist?: string | null; album?: string | null; year?: number | null; comment?: string | null };
}

export interface StageDetail {
  name: string;
  status: string;
  elapsed: number | null;
}

export interface PartDetail {
  stem: string;
  source: string | null;
  loudness_before: string | null;
  loudness_after: string | null;
  seconds_removed: number | null;
  transcript: string | null;
  plan: string | null;
  stages: StageDetail[];
  disabled_filler_proposals: Array<{
    id: string;
    start: number;
    end: number;
    reason: string;
  }>;
}

export interface AssemblyDetail {
  status?: string;
  output?: string;
  receipt?: string;
  duration?: number | null;
  loudness?: string | null;
}

export interface EpisodeDetail extends EpisodeSummary {
  report_available: boolean;
  parts_detail: PartDetail[];
  assembly: AssemblyDetail;
  reapply_command: string | null;
}

export interface HealthResponse {
  ffmpeg: string | null;
  ffprobe: string | null;
  ffmpeg_ok: boolean;
  whisper_models: Record<string, boolean>;
  free_disk_gb: number | null;
}

export interface JobEventPayload {
  seq: number;
  event: string;
  stage?: string | null;
  part?: string | null;
  elapsed?: number;
  message?: string;
  progress?: number | null;
  current?: number | null;
  total?: number | null;
  ts?: number;
}

/** What a finished render job produced. Absent on every other job kind and
 * on a job that has not finished. */
export interface RenderJobResult {
  mode: "preview" | "export";
  part: string;
  /** Project-relative path of the rendered file. */
  path: string;
  /** Media URL the browser can play with Range requests. */
  url: string;
  duration_s?: number | null;
  joins_flagged?: number | null;
}

export interface JobStateResponse {
  id: string;
  episode_id: string;
  profile: string;
  model: string;
  force: boolean;
  skip: string[];
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  error: string | null;
  /** "render" for preview/export jobs; absent on older servers. */
  kind?: string | null;
  result?: RenderJobResult | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  last_activity_at?: string | null; // Server UTC ISO timestamp
  log_path: string | null;
  event_count: number;
}

export interface RunRequestBody {
  profile?: string;
  model?: string;
  force?: boolean;
  skip?: string[];
}

export type PlanItemKind = "keep" | "cut" | "fade" | "filler" | "repeat" | "clip";

/** Removal modes: a cut removes time, a mute keeps it and silences it. */
export type PlanItemMode = "cut" | "mute";

/** Item kinds that can be cut or muted. */
export const REMOVABLE_KINDS = ["cut", "filler", "repeat"] as const;

/** Per-item override of the splice engine's join policy. Every field is
 * optional: an absent field keeps the profile's rule for that join. */
export interface PlanItemSplice {
  snap?: boolean | null;
  gap_ms?: number | null;
  crossfade_ms?: number | null;
  breath?: string | null;
}

export interface PlanItem {
  id: string;
  kind: PlanItemKind | string;
  start: number;
  end: number;
  reason: string;
  enabled: boolean;
  gain_db?: number | null;
  fade_in_s?: number | null;
  fade_out_s?: number | null;
  confidence?: number | null;
  splice?: PlanItemSplice | null;
  /** Where the proposal came from, e.g. "editorial". */
  origin?: string | null;
  /** Severity 1-3 carried over from an editorial mark. */
  severity?: number | null;
  /** How a removable item is applied: "cut" drops the span, "mute" keeps its
   * duration and replaces the audio with room tone. Absent means "cut". */
  mode?: PlanItemMode | null;
}

export interface PlanSource {
  path: string;
  sha256: string;
  duration: number;
  sr: number;
  channels: number;
}

/** Where one episode ends and the next begins, in source time. The first
 * episode starts at 0 with the manifest's own number and title; each split
 * starts a new episode that runs to the next split or to the end. Absent in
 * plans written before episode splitting, which read as no splits at all. */
export interface SplitPoint {
  id: string;
  at: number;
  title: string;
  /** Absent (or null) when the plan leaves the numbering to the rule: `plan.py`
   * declares it `int | None` and drops the key when it is None, which is what
   * the CLI's `--episode` default writes. `numberedSplits` in `editor/draft`
   * resolves it to the previous episode plus one. */
  episode?: number | null;
}

export interface PlanResponse {
  schema: string;
  created: string;
  source: PlanSource;
  profile: unknown;
  items: PlanItem[];
  render?: unknown;
  predicted_duration?: number;
  splits?: SplitPoint[];
}

export interface PlanPutResult {
  ok: boolean;
  seconds_removed?: number;
  coverage_ratio?: number;
  errors?: string[];
}

export interface ManualCutResult {
  ok: boolean;
  id?: string;
  seconds_removed?: number;
  coverage_ratio?: number;
  errors?: string[];
}

export interface AISuggestedCut {
  start: number;
  end: number;
  reason: string;
  valid: boolean;
  errors: string[];
  /** "editorial" when the candidate came from the editorial pass rather than
   * the quick cut prompt; absent on records written before that pass existed. */
  origin?: string | null;
  /** Severity 1-3 of the editorial mark this candidate was derived from. */
  severity?: number | null;
  consensus?: "approved" | "disputed" | "incomplete";
  reviews?: { provider: "claude" | "codex" | "antigravity"; decision: "approve" | "reject" | "abstain" | "error" | "unconfigured"; reason: string }[];
}

export interface AISuggestResult {
  ok: boolean;
  suggestions: AISuggestedCut[];
}


export interface AISuggestStatus {
  profile: string;
  /** Label of the CLI the profile will call, when the server names one. */
  provider?: string | null;
  profile_config_found: boolean;
  configured: boolean;
  executable_available: boolean;
  reasons: string[];
}

export interface TranscriptWord {
  word: string;
  start: number;
  end: number;
  probability: number;
}

export interface TranscriptSegment {
  id: number;
  start: number;
  end: number;
  text: string;
  words?: TranscriptWord[];
}

export interface TranscriptResponse {
  language: string;
  duration: number;
  segments: TranscriptSegment[];
}

export interface PeaksResponse {
  start?: number;
  end?: number;
  wav_sha256?: string;
  buckets: number;
  peaks: number[][];
}

export interface DeliverableClip {
  mp3: string | null;
  srt: string | null;
}

export interface DeliverablePart {
  part: string;
  edited_wav: string | null;
  clips: DeliverableClip[];
}

/** One assembled episode. A run with no splits produces a single entry, and
 * `final_mp3` points at the first one for compatibility. Absent on servers
 * built before episode splitting. */
export interface DeliverableEpisode {
  episode: number;
  title: string | null;
  mp3: string | null;
  receipt: string | null;
  chapters_json: string | null;
  duration: number | null;
}

export interface DeliverablesResponse {
  final_mp3: string | null;
  chapters_json: string | null;
  receipt: string | null;
  parts: DeliverablePart[];
  episodes?: DeliverableEpisode[];
}

export interface ReceiptData {
  schema: string;
  created: string;
  duration: number;
  loudness: {
    // null when the measurement was non-finite (a silent export measures
    // -inf LUFS); both receipt writers serialise those as null, never NaN.
    input_i: number | null;
    input_tp: number | null;
    /** Loudness preset the run normalised to: podcast, spotify, apple,
     * youtube, ebu or custom. Absent in receipts written before presets. */
    preset?: string | null;
    /** The integrated target actually used, after any dual-mono compensation. */
    target_i_effective?: number | null;
    /** True when a mono output lowered the target by 3 LU. */
    dual_mono_compensated?: boolean | null;
  };
  output: { path: string; sha256: string };
}

export interface ChapterEntry {
  start: number;
  end: number;
  title: string;
}

export interface UploadResponse {
  path: string;
  duration: number;
  sr: number;
  channels: number;
}

export interface ChapterInput { start: string; title: string }
export interface EpisodeCreateBody {
  title: string; episode: number; parts: string[];
  intro?: string | null; outro?: string | null;
  bgm?: { path: string; gain_db?: number; duck?: { threshold?: number; ratio?: number; attack?: number; release?: number } } | null;
  chapters: ChapterInput[];
  tags: Record<string, string | number | null>;
}

export interface ClipCandidate {
  id: string | number; start: number; end: number; text: string;
  score: number; score_components?: Record<string, number>; rerank?: number;
  rendered?: { mp3: string | null; srt: string | null };
}
export interface ClipsResponse { candidates: ClipCandidate[]; source?: { path?: string | null; duration?: number | null }; }
