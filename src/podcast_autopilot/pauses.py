"""Silence detection and non-destructive pause-tightening edit plans."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from pathlib import Path

from .audit import audit_plan, sha256_of_file
from .config import (
    AppConfig,
    LoudnessConfig,
    PauseConfig,
    effective_loudness_target_i,
    part_loudness_targets,
    relative_level_offset,
)
from .ffmpeg import run_ffmpeg, run_ffprobe_json
from .plan import EditPlan, PlanItem, ProfileInfo, RenderSettings, SourceInfo, SCHEMA_ID, save_plan
from .probe import probe_audio, probe_audio_format

_TIMESTAMP = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
_START = re.compile(rf"silence_start:\s*({_TIMESTAMP})")
_END = re.compile(rf"silence_end:\s*({_TIMESTAMP})")

# Used for a relative threshold when the file's integrated loudness cannot be
# measured (digital silence / non-finite): the pre-0.1.0 absolute default.
ABSOLUTE_NOISE_FALLBACK = "-35dB"


def resolve_noise_threshold(noise: str, integrated_lufs: float | None) -> str:
    """Turn `pauses.noise` into the absolute dBFS value silencedetect needs.

    `"-35dB"` (or any string without an `LU` suffix) is passed through as an
    absolute threshold. `"<offset>LU"` is relative to the file's integrated
    loudness: `"0LU"` on a -16 LUFS cleaned part becomes `-16dB`, on a
    -35 LUFS raw recording `-35dB`. A fixed dBFS threshold cannot serve both:
    the same programme sits ~20 dB higher after `clean`, so `-35dB` finds no
    pause longer than a breath on normalised audio.

    The `LU` grammar is `config.relative_level_offset`, shared with
    `splice.silence_db`, so the two thresholds cannot drift apart.
    """
    offset = relative_level_offset(noise)
    if offset is None:
        return str(noise).strip()
    if integrated_lufs is None or not math.isfinite(integrated_lufs):
        return ABSOLUTE_NOISE_FALLBACK
    return f"{integrated_lufs + offset:.2f}dB"


def detect_silences(
    audio_path: Path,
    config: AppConfig | None = None,
    integrated_lufs: float | None = None,
) -> list[tuple[float, float]]:
    config = config or AppConfig()
    pauses = config.pauses or PauseConfig()
    if integrated_lufs is None and relative_level_offset(pauses.noise) is not None:
        integrated_lufs = probe_audio(audio_path, config).get("input_i")
    noise = resolve_noise_threshold(pauses.noise, integrated_lufs)
    ffmpeg_args = ["-i", str(audio_path), "-af", f"silencedetect=noise={noise}:d={pauses.min_duration:g}", "-f", "null", "-"]
    result = run_ffmpeg(ffmpeg_args, config)
    text = result.stderr
    events = sorted(
        [(m.start(), "start", float(m.group(1))) for m in _START.finditer(text)]
        + [(m.start(), "end", float(m.group(1))) for m in _END.finditer(text)],
    )
    silences: list[tuple[float, float]] = []
    active: float | None = None
    for _, kind, value in events:
        if kind == "start":
            active = value
        elif active is not None and value > active:
            silences.append((active, value))
            active = None
    if active is not None:
        raw_duration = run_ffprobe_json(audio_path, config).get("format", {}).get("duration")
        if raw_duration is not None and float(raw_duration) > active:
            silences.append((active, float(raw_duration)))
    return silences


def _candidate_cuts(silences: list[tuple[float, float]], duration: float, p: PauseConfig) -> list[tuple[float, float, float]]:
    candidates: list[tuple[float, float, float, bool, bool]] = []
    for start, end in silences:
        length = end - start
        if length <= p.max_keep:
            continue
        if start <= 0.001:  # Preserve the requested head, including the usual 0.3s.
            cut_start, cut_end = min(end, max(0.0, p.head, p.guard)), end
        elif end >= duration - 0.001:  # Preserve the requested tail.
            cut_start, cut_end = start, max(start, duration - max(0.0, p.tail, p.guard))
        else:
            keep_gap = max(0.0, p.target, 2 * p.guard)
            cut_start = start + keep_gap / 2
            cut_end = end - keep_gap / 2
        cut_start = max(start, cut_start)
        cut_end = min(end, cut_end)
        if cut_end > cut_start:
            candidates.append((cut_start, cut_end, length, start <= 0.001, end >= duration - 0.001))

    # A cut must not strand a tiny output segment. Leading/trailing policy is
    # intentionally allowed to be below min_segment (head defaults to .3s).
    accepted: list[tuple[float, float, float, bool, bool]] = []
    for index, candidate in enumerate(candidates):
        start, end, length, leading, trailing = candidate
        previous_end = candidates[index - 1][1] if index else 0.0
        next_start = candidates[index + 1][0] if index + 1 < len(candidates) else duration
        # Check the actual keep spans created by the complement renderer. The
        # old absolute-position check missed short speech spans between two
        # otherwise valid cuts.
        before_ok = start - previous_end >= p.min_segment
        after_ok = next_start - end >= p.min_segment
        if (before_ok or leading) and (after_ok or trailing):
            accepted.append(candidate)
        # Leading/trailing policies intentionally allow head/tail below
        # min_segment (the defaults are 0.3s and 1.0s respectively).
    return accepted


def build_pause_plan(
    audio_path: Path,
    config: AppConfig | None = None,
    integrated_lufs: float | None = None,
) -> EditPlan:
    config = config or AppConfig()
    p = config.pauses or PauseConfig()
    if integrated_lufs is None and relative_level_offset(p.noise) is not None:
        info = probe_audio(audio_path, config)
        integrated_lufs = info.get("input_i")
        duration = info["duration"]
        sr = info["sr"]
        channels = info["channels"]
    else:
        info = probe_audio_format(audio_path, config)
        duration = info["duration"]
        sr = info["sr"]
        channels = info["channels"]

    cuts = _candidate_cuts(detect_silences(audio_path, config, integrated_lufs=integrated_lufs), duration, p)
    items = [PlanItem(id=f"cut-{idx:04d}", kind="cut", start=start, end=end,
                      reason=f"pause {length:.2f}s -> {length - (end-start):.2f}s", enabled=True)
             for idx, (start, end, length, _leading, _trailing) in enumerate(cuts, 1)]
    if not items:
        # No pause was long enough to cut: a cut-only plan with zero items has
        # no complement for apply.py to render (nothing "kept"), so fall back
        # to an explicit identity keep spanning the whole file.
        items = [PlanItem(id="keep-0001", kind="keep", start=0.0, end=duration, reason="no cuts found", enabled=True)]
    source = SourceInfo(path=str(audio_path), sha256=sha256_of_file(audio_path), duration=duration,
                        sr=sr, channels=channels)
    profile = ProfileInfo(name=config.profile_name, max_removed_fraction=p.max_removed_fraction)
    crossfade = 0.02
    predicted = duration - sum(item.end-item.start for item in items)
    if items:
        predicted -= crossfade * len(items)  # complement yields one join per cut
    # The plan carries the delivery targets its profile resolved (preset, true
    # peak rule, dual-mono compensation for a mono source), so every later
    # reader -- the editor, the QC tab, a render from a saved plan -- sees the
    # same pair of numbers `clean` rendered this part to. That is the voice
    # chain's pair, which a profile may point somewhere other than the episode
    # master; quoting the top-level pair here would report the part off-target
    # by the size of that override.
    loudness_policy = config.loudness or LoudnessConfig()
    part_target_i, part_target_tp = part_loudness_targets(config)
    render_target_i, _compensated = effective_loudness_target_i(
        part_target_i, channels=channels,
        dual_mono_compensation=loudness_policy.dual_mono_compensation,
    )
    plan = EditPlan(schema=SCHEMA_ID, created=datetime.now(timezone.utc).isoformat(), source=source,
                    profile=profile, items=items, predicted_duration=max(0.0, predicted),
                    render=RenderSettings(loudness_target_i=render_target_i,
                                          loudness_target_tp=part_target_tp))
    result = audit_plan(plan, audio_path)
    if not result.ok:
        raise ValueError("pause plan failed audit: " + "; ".join(result.errors))
    return plan


def write_pause_plan(audio_path: Path, out_dir: Path = Path("out"), config: AppConfig | None = None) -> tuple[Path, EditPlan]:
    plan = build_pause_plan(Path(audio_path), config)
    path = Path(out_dir) / Path(audio_path).stem / "plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    save_plan(plan, path)
    return path, plan
