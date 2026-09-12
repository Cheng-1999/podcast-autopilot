"""Splice engine: make an approved cut *sound* right.

Pure analysis over decoded PCM plus the transcript. Deterministic, and it
never edits the plan: the human's approved span stays the source of truth and
refinement is a render-time policy that may only extend a cut into silence or
a breath, never into kept speech, a protected region, or past the audit's
removal budget. See `docs/SPLICE-EDITORIAL-SPEC.md` (rules 1-8); the rule
numbers in the comments below refer to that document.

Analysis is windowed: at most `ANALYSIS_RADIUS_S` seconds around each join are
decoded, never the whole file, so a long part with many cuts stays bounded.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable

import numpy as np

from .audit import ALLOWED_CROSSFADE_CURVES
from .config import AppConfig, SpliceConfig, absolute_level_db, relative_level_offset
from .ffmpeg import decode_pcm_s16le_mono, run_ffprobe_json
from .plan import EditPlan, PlanItem, is_mute
from .probe import probe_audio

# Kinds that produce a join when enabled: each one removes a span and leaves
# two pieces of kept audio butted against each other.
JOIN_KINDS = ("cut", "filler", "repeat")

ANALYSIS_RADIUS_S = 2.0
FRAME_S = 0.010  # 10 ms RMS frames, per the spec's silence detector
BREATH_HEADROOM_DB = 18.0  # silence_db .. silence_db + 18 dB is the breath band
BREATH_MIN_MS = 80.0
ROOM_TONE_S = 0.300
# Two cuts close enough that both refinements reach the keep fragment between
# them would erase it: the render would fuse the joins and one of them would
# lose its boundary (and so its score) in the output. Each join stops half of
# this short of the midpoint, so the fragment the human approved survives.
MIN_KEEP_FRAGMENT_S = 0.020
FULL_SCALE = 32768.0
# dB reported for a digitally silent frame. -inf would poison every mean and
# every JSON receipt; this is far below any real noise floor.
SILENT_DB = -400.0
TOL_S = 1e-6
# The removal budget is a strict "<" in audit.py, so refinement stops just
# short of it rather than landing exactly on the limit.
BUDGET_EPSILON_S = 1e-3

SILENCE, BREATH, SPEECH = 0, 1, 2

# Measurement penalties (rule 8). A single flag has to drop the score below
# the 0.6 "listen" threshold on its own for level jumps and clicks.
_PENALTIES = {"level_jump": 0.45, "click": 0.45, "speech_at_boundary": 0.2, "gap_too_short": 0.15}
_MEASURE_RMS_S = 0.050
_MEASURE_EDGE_S = 0.010
_CLICK_RADIUS_S = 0.001
_CLICK_RATIO = 6.0
_CLICK_FLOOR = 0.02 * FULL_SCALE


@dataclass
class Join:
    """One join in the rendered output, and why it sounds the way it does."""

    cut_id: str | None
    kind: str
    requested: tuple[float, float]
    refined: tuple[float, float]
    gap_ms: float = 0.0
    gap_source: str = "none"  # "natural" | "room_tone" | "none"
    crossfade_ms: float = 0.0
    curve: str = "tri"
    breath: str = "none_found"  # "kept_left" | "kept_right" | "none_found" | "ignored"
    rules: list[str] = field(default_factory=list)
    score: float | None = None
    flags: list[str] = field(default_factory=list)
    # Render/measurement bookkeeping, not editorial decisions: where the room
    # tone is copied from, and where this join lands in the rendered file.
    room_tone_start: float | None = None
    output_time: float | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["requested"] = [round(self.requested[0], 6), round(self.requested[1], 6)]
        data["refined"] = [round(self.refined[0], 6), round(self.refined[1], 6)]
        for key in ("gap_ms", "crossfade_ms"):
            data[key] = round(float(data[key]), 3)
        if self.score is not None:
            data["score"] = round(float(self.score), 4)
        if self.room_tone_start is not None:
            data["room_tone_start"] = round(self.room_tone_start, 6)
        if self.output_time is not None:
            data["output_time"] = round(self.output_time, 6)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Join":
        requested = tuple(float(v) for v in data.get("requested", (0.0, 0.0)))[:2]
        refined = tuple(float(v) for v in data.get("refined", requested))[:2]
        return cls(
            cut_id=data.get("cut_id"),
            kind=str(data.get("kind", "cut")),
            requested=(requested[0], requested[1]),
            refined=(refined[0], refined[1]),
            gap_ms=float(data.get("gap_ms", 0.0)),
            gap_source=str(data.get("gap_source", "none")),
            crossfade_ms=float(data.get("crossfade_ms", 0.0)),
            curve=str(data.get("curve", "tri")),
            breath=str(data.get("breath", "none_found")),
            rules=list(data.get("rules", [])),
            score=None if data.get("score") is None else float(data["score"]),
            flags=list(data.get("flags", [])),
            room_tone_start=None if data.get("room_tone_start") is None else float(data["room_tone_start"]),
            output_time=None if data.get("output_time") is None else float(data["output_time"]),
        )


def splice_config(config: AppConfig | None) -> SpliceConfig | None:
    """The effective splice policy, or None when this caller has none.

    `apply_plan(..., config=None)` and the `SimpleNamespace` configs some
    callers hand in have no `splice` block; those render exactly as they did
    before the splice engine existed instead of inheriting a policy nobody
    configured.
    """
    candidate = getattr(config, "splice", None)
    return candidate if isinstance(candidate, SpliceConfig) else None


def splice_config_hash(config: SpliceConfig | None) -> str:
    """Digest of the effective policy, recorded in the receipt (rule 7)."""
    payload = asdict(config) if config is not None else {"enabled": False}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def splice_receipt_block(config: AppConfig | None) -> dict:
    splice = splice_config(config)
    return {"enabled": bool(splice and splice.enabled), "config_hash": splice_config_hash(splice)}


# --- silence threshold ------------------------------------------------------

# A relative `silence_db` on a file whose integrated loudness cannot be
# measured falls back here -- the pre-0.2.0 absolute default.
ABSOLUTE_SILENCE_FALLBACK_DB = -45.0
# Loudness is one full-file loudnorm pass, so it is measured once per file and
# reused: `analyze_joins` must not pay for it per join, and the editor calls it
# again for every preview of the same part. Keyed on size+mtime, so a
# re-rendered file measures again.
_LOUDNESS_CACHE: dict[tuple[str, int, int], float | None] = {}
_LOUDNESS_CACHE_MAX = 32


def integrated_loudness(audio_path: Path, config: AppConfig | None = None) -> float | None:
    """The file's integrated LUFS, measured at most once per (path, mtime).

    None when it cannot be measured -- a missing file, a failed probe or the
    `-inf` loudnorm reports for digital silence -- so the caller can fall back
    instead of turning a non-finite number into a threshold.
    """
    audio_path = Path(audio_path)
    try:
        stat = audio_path.stat()
        key = (str(audio_path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        return None
    if key in _LOUDNESS_CACHE:
        return _LOUDNESS_CACHE[key]
    try:
        value = float(probe_audio(audio_path, config).get("input_i", float("nan")))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        value = None
    if value is not None and not math.isfinite(value):
        value = None
    if len(_LOUDNESS_CACHE) >= _LOUDNESS_CACHE_MAX:
        _LOUDNESS_CACHE.pop(next(iter(_LOUDNESS_CACHE)))
    _LOUDNESS_CACHE[key] = value
    return value


def resolve_silence_db(value: float | str, integrated_lufs: float | None) -> tuple[float, str | None]:
    """`splice.silence_db` as absolute dBFS, plus a rule line when it fell back.

    `"-20LU"` is 20 LU below the file's integrated loudness -- -36.5 dBFS on a
    cleaned -16.5 LUFS part, -55 dBFS on a raw -35 LUFS one. A plain number or
    `"-45dB"` is absolute and passes straight through. Same grammar as
    `pauses.noise` (`config.relative_level_offset`): denoised room tone and
    breath sit above -45 dBFS after `clean`, so a fixed threshold reports "no
    silence" at every join on exactly the audio the splice engine is for.
    """
    offset = relative_level_offset(value)
    if offset is None:
        return absolute_level_db(value), None
    if integrated_lufs is None or not math.isfinite(integrated_lufs):
        return ABSOLUTE_SILENCE_FALLBACK_DB, (
            f"integrated loudness unavailable; silence threshold fell back to "
            f"{ABSOLUTE_SILENCE_FALLBACK_DB:g} dBFS"
        )
    return round(float(integrated_lufs) + offset, 2), None


def silence_threshold(
    cfg: SpliceConfig,
    audio_path: Path | None = None,
    config: AppConfig | None = None,
    integrated_lufs: float | None = None,
) -> tuple[float, str | None]:
    """`resolve_silence_db` with the file's loudness measured only if needed.

    The one place any caller -- the splice engine, `apply`, the editorial
    `tighten` conversion -- turns the configured policy into a dBFS number, so
    the same recording is never judged silent by one and loud by another.
    """
    if relative_level_offset(cfg.silence_db) is not None and integrated_lufs is None and audio_path is not None:
        integrated_lufs = integrated_loudness(audio_path, config)
    return resolve_silence_db(cfg.silence_db, integrated_lufs)


# --- decoded windows --------------------------------------------------------


@dataclass
class _Window:
    t0: float
    sr: int
    samples: np.ndarray  # float32, int16 scale
    db: np.ndarray  # per-frame RMS in dBFS

    @property
    def frames(self) -> int:
        return int(self.db.size)

    def index(self, t: float) -> int:
        """Frame edge nearest `t`, clamped into the window."""
        return int(min(max(round((t - self.t0) / FRAME_S), 0), self.frames))

    def time(self, index: int) -> float:
        return self.t0 + index * FRAME_S

    def classes(self, silence_db: float) -> np.ndarray:
        return np.where(
            self.db >= silence_db + BREATH_HEADROOM_DB, SPEECH,
            np.where(self.db >= silence_db, BREATH, SILENCE),
        )


def _frame_db(samples: np.ndarray, sr: int) -> np.ndarray:
    frame = max(1, int(round(sr * FRAME_S)))
    count = samples.size // frame
    if count == 0:
        return np.zeros(0, dtype=np.float64)
    block = samples[: count * frame].reshape(count, frame).astype(np.float64)
    rms = np.sqrt(np.mean(block * block, axis=1))
    with np.errstate(divide="ignore"):
        db = 20.0 * np.log10(np.maximum(rms, 1e-12) / FULL_SCALE)
    return np.where(rms <= 0.0, SILENT_DB, np.maximum(db, SILENT_DB))


def _decode_window(audio_path: Path, config: AppConfig | None, start: float, end: float, sr: int) -> _Window:
    start = max(0.0, start)
    duration = max(FRAME_S, end - start)
    raw = decode_pcm_s16le_mono(Path(audio_path), config, start=start, duration=duration, sample_rate=sr)
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    return _Window(t0=start, sr=sr, samples=samples, db=_frame_db(samples, sr))


# Two analysis windows this close are decoded together (D5). ffmpeg's startup
# and seek dominate a 4-second decode, so one call for a burst of neighbouring
# cuts is worth far more than the extra PCM it reads; `MAX_CLUSTER_S` is the
# ceiling that keeps that PCM bounded on a part whose cuts run edge to edge.
CLUSTER_GAP_S = 4.0
MAX_CLUSTER_S = 60.0


def _cluster_intervals(
    intervals: Iterable[tuple[float, float]],
    gap: float = CLUSTER_GAP_S,
    max_span: float = MAX_CLUSTER_S,
) -> list[tuple[float, float]]:
    """Merge `(start, end)` decode requests that overlap or lie within `gap`."""
    clusters: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if clusters and start <= clusters[-1][1] + gap and max(end, clusters[-1][1]) - clusters[-1][0] <= max_span:
            clusters[-1] = (clusters[-1][0], max(clusters[-1][1], end))
        else:
            clusters.append((start, end))
    return clusters


class _WindowSource:
    """The decoded PCM every join in one plan needs, clustered into few reads.

    A window sliced out of its cluster is sample-identical to the same window
    decoded on its own: both are `round(t * sr)` into the file, and the frame
    grid of a `_Window` starts at its own `t0`. That is what lets the fast path
    produce exactly the joins the per-join path produced (see
    `test_clustered_analysis_matches_the_per_join_path`).
    """

    def __init__(self, audio_path: Path, config: AppConfig | None, sr: int,
                 intervals: Iterable[tuple[float, float]]):
        self._path = Path(audio_path)
        self._config = config
        self._sr = int(sr)
        self._clusters = _cluster_intervals(intervals)
        self._pcm: dict[tuple[float, float], np.ndarray] = {}

    def window(self, start: float, end: float) -> _Window:
        start = max(0.0, start)
        duration = max(FRAME_S, end - start)
        cluster = next(
            (span for span in self._clusters
             if span[0] <= start + TOL_S and start + duration <= span[1] + TOL_S),
            None,
        )
        if cluster is None:  # pragma: no cover - defensive: every request is clustered
            return _decode_window(self._path, self._config, start, start + duration, self._sr)
        samples = self._pcm.get(cluster)
        if samples is None:
            # Decoded at the rate this source positions its slices with, so
            # `round(t * sr)` addresses the sample it names even when the plan's
            # declared `source.sr` is not the file's own rate.
            raw = decode_pcm_s16le_mono(self._path, self._config,
                                        start=cluster[0], duration=cluster[1] - cluster[0],
                                        sample_rate=self._sr)
            samples = np.frombuffer(raw, dtype="<i2").astype(np.float32)
            # One cluster at a time: a 60-minute part with 200 cuts must not
            # hold every decoded burst in memory at once.
            self._pcm = {cluster: samples}
        offset = int(round(start * self._sr)) - int(round(cluster[0] * self._sr))
        block = samples[offset:offset + int(round(duration * self._sr))]
        return _Window(t0=start, sr=self._sr, samples=block, db=_frame_db(block, self._sr))


def _sample_rate(audio_path: Path, config: AppConfig | None, fallback: int | None = None) -> int:
    if fallback and fallback > 0:
        return int(fallback)
    info = run_ffprobe_json(Path(audio_path), config)
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "audio" and stream.get("sample_rate"):
            return int(stream["sample_rate"])
    raise ValueError(f"could not determine the sample rate of {audio_path}")


# --- room tone --------------------------------------------------------------


def _room_tone_candidate(window: _Window, length: float = ROOM_TONE_S) -> tuple[float, float] | None:
    """Quietest `length` seconds inside one decoded window: (rms_db, start).

    `length` is the whole span the renderer will copy, not a fixed 300 ms: the
    gap inserted at a join can be as long as `gap_max_ms`, and a window that is
    only quiet for its first 300 ms would splice real speech into the join.
    """
    span = max(1, int(round(length / FRAME_S)))
    if window.frames < span:
        return None
    # Mean power over a sliding block of frames; argmin is the first minimum,
    # which keeps the choice deterministic for ties.
    power = np.power(10.0, window.db / 10.0)
    kernel = np.ones(span) / span
    means = np.convolve(power, kernel, mode="valid")
    index = int(np.argmin(means))
    level = 10.0 * math.log10(max(float(means[index]), 1e-30))
    return level, window.time(index)


def room_tone_window(
    audio_path: Path,
    config: AppConfig | None = None,
    *,
    scan_seconds: float = 120.0,
    sample_rate: int | None = None,
    length: float = ROOM_TONE_S,
) -> tuple[float, float]:
    """Lowest-RMS `length`-second window in the file, as (start, duration).

    Bounded on purpose: only the first `scan_seconds` are decoded, so this
    never pulls a whole hour of PCM into memory. `analyze_joins` does not call
    this at all -- it reuses the windows it already decoded around each join,
    which is both cheaper and closer to the joins being repaired.
    """
    audio_path = Path(audio_path)
    sr = _sample_rate(audio_path, config, sample_rate)
    length = max(FRAME_S, float(length))
    window = _decode_window(audio_path, config, 0.0, max(length, scan_seconds), sr)
    candidate = _room_tone_candidate(window, length)
    if candidate is None:
        return 0.0, length
    return candidate[1], length


def room_tone_level(
    audio_path: Path,
    config: AppConfig | None = None,
    *,
    scan_seconds: float = 120.0,
    sample_rate: int | None = None,
    length: float = ROOM_TONE_S,
    max_level_db: float | None = None,
) -> tuple[float, float] | None:
    """`(start, duration)` of the quietest `length` seconds, or None.

    `room_tone_window` always answers -- it is used where *some* tone is
    better than none. This variant is for the mute renderer, which has to
    know whether the file actually contains a quiet window: `max_level_db`
    rejects a "quietest" window that is really just the least loud speech,
    and returning None is what makes `apply` fall back to `volume=0`.
    """
    audio_path = Path(audio_path)
    sr = _sample_rate(audio_path, config, sample_rate)
    length = max(FRAME_S, float(length))
    window = _decode_window(audio_path, config, 0.0, max(length, scan_seconds), sr)
    candidate = _room_tone_candidate(window, length)
    if candidate is None:
        return None
    level, start = candidate
    if max_level_db is not None and level > max_level_db:
        return None
    return start, length


# --- silent runs ------------------------------------------------------------


def silence_runs(pcm: np.ndarray | bytes, sr: int, threshold_db: float,
                 *, offset: float = 0.0, min_length_s: float = 0.0) -> list[tuple[float, float]]:
    """Every run of frames below `threshold_db`, as `(start, end)` seconds.

    The same 10 ms RMS frames and the same threshold the splice engine and
    the join scorer use, exposed so the editorial `tighten` conversion can ask
    "how long is the longest pause *inside this span*" without running
    `silencedetect` over a 66-minute file at a threshold resolved from the
    whole file's loudness. `offset` shifts the result into absolute file time.

    `pcm` is raw little-endian 16-bit mono samples (`decode_pcm_s16le_mono`)
    or the decoded float array; anything shorter than one frame has no runs.
    """
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        samples = np.frombuffer(bytes(pcm), dtype="<i2").astype(np.float32)
    else:
        samples = np.asarray(pcm, dtype=np.float32)
    db = _frame_db(samples, int(sr))
    if db.size == 0:
        return []
    quiet = db < float(threshold_db)
    runs: list[tuple[float, float]] = []
    index = 0
    while index < quiet.size:
        if not quiet[index]:
            index += 1
            continue
        start = index
        while index < quiet.size and quiet[index]:
            index += 1
        run = (offset + start * FRAME_S, offset + index * FRAME_S)
        if run[1] - run[0] >= min_length_s:
            runs.append(run)
    return runs


def span_silence_runs(
    audio_path: Path,
    start: float,
    end: float,
    threshold_db: float,
    config: AppConfig | None = None,
    *,
    pad_s: float = 0.5,
    sample_rate: int | None = None,
    duration: float | None = None,
) -> list[tuple[float, float]]:
    """`silence_runs` over the decoded `[start, end]` span, padded by `pad_s`.

    The pad exists so a pause that begins just before the mark (a boundary the
    model or the word snapper put mid-silence) is measured as one run instead
    of being clipped at the span edge and read as two short ones. Results are
    in absolute file seconds and are *not* clipped to the span -- the caller
    decides how much of a run it may use.
    """
    audio_path = Path(audio_path)
    sr = _sample_rate(audio_path, config, sample_rate)
    window_start = max(0.0, float(start) - pad_s)
    window_end = float(end) + pad_s
    if duration is not None and math.isfinite(duration):
        window_end = min(window_end, float(duration))
    if window_end <= window_start:
        return []
    raw = decode_pcm_s16le_mono(audio_path, config, start=window_start, duration=window_end - window_start,
                                sample_rate=sr)
    return silence_runs(raw, sr, threshold_db, offset=window_start)


# --- structure around one boundary -----------------------------------------


@dataclass
class _Side:
    """What the analyser found on one side of a join.

    `content_end` is where the audio to keep stops (for a left side) or
    starts (for a right side) with the breath *kept*; `breath` is the breath
    run adjacent to the speech, if one qualifies.
    """

    content_end: float
    breath: tuple[float, float] | None
    has_speech: bool


def _left_side(window: _Window, boundary: float, cfg: SpliceConfig) -> _Side | None:
    cls = window.classes(cfg.silence_db)
    index = window.index(boundary)
    i = index - 1
    while i >= 0 and cls[i] == SILENCE:
        i -= 1
    if i < 0:
        return None  # nothing but silence before the cut inside the window
    breath: tuple[float, float] | None = None
    if cls[i] == BREATH:
        j = i
        while j >= 0 and cls[j] == BREATH:
            j -= 1
        run = (j + 1, i + 1)
        length_ms = (run[1] - run[0]) * FRAME_S * 1000.0
        if BREATH_MIN_MS <= length_ms <= cfg.breath_max_ms:
            breath = (window.time(run[0]), window.time(run[1]))
            k = j
            while k >= 0 and cls[k] == SILENCE:
                k -= 1
            return _Side(content_end=breath[1], breath=breath, has_speech=k >= 0 and cls[k] == SPEECH)
        # A low-level run that is too long is speech, and one that is too
        # short is unclassified: either way it is content, never removable.
        return _Side(content_end=window.time(run[1]), breath=None, has_speech=True)
    return _Side(content_end=window.time(i + 1), breath=None, has_speech=True)


def _right_side(window: _Window, boundary: float, cfg: SpliceConfig) -> _Side | None:
    cls = window.classes(cfg.silence_db)
    index = window.index(boundary)
    i = index
    while i < len(cls) and cls[i] == SILENCE:
        i += 1
    if i >= len(cls):
        return None
    breath: tuple[float, float] | None = None
    if cls[i] == BREATH:
        j = i
        while j < len(cls) and cls[j] == BREATH:
            j += 1
        length_ms = (j - i) * FRAME_S * 1000.0
        if BREATH_MIN_MS <= length_ms <= cfg.breath_max_ms:
            breath = (window.time(i), window.time(j))
            k = j
            while k < len(cls) and cls[k] == SILENCE:
                k += 1
            return _Side(content_end=breath[0], breath=breath, has_speech=k < len(cls) and cls[k] == SPEECH)
        return _Side(content_end=window.time(i), breath=None, has_speech=True)
    return _Side(content_end=window.time(i), breath=None, has_speech=True)


def _zero_crossing(window: _Window, target: float, low: float, high: float) -> float:
    """Nearest sign change to `target`, restricted to [low, high]."""
    if high <= low or window.samples.size < 2:
        return target
    first = int(math.floor((max(low, window.t0) - window.t0) * window.sr))
    last = int(math.ceil((min(high, window.t0 + window.samples.size / window.sr) - window.t0) * window.sr))
    first = max(0, min(first, window.samples.size - 1))
    last = max(first + 1, min(last, window.samples.size - 1))
    block = window.samples[first:last + 1]
    if block.size < 2:
        return target
    signs = np.sign(block)
    crossings = np.nonzero((signs[:-1] * signs[1:]) <= 0)[0]
    if crossings.size == 0:
        return target
    times = window.t0 + (first + crossings + 1) / window.sr
    return float(times[int(np.argmin(np.abs(times - target)))])


# --- analysis ---------------------------------------------------------------


def _words(transcript: dict | None) -> list[tuple[float, float]]:
    if not isinstance(transcript, dict):
        return []
    spans: list[tuple[float, float]] = []
    for segment in transcript.get("segments") or []:
        for word in (segment or {}).get("words") or []:
            try:
                start, end = float(word["start"]), float(word["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(start) and math.isfinite(end) and end >= start:
                spans.append((start, end))
    spans.sort()
    return spans


def _override(item: PlanItem) -> Any:
    """The item's splice override, accepting a raw mapping as well.

    `PlanItem.splice` is a validated `SpliceOverride` on every path that went
    through pydantic, but a plan assembled in code (tests, a future caller)
    may carry a plain dict; treat both alike rather than silently ignoring it.
    """
    override = getattr(item, "splice", None)
    if isinstance(override, dict):
        return SimpleNamespace(**{key: override.get(key) for key in ("snap", "gap_ms", "crossfade_ms", "breath")})
    return override


def _gap_target_ms(item: PlanItem, cfg: SpliceConfig) -> tuple[float, float | None]:
    """(effective gap target in ms, the raw per-item override if there was one).

    The clamp to [`gap_min_ms`, `gap_max_ms`] is applied here, before anything
    is reported, so a rule line can never claim an override was honoured at a
    value the policy immediately clamped away (rule 4).
    """
    target_ms = cfg.gap_filler_ms if item.kind in ("filler", "repeat") else cfg.gap_target_ms
    requested_ms: float | None = None
    override = _override(item)
    if override is not None and getattr(override, "gap_ms", None) is not None:
        requested_ms = float(override.gap_ms)
        target_ms = requested_ms
    return min(max(target_ms, cfg.gap_min_ms), cfg.gap_max_ms), requested_ms


def _neighbour_limits(requests: list[tuple[PlanItem, float, float]]) -> list[tuple[float, float]]:
    """Per-join (floor, ceiling) that keeps neighbouring refinements apart.

    Each join's `_left_side`/`_right_side` scan runs over the *source*, so join
    N's end can reach past join N+1's start; the segment between them would
    then be zero length, silently dropped by `refine_segments`, and one of the
    two joins would have no boundary left in the output to score (rule 8).
    Neighbours split the keep fragment between their approved spans at its
    midpoint, each stopping `MIN_KEEP_FRAGMENT_S / 2` short of it. A fragment
    shorter than that is left entirely alone, so the limit can never pull a
    boundary inside the span the human approved.
    """
    half = MIN_KEEP_FRAGMENT_S / 2.0
    limits: list[tuple[float, float]] = []
    for index, (_item, start, end) in enumerate(requests):
        floor = 0.0
        if index > 0:
            previous_end = requests[index - 1][2]
            floor = min(start, (previous_end + start) / 2.0 + half)
        ceiling = math.inf
        if index + 1 < len(requests):
            next_start = requests[index + 1][1]
            ceiling = max(end, (end + next_start) / 2.0 - half)
        limits.append((floor, ceiling))
    return limits


def _requested_spans(plan: EditPlan, config: AppConfig | None) -> list[tuple[PlanItem, float, float]]:
    """Enabled join items with the same padding `apply._carve_filler_cuts` uses."""
    pad_start = float(getattr(config, "filler_carve_padding_start_s", 0.0) or 0.0)
    pad_end = float(getattr(config, "filler_carve_padding_end_s", 0.0) or 0.0)
    duration = plan.source.duration
    spans: list[tuple[PlanItem, float, float]] = []
    for item in sorted((it for it in plan.items if it.enabled and it.kind in JOIN_KINDS and not is_mute(it)),
                       key=lambda it: it.start):
        start, end = float(item.start), float(item.end)
        if item.kind == "filler":
            start = max(0.0, start - pad_start)
            end = min(duration, end + pad_end)
        spans.append((item, start, end))
    return spans


def _analysis_windows(start: float, end: float, cfg: SpliceConfig, duration: float) -> list[tuple[float, float]]:
    """The decoded span(s) one join needs: one window, or one per boundary.

    A span short enough to sit inside a single `±ANALYSIS_RADIUS_S` window is
    read in one piece (the room-tone search then sees the whole neighbourhood);
    a longer one reads only the two boundaries, never the removed audio between
    them. `_decode_window`'s own `max(0, start)` / `max(FRAME_S, ...)` clamps
    are applied here so a clustered read covers exactly what it would decode.
    """
    radius = ANALYSIS_RADIUS_S
    zc = cfg.zero_cross_ms / 1000.0
    if end - start <= 2 * radius:
        spans = [(start - radius, min(duration, end + radius))]
    else:
        spans = [(start - radius, min(duration, start + zc)),
                 (end - zc, min(duration, end + radius))]
    clamped: list[tuple[float, float]] = []
    for span_start, span_end in spans:
        span_start = max(0.0, span_start)
        clamped.append((span_start, span_start + max(FRAME_S, span_end - span_start)))
    return clamped


def analyze_joins(
    plan: EditPlan,
    audio_path: Path,
    transcript: dict | None,
    config: AppConfig | None,
    *,
    only_ids: Iterable[str] | None = None,
    integrated_lufs: float | None = None,
) -> list[Join]:
    """Decide how every enabled cut/filler/repeat should be joined.

    `only_ids` restricts the *result* to those plan item ids -- the editor's
    splice-preview shows one join, not all two hundred -- but the analysis
    itself always runs over the whole plan. Anything less and the audition
    would not equal the export: the removal budget is spent join by join in
    plan order, and the room tone is the quietest window any join found.

    A relative `splice.silence_db` is resolved once here, against the file's
    integrated loudness (`integrated_lufs` when the caller already measured
    it), and every helper below sees the absolute dBFS value -- including the
    `silence_db .. silence_db + 18 dB` breath band.
    """
    cfg = splice_config(config)
    if cfg is None or not cfg.enabled:
        return []
    audio_path = Path(audio_path)
    requests = _requested_spans(plan, config)
    wanted = None if only_ids is None else set(only_ids)
    if not requests:
        # A plan whose only removable items are mutes still has rows to report.
        mutes = _mute_joins(plan, getattr(plan.render, "crossfade_curve", "tri") or "tri")
        return [join for join in mutes if wanted is None or join.cut_id in wanted]

    threshold, threshold_note = silence_threshold(cfg, audio_path, config, integrated_lufs)
    cfg = replace(cfg, silence_db=threshold)

    duration = float(plan.source.duration)
    sr = _sample_rate(audio_path, config, getattr(plan.source, "sr", None))
    words = _words(transcript)
    protects = sorted(
        (float(it.start), float(it.end))
        for it in plan.items
        if it.kind == "protect" and it.enabled
    )

    # Rule 6: refinement may never push the plan past the audit's removal
    # limit, so the budget starts as whatever headroom the approved spans left.
    removed = sum(end - start for _item, start, end in requests)
    limit = float(plan.profile.max_removed_fraction) * duration
    budget = max(0.0, limit - removed - BUDGET_EPSILON_S)

    render_crossfade_ms = float(getattr(plan.render, "crossfade_ms", 20))
    plan_curve = getattr(plan.render, "crossfade_curve", "tri") or "tri"

    # The room tone is copied out as one `atrim` of the gap's own length, so
    # the window has to be measured quiet for the longest gap any join in this
    # plan can ask for -- not for a fixed 300 ms (rule 4).
    tone_s = max(ROOM_TONE_S, max(_gap_target_ms(item, cfg)[0] for item, _s, _e in requests) / 1000.0)
    limits = _neighbour_limits(requests)

    # Every window this analysis will read, decoded in as few ffmpeg calls as
    # the 4-second clustering rule allows (D5). The windows themselves are
    # exactly the ones the per-join path asked for, so nothing about the
    # refinement below changes.
    window_spans = [_analysis_windows(start, end, cfg, duration) for _item, start, end in requests]
    source = _WindowSource(audio_path, config, sr,
                           [span for spans in window_spans for span in spans])

    joins: list[Join] = []
    best_tone: tuple[float, float] | None = None
    for index, (item, start, end) in enumerate(requests):
        spans = window_spans[index]
        if len(spans) == 1:
            window = source.window(*spans[0])
            left_window = right_window = window
            candidates = [_room_tone_candidate(window, tone_s)]
        else:
            left_window = source.window(*spans[0])
            right_window = source.window(*spans[1])
            candidates = [_room_tone_candidate(left_window, tone_s), _room_tone_candidate(right_window, tone_s)]
        for candidate in candidates:
            # A window is only room tone if it is actually below the silence
            # threshold for its whole length; the quietest `tone_s` in a window
            # full of speech is still speech, and copying it into the join
            # would be worse than leaving the gap as rendered.
            if candidate is None or candidate[0] > cfg.silence_db:
                continue
            if best_tone is None or candidate < best_tone:
                best_tone = candidate

        floor, ceiling = limits[index]
        join, used = _refine_one(
            item, start, end, left_window, right_window, cfg, words, protects, budget,
            render_crossfade_ms, plan_curve, duration, floor, ceiling,
        )
        budget = max(0.0, budget - used)
        joins.append(join)

    tone_start = best_tone[1] if best_tone is not None else None
    for join in joins:
        if threshold_note:
            join.rules.append(threshold_note)
        if join.gap_source != "room_tone":
            continue
        gap_s = join.gap_ms / 1000.0
        # The measured window is `tone_s` long and lies inside the file, so the
        # copy fits; the explicit guard covers a plan whose recorded duration
        # is longer than the audio actually is.
        if tone_start is None or gap_s <= 0.0 or tone_start + gap_s > duration + TOL_S:
            join.gap_source = "none"
            join.gap_ms = 0.0
            join.rules.append("no room tone found; gap left as rendered")
            continue
        join.room_tone_start = tone_start
    joins.extend(_mute_joins(plan, plan_curve))
    joins.sort(key=lambda join: (join.requested[0], join.requested[1], join.cut_id or ""))
    if wanted is not None:
        joins = [join for join in joins if join.cut_id in wanted]
    return joins


def _mute_joins(plan: EditPlan, plan_curve: str) -> list[Join]:
    """Rows for the muted spans: no join, but the QC list still has to show them.

    A mute leaves no time discontinuity, so there is nothing to refine, nothing
    to crossfade and nothing to score -- `output_time` stays None and
    `measure_joins` skips it. It is reported so the Joins list is a complete
    account of what the render did to the timeline, with `gap_source: "mute"`
    and a `-mute` kind suffix a reader can tell apart from a real splice.
    """
    rows: list[Join] = []
    for item in sorted((it for it in plan.items if it.enabled and it.kind in JOIN_KINDS and is_mute(it)),
                       key=lambda it: it.start):
        span = (float(item.start), float(item.end))
        rows.append(Join(
            cut_id=item.id,
            kind=f"{item.kind}-mute",
            requested=span,
            refined=span,
            gap_ms=round((span[1] - span[0]) * 1000.0, 3),
            gap_source="mute",
            crossfade_ms=0.0,
            curve=plan_curve,
            breath="ignored",
            rules=["muted: audio replaced with room tone, duration preserved"],
        ))
    return rows


def _guard_low(boundary: float, words: list[tuple[float, float]], protects: list[tuple[float, float]]) -> tuple[float, str | None]:
    """Earliest time the start boundary may move to, and what stopped it."""
    low, reason = 0.0, None
    if words:
        # Rule 1: the previous *kept* word's end. A word straddling the
        # boundary is already partly removed, so the word before it wins.
        ends = [end for _start, end in words if end <= boundary + TOL_S]
        if ends:
            low, reason = max(ends), "the previous word"
    for region_start, region_end in protects:
        if region_start < boundary < region_end:
            return boundary, "a protected region"
        if region_end <= boundary + TOL_S and region_end > low:
            low, reason = region_end, "a protected region"
    return low, reason


def _guard_high(boundary: float, words: list[tuple[float, float]], protects: list[tuple[float, float]], duration: float) -> tuple[float, str | None]:
    high, reason = duration, None
    if words:
        starts = [start for start, _end in words if start >= boundary - TOL_S]
        if starts:
            high, reason = min(starts), "the next word"
    for region_start, region_end in protects:
        if region_start < boundary < region_end:
            return boundary, "a protected region"
        if region_start >= boundary - TOL_S and region_start < high:
            high, reason = region_start, "a protected region"
    return high, reason


def _refine_one(
    item: PlanItem,
    start: float,
    end: float,
    left_window: _Window,
    right_window: _Window,
    cfg: SpliceConfig,
    words: list[tuple[float, float]],
    protects: list[tuple[float, float]],
    budget: float,
    render_crossfade_ms: float,
    plan_curve: str,
    duration: float,
    floor: float = 0.0,
    ceiling: float = math.inf,
) -> tuple[Join, float]:
    rules: list[str] = []
    flags: list[str] = []
    override = _override(item)
    join = Join(
        cut_id=item.id,
        kind=item.kind,
        requested=(start, end),
        refined=(start, end),
        curve=plan_curve if plan_curve in ALLOWED_CROSSFADE_CURVES else "tri",
        rules=rules,
        flags=flags,
    )

    left = _left_side(left_window, start, cfg)
    right = _right_side(right_window, end, cfg)

    # Breath policy (rule 3), decided before any boundary moves because it
    # changes how far the cut is allowed to reach on each side.
    mode = (getattr(override, "breath", None) or cfg.breath) if override is not None else cfg.breath
    left_breath = left.breath if left else None
    right_breath = right.breath if right else None
    remove_left_breath = remove_right_breath = False
    if mode == "ignore":
        join.breath = "ignored"
    elif left_breath and right_breath:
        if mode == "keep_left":
            remove_right_breath = True
        else:  # keep_one and keep_right both keep the breath that leads the next phrase
            remove_left_breath = True
    elif left_breath and mode == "keep_right":
        remove_left_breath = True
    elif right_breath and mode == "keep_left":
        remove_right_breath = True

    # How far each boundary may travel: the silence/breath actually there,
    # narrowed by the word guard and any protected region (rules 1 and 6).
    left_limit = start
    if left is not None:
        left_limit = left_breath[0] if (left_breath and remove_left_breath) else left.content_end
    right_limit = end
    if right is not None:
        right_limit = right_breath[1] if (right_breath and remove_right_breath) else right.content_end

    guard_lo, lo_reason = _guard_low(start, words, protects)
    guard_hi, hi_reason = _guard_high(end, words, protects, duration)
    low_allowed = max(left_limit, guard_lo, floor)
    high_allowed = min(right_limit, guard_hi, ceiling)
    if left is not None and guard_lo > left_limit + TOL_S and lo_reason:
        rules.append(f"start extension limited by {lo_reason}")
    if right is not None and guard_hi < right_limit - TOL_S and hi_reason:
        rules.append(f"end extension limited by {hi_reason}")
    if left is not None and floor > max(left_limit, guard_lo) + TOL_S:
        rules.append("start extension limited by the previous cut")
    if right is not None and ceiling < min(right_limit, guard_hi) - TOL_S:
        rules.append("end extension limited by the next cut")

    snap_disabled = override is not None and getattr(override, "snap", None) is False
    if snap_disabled:
        rules.append("snapping disabled for this item")
        low_allowed, high_allowed = start, end

    if left is None:
        rules.append("no speech within the window before the cut")
    elif start - left_limit <= TOL_S:
        rules.append("no silence within the window before the cut")
    if right is None:
        rules.append("no speech within the window after the cut")
    elif right_limit - end <= TOL_S:
        rules.append("no silence within the window after the cut")

    available_left = max(0.0, start - low_allowed)
    available_right = max(0.0, high_allowed - end)
    spent = 0.0

    def take(amount: float) -> float:
        nonlocal spent
        allowed = max(0.0, min(amount, budget - spent))
        spent += allowed
        return allowed

    # Rule 2: snap each boundary to where speech stopped / resumed, at most
    # snap_window_ms away.
    window_s = cfg.snap_window_ms / 1000.0
    snap_left = take(min(available_left, window_s))
    snap_right = take(min(available_right, window_s))
    if snap_left > TOL_S:
        rules.append(f"start snapped {-snap_left * 1000:+.0f} ms to silence")
    if snap_right > TOL_S:
        rules.append(f"end snapped {snap_right * 1000:+.0f} ms to silence")
    if budget - spent <= TOL_S and (available_left > snap_left + TOL_S or available_right > snap_right + TOL_S):
        rules.append("extension limited by the removal budget")

    refined_start = start - snap_left
    refined_end = end + snap_right

    if left_breath is not None:
        removed_left = remove_left_breath and refined_start <= left_breath[0] + TOL_S
        if remove_left_breath and not removed_left:
            rules.append("left breath kept: removing it would cross a guard")
        elif removed_left:
            rules.append(f"breath removed from the left side ({(left_breath[1] - left_breath[0]) * 1000:.0f} ms)")
    if right_breath is not None:
        removed_right = remove_right_breath and refined_end >= right_breath[1] - TOL_S
        if remove_right_breath and not removed_right:
            rules.append("right breath kept: removing it would cross a guard")
        elif removed_right:
            rules.append(f"breath removed from the right side ({(right_breath[1] - right_breath[0]) * 1000:.0f} ms)")
    join.breath = _breath_label(mode, left_breath, right_breath, refined_start, refined_end)

    # Rule 4: the gap left at the join, then trimmed or padded to target.
    leftover_left = max(0.0, refined_start - left_limit) if left is not None else 0.0
    leftover_right = max(0.0, right_limit - refined_end) if right is not None else 0.0
    natural = leftover_left + leftover_right
    # A join with no silence on either side is a cut inside a phrase: there is
    # no pause to normalise there, and inventing one would be worse than the
    # butt join the human approved.
    has_pause = (left is not None and start - left.content_end > TOL_S) or (
        right is not None and right.content_end - end > TOL_S
    )

    target_ms, requested_ms = _gap_target_ms(item, cfg)
    if requested_ms is not None and abs(requested_ms - target_ms) > TOL_S:
        rules.append(f"gap target overridden to {requested_ms:.0f} ms, clamped to {target_ms:.0f} ms")
    elif requested_ms is not None:
        rules.append(f"gap target overridden to {target_ms:.0f} ms")
    target = target_ms / 1000.0

    gap_source = "natural" if natural > TOL_S else "none"
    gap = natural
    if snap_disabled:
        pass
    elif natural > target + TOL_S:
        excess = natural - target
        sides = sorted(
            ((leftover_left, "left"), (leftover_right, "right")),
            key=lambda pair: (-pair[0], pair[1]),
        )
        trimmed_left = trimmed_right = 0.0
        for amount, side in sides:
            if excess <= TOL_S:
                break
            # Trimming excess pause is still an extension of the cut, so it
            # obeys the same word guard / protected region ceiling the snap
            # did -- the silence being trimmed may sit behind one of them.
            room = (refined_start - low_allowed) if side == "left" else (high_allowed - refined_end)
            taken = take(min(excess, amount, max(0.0, room)))
            excess -= taken
            if side == "left":
                trimmed_left = taken
                refined_start -= taken
            else:
                trimmed_right = taken
                refined_end += taken
        trimmed = trimmed_left + trimmed_right
        if trimmed > TOL_S:
            rules.append(f"gap trimmed {trimmed * 1000:.0f} ms toward the {target_ms:.0f} ms target")
        leftover_left -= trimmed_left
        leftover_right -= trimmed_right
        gap = natural - trimmed
        gap_source = "natural" if gap > TOL_S else "none"
    elif natural < target - TOL_S and has_pause:
        if cfg.room_tone == "auto":
            gap = target
            gap_source = "room_tone"
            rules.append(f"room tone inserted {(target - natural) * 1000:.0f} ms to reach {target_ms:.0f} ms")
        else:
            # Rule 4: with room tone off the join keeps whatever pause is
            # there, which is by definition short of target -- flag it so the
            # human can hear it rather than only flagging the near-zero case.
            flags.append("gap_too_short")
            rules.append("room tone disabled; natural gap kept")

    # Rule 2 (second half): land the final boundaries on a zero crossing, but
    # only where there was silence to move through in the first place.
    zc = cfg.zero_cross_ms / 1000.0
    # The zero-crossing search may only spend budget it still has: a boundary
    # that stopped at the removal limit must not slide past it for a crossing.
    reach = min(zc, max(0.0, budget - spent))
    if not snap_disabled and available_left > TOL_S:
        snapped = _zero_crossing(left_window, refined_start, max(low_allowed, refined_start - reach), min(start, refined_start + zc))
        if abs(snapped - refined_start) > TOL_S:
            rules.append(f"start snapped {(snapped - refined_start) * 1000:+.1f} ms to a zero crossing")
            spent += max(0.0, refined_start - snapped)
            refined_start = snapped
    reach = min(zc, max(0.0, budget - spent))
    if not snap_disabled and available_right > TOL_S:
        snapped = _zero_crossing(right_window, refined_end, max(end, refined_end - zc), min(high_allowed, refined_end + reach))
        if abs(snapped - refined_end) > TOL_S:
            rules.append(f"end snapped {(snapped - refined_end) * 1000:+.1f} ms to a zero crossing")
            spent += max(0.0, snapped - refined_end)
            refined_end = snapped

    # Rule 5: crossfade by what sits at the final boundary.
    both_silent = leftover_left > TOL_S and leftover_right > TOL_S
    crossfade_ms = cfg.crossfade_silence_ms if both_silent else cfg.crossfade_speech_ms
    curve = "tri" if both_silent else "qsin"
    if render_crossfade_ms == 0:
        # An explicit 0 ms crossfade is a deliberate butt join (sample-exact
        # exports depend on it); the splice engine does not override it.
        crossfade_ms, curve = 0.0, join.curve
        rules.append("crossfade disabled by the plan's render settings")
    if override is not None and getattr(override, "crossfade_ms", None) is not None:
        crossfade_ms = float(override.crossfade_ms)
        rules.append(f"crossfade overridden to {crossfade_ms:.0f} ms")

    join.refined = (min(refined_start, start), max(refined_end, end))
    join.gap_ms = round(gap * 1000.0, 3)
    join.gap_source = gap_source
    join.crossfade_ms = crossfade_ms
    join.curve = curve if curve in ALLOWED_CROSSFADE_CURVES else "tri"
    used = (start - join.refined[0]) + (join.refined[1] - end)
    return join, max(0.0, used)


def _breath_label(mode: str, left_breath, right_breath, refined_start: float, refined_end: float) -> str:
    if mode == "ignore":
        return "ignored"
    kept_left = left_breath is not None and refined_start > left_breath[0] + TOL_S
    kept_right = right_breath is not None and refined_end < right_breath[1] - TOL_S
    if kept_right:
        return "kept_right"
    if kept_left:
        return "kept_left"
    return "none_found"


# --- render integration -----------------------------------------------------


def refine_segments(segments: list, joins: list[Join]) -> list:
    """Apply each join's refined span to the segments `apply_plan` renders.

    Segments are matched to joins by boundary, not by index: a cut at the very
    start or end of the part produces one segment edge and no join, and a
    carved filler produces a join between two fragments of the same keep.
    Anything that cannot be matched is left exactly as the plan asked for.
    """
    refined = [replace(segment) for segment in segments]
    if not refined:
        return refined
    for join in joins:
        start, end = join.requested
        left_index = _nearest(refined, start, attribute="end")
        right_index = _nearest(refined, end, attribute="start")
        new_start, new_end = join.refined
        if left_index is not None and right_index == left_index + 1:
            refined[left_index] = replace(refined[left_index], end=new_start)
            refined[right_index] = replace(
                refined[right_index],
                start=new_end,
                crossfade_s=join.crossfade_ms / 1000.0,
                curve=join.curve,
                gap_s=(join.gap_ms / 1000.0) if join.gap_source == "room_tone" else 0.0,
                room_tone_start=join.room_tone_start if join.gap_source == "room_tone" else None,
            )
        elif left_index is not None and right_index is None:
            refined[left_index] = replace(refined[left_index], end=new_start)
        elif right_index is not None and left_index is None:
            refined[right_index] = replace(refined[right_index], start=new_end)
    return [segment for segment in refined if segment.end - segment.start > TOL_S]


def _nearest(segments: list, value: float, *, attribute: str) -> int | None:
    for index, segment in enumerate(segments):
        if abs(getattr(segment, attribute) - value) <= 1e-3:
            return index
    return None


def join_crossfade(segment, base_crossfade_s: float, filler_crossfade_s: float) -> float:
    """The crossfade requested *before* `segment`, before length clamping."""
    if getattr(segment, "crossfade_s", None) is not None:
        return float(segment.crossfade_s)
    return filler_crossfade_s if segment.fade_before else base_crossfade_s


# --- measurement (rule 8) ---------------------------------------------------


def measure_joins(
    rendered_wav: Path,
    joins: list[Join],
    config: AppConfig | None = None,
    *,
    silence_db: float | None = None,
) -> list[Join]:
    """Score every join on the rendered file and flag the ones to listen to.

    `silence_db` is the threshold `analyze_joins` already resolved for the
    source; pass it so a relative policy costs one loudness measurement per
    render rather than two, and so the scorer's idea of "silent" is the one the
    refinement used.
    """
    rendered_wav = Path(rendered_wav)
    measurable = [join for join in joins if join.output_time is not None]
    if not measurable:
        return joins
    cfg = splice_config(config) or SpliceConfig()
    if silence_db is None:
        silence_db, _note = silence_threshold(cfg, rendered_wav, config)
    cfg = replace(cfg, silence_db=float(silence_db))
    sr = _sample_rate(rendered_wav, config)
    radius = _MEASURE_RMS_S + 0.030
    for join in measurable:
        half = (join.crossfade_ms / 1000.0) / 2.0
        after_offset = half + (join.gap_ms / 1000.0 if join.gap_source == "room_tone" else 0.0)
        centre = float(join.output_time)
        start = max(0.0, centre - half - radius)
        end = centre + after_offset + radius
        window = _decode_window(rendered_wav, config, start, end, sr)
        if window.samples.size < int(sr * 0.02):
            continue
        before = _slice(window, centre - half - _MEASURE_RMS_S, centre - half)
        after = _slice(window, centre + after_offset, centre + after_offset + _MEASURE_RMS_S)
        flags = [flag for flag in join.flags if flag in _PENALTIES]
        level_before, level_after = _rms_db(before), _rms_db(after)
        if (
            level_before > cfg.silence_db and level_after > cfg.silence_db
            and abs(level_before - level_after) > cfg.level_jump_db
        ):
            flags.append("level_jump")
        if _click(window, centre):
            flags.append("click")
        edge_before = _rms_db(_slice(window, centre - half - _MEASURE_EDGE_S, centre - half))
        edge_after = _rms_db(_slice(window, centre + after_offset, centre + after_offset + _MEASURE_EDGE_S))
        speech_level = cfg.silence_db + BREATH_HEADROOM_DB
        if edge_before >= speech_level and edge_after >= speech_level:
            flags.append("speech_at_boundary")
        join.flags = sorted(set(flags))
        join.score = round(max(0.0, min(1.0, 1.0 - sum(_PENALTIES.get(flag, 0.0) for flag in join.flags))), 4)
    return joins


def _slice(window: _Window, start: float, end: float) -> np.ndarray:
    first = max(0, int(round((start - window.t0) * window.sr)))
    last = min(window.samples.size, int(round((end - window.t0) * window.sr)))
    return window.samples[first:last] if last > first else window.samples[:0]


def _rms_db(block: np.ndarray) -> float:
    if block.size == 0:
        return SILENT_DB
    values = block.astype(np.float64)
    rms = float(np.sqrt(np.mean(values * values)))
    if rms <= 0.0:
        return SILENT_DB
    return max(SILENT_DB, 20.0 * math.log10(rms / FULL_SCALE))


def _click(window: _Window, centre: float) -> bool:
    """A first-difference spike at the join that the rest of the window lacks."""
    diff = np.abs(np.diff(window.samples.astype(np.float64)))
    if diff.size < 16:
        return False
    index = int(round((centre - window.t0) * window.sr))
    radius = max(1, int(round(_CLICK_RADIUS_S * window.sr)))
    first, last = max(0, index - radius), min(diff.size, index + radius + 1)
    if last <= first:
        return False
    peak = float(np.max(diff[first:last]))
    background = float(np.percentile(diff, 95))
    return peak > _CLICK_FLOOR and peak > _CLICK_RATIO * max(background, 1.0)


def listen_joins(joins: Iterable[Join]) -> list[Join]:
    """Joins a human should audition: a flag, or a score under 0.6 (rule 8)."""
    return [join for join in joins if join.flags or (join.score is not None and join.score < 0.6)]
