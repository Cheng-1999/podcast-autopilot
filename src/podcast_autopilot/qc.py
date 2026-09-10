from __future__ import annotations

import math
import re
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig, resolve_ffmpeg_binaries
from .ffmpeg import FFmpegError, measure_loudness
from .pcm_qc import inspect_pcm


@dataclass
class SilenceSpan:
    start: float
    end: float
    duration: float

    def to_dict(self) -> dict[str, float]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
        }


@dataclass
class AudioQCReport:
    # EBU R128 Loudness metrics
    integrated_loudness_lufs: float
    true_peak_dbtp: float
    loudness_range_lu: float
    threshold_lufs: float

    # Peak, RMS, clipping, DC offset
    peak_level_db: float
    rms_level_db: float
    clipped_samples: int | None
    dc_offset: float

    # Silence analysis
    silence_spans: list[SilenceSpan] = field(default_factory=list)

    # Compliance targets and outcomes
    target_loudness_lufs: float = -16.0
    max_true_peak_dbtp: float = -1.0
    compliant: bool = True
    warnings: list[str] = field(default_factory=list)
    pcm: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        def number(value: float, digits: int = 2) -> float | None:
            return round(value, digits) if math.isfinite(value) else None

        return {
            "integrated_loudness_lufs": number(self.integrated_loudness_lufs),
            "true_peak_dbtp": number(self.true_peak_dbtp),
            "loudness_range_lu": number(self.loudness_range_lu),
            "threshold_lufs": number(self.threshold_lufs),
            "peak_level_db": number(self.peak_level_db),
            "rms_level_db": number(self.rms_level_db),
            "clipped_samples": self.clipped_samples,
            "dc_offset": number(self.dc_offset, 6),
            "silence_spans": [s.to_dict() for s in self.silence_spans],
            "target_loudness_lufs": self.target_loudness_lufs,
            "max_true_peak_dbtp": self.max_true_peak_dbtp,
            "compliant": self.compliant,
            "warnings": list(self.warnings),
            "pcm": self.pcm,
        }


def parse_astats_output(stderr: str) -> dict[str, Any]:
    """Parse output from ffmpeg's astats audio filter.

    Extracts DC offset, clipped sample count, peak level dB, and RMS level dB.
    Prefers the 'Overall' section when multi-channel, or aggregates channel data.
    """
    overall_match = re.search(r"Overall\s*\n((?:[ \t]*[^\r\n]+[\r\n]+)+)", stderr)
    target_text = overall_match.group(1) if overall_match else stderr

    numeric = r"([+-]?(?:\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|inf|nan))(?=\s|$)"
    # Missing measurements are unknown, never evidence of a zero-valued signal.
    dc_matches = re.findall(r"DC offset:\s*" + numeric, target_text, re.I)
    if dc_matches:
        dc_values = [float(x) for x in dc_matches]
        dc_offset = max(dc_values, key=abs)
    else:
        dc_offset = math.nan

    # Clipped samples
    clip_matches = re.findall(r"Number of clipped samples:\s*(\d+)", target_text)
    clipped_samples = sum(int(x) for x in clip_matches) if clip_matches else None

    # Peak level dB
    peak_matches = re.findall(r"Peak level dB:\s*" + numeric, target_text, re.I)
    peak_level_db = max(float(x) for x in peak_matches) if peak_matches else math.nan

    # RMS level dB
    rms_matches = re.findall(r"RMS level dB:\s*" + numeric, target_text, re.I)
    rms_level_db = max(float(x) for x in rms_matches) if rms_matches else math.nan

    return {
        "dc_offset": dc_offset,
        "clipped_samples": clipped_samples,
        "peak_level_db": peak_level_db,
        "rms_level_db": rms_level_db,
    }


def parse_silence_output(
    stderr: str,
    total_duration: float | None = None,
    min_silence_sec: float = 3.0,
) -> list[SilenceSpan]:
    """Parse output from ffmpeg's silencedetect filter.

    Extracts silence intervals longer than min_silence_sec.
    """
    spans: list[SilenceSpan] = []
    current_start: float | None = None

    for line in stderr.splitlines():
        start_match = re.search(r"silence_start:\s*([-\d.]+)", line)
        if start_match:
            try:
                current_start = max(0.0, float(start_match.group(1)))
            except ValueError:
                current_start = None
            continue

        end_match = re.search(r"silence_end:\s*([-\d.]+)\s*\|\s*silence_duration:\s*([-\d.]+)", line)
        if end_match:
            try:
                s_end = float(end_match.group(1))
                s_dur = float(end_match.group(2))
                s_start = current_start if current_start is not None else max(0.0, s_end - s_dur)
                if s_dur >= min_silence_sec:
                    spans.append(SilenceSpan(start=s_start, end=s_end, duration=s_dur))
            except ValueError:
                pass
            current_start = None

    # If silence started and continued until EOF
    if current_start is not None and total_duration is not None:
        tail_dur = total_duration - current_start
        if tail_dur >= min_silence_sec:
            spans.append(SilenceSpan(start=current_start, end=total_duration, duration=tail_dur))

    return spans


def measure_qc(
    audio_path: Path,
    config: AppConfig | None = None,
    *,
    min_silence_sec: float = 3.0,
    silence_noise_db: float = -50.0,
    target_loudness_lufs: float = -16.0,
    max_true_peak_dbtp: float = -1.0,
    total_duration: float | None = None,
) -> AudioQCReport:
    """Analyze audio quality and compliance using EBU R128, astats, and silencedetect."""
    for name, value in {
        "min_silence_sec": min_silence_sec,
        "silence_noise_db": silence_noise_db,
        "target_loudness_lufs": target_loudness_lufs,
        "max_true_peak_dbtp": max_true_peak_dbtp,
    }.items():
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
    if min_silence_sec <= 0:
        raise ValueError("min_silence_sec must be positive")
    if total_duration is not None and (not math.isfinite(total_duration) or total_duration < 0):
        raise ValueError("total_duration must be finite and nonnegative")
    audio_path = Path(audio_path)
    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    # 1. Measure EBU R128 integrated loudness, True Peak, LRA
    loudness = measure_loudness(audio_path, config)
    integrated_loudness = float(loudness.get("input_i", "nan"))
    true_peak = float(loudness.get("input_tp", "nan"))
    loudness_range = float(loudness.get("input_lra", "nan"))
    threshold = float(loudness.get("input_thresh", "nan"))

    # 2. Run astats and silencedetect
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    cmd = [
        str(ffmpeg),
        "-hide_banner", "-nostats",
        "-i", str(audio_path),
        "-af", f"astats,silencedetect=noise={silence_noise_db:g}dB:d={min_silence_sec:g}",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise FFmpegError(f"audio QC analysis failed for {audio_path}: {result.stderr.strip()}")

    astats = parse_astats_output(result.stderr)
    silence_spans = parse_silence_output(
        result.stderr,
        total_duration=total_duration,
        min_silence_sec=min_silence_sec,
    )

    # 3. Evaluate compliance and generate advisory warnings
    warnings: list[str] = []
    compliant = True
    pcm = None
    try:
        pcm = inspect_pcm(audio_path)
    except (OSError, EOFError, ValueError, wave.Error):
        # Compressed/float formats need a separate decoded-sample scanner.
        compliant = False
        warnings.append("Integer PCM integrity/full-scale scan unavailable for this audio")
    if pcm is not None and pcm["full_scale_samples"]:
        compliant = False
        warnings.append(f"Clipping risk: {pcm['full_scale_samples']} full-scale PCM samples; inspect the audio")

    if not all(math.isfinite(value) for value in (
        integrated_loudness, true_peak, loudness_range, threshold,
        astats["dc_offset"], astats["peak_level_db"], astats["rms_level_db"],
    )):
        compliant = False
        warnings.append("QC measurements are non-finite or unavailable (including silence); compliance is not established")
    if astats["clipped_samples"] is None and pcm is None:
        compliant = False
        warnings.append("Clipped-sample count unavailable from this analyzer; zero clipping is not established")

    if not math.isnan(true_peak) and true_peak > (max_true_peak_dbtp + 0.1):
        compliant = False
        warnings.append(
            f"True Peak ({true_peak:.1f} dBTP) exceeds maximum limit of {max_true_peak_dbtp:.1f} dBTP"
        )

    if astats["clipped_samples"] is not None and astats["clipped_samples"] > 0:
        compliant = False
        warnings.append(f"Digital clipping detected: {astats['clipped_samples']} clipped samples")

    if abs(astats["dc_offset"]) > 0.005:
        compliant = False
        warnings.append(f"Excessive DC offset detected: {astats['dc_offset']:.5f}")

    if silence_spans:
        warnings.append(
            f"{len(silence_spans)} silence span(s) longer than {min_silence_sec:.1f}s detected"
        )

    if not math.isnan(integrated_loudness) and abs(integrated_loudness - target_loudness_lufs) > 2.0:
        compliant = False
        warnings.append(
            f"Integrated loudness ({integrated_loudness:.1f} LUFS) deviates from target {target_loudness_lufs:.1f} LUFS (±2.0 LU tolerance)"
        )

    return AudioQCReport(
        integrated_loudness_lufs=integrated_loudness,
        true_peak_dbtp=true_peak,
        loudness_range_lu=loudness_range,
        threshold_lufs=threshold,
        peak_level_db=astats["peak_level_db"],
        rms_level_db=astats["rms_level_db"],
        clipped_samples=astats["clipped_samples"],
        dc_offset=astats["dc_offset"],
        silence_spans=silence_spans,
        target_loudness_lufs=target_loudness_lufs,
        max_true_peak_dbtp=max_true_peak_dbtp,
        compliant=compliant,
        warnings=warnings,
        pcm=pcm,
    )
