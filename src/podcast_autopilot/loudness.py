"""Loudness over time: the EBU R128 series behind the QC tab's meter (D4).

`ffmpeg -af ebur128=peak=true` prints one line per 100 ms with the momentary
(400 ms) and short-term (3 s) loudness, the running integrated value, the
running loudness range and the frame's true peak, then a summary block with
the final integrated / LRA / peak. This module runs that once and turns it
into a bounded series a chart can draw, plus the three final numbers.

Nothing here measures anything the QC report does not already measure: the
integrated value this returns and `ffmpeg.measure_loudness`'s `input_i` are
the same programme loudness, computed by the same filter family. What the
series adds is *where* in the part the loudness went.
"""
from __future__ import annotations

import math
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import AppConfig, resolve_ffmpeg_binaries
from .ffmpeg import FFmpegError

# A 66-minute part emits ~40,000 frame lines; a chart 2,000 px wide cannot draw
# them and a JSON response should not carry them.
MAX_POINTS = 2000

# `-120.7` is what the filter prints for "no measurement yet" (its floor), so a
# reader can tell it apart from a real -120 LUFS passage only by knowing the
# floor. It is carried through as-is and left to the caller to clamp.
SILENCE_FLOOR_LUFS = -120.7
# The same number for the true-peak column, named for the unit it is in: a
# digital-silence frame has a peak of -inf dBFS, and reporting a *loudness*
# constant in a dBFS column misleads anyone reading the cached JSON.
SILENCE_FLOOR_DBFS = -120.7

_NUMBER = r"(-?(?:\d+(?:\.\d+)?|inf|nan))"
_FRAME = re.compile(
    r"\bt:\s*" + _NUMBER
    + r".*?TARGET:\s*" + _NUMBER + r"\s*LUFS"
    + r".*?\bM:\s*" + _NUMBER
    + r".*?\bS:\s*" + _NUMBER
    + r".*?\bI:\s*" + _NUMBER + r"\s*LUFS"
    + r".*?\bLRA:\s*" + _NUMBER + r"\s*LU"
)
_FTPK = re.compile(r"\bFTPK:\s*((?:\s*-?(?:\d+(?:\.\d+)?|inf|nan))+)\s*dBFS")
_SUMMARY_I = re.compile(r"Integrated loudness:\s*\n\s*I:\s*" + _NUMBER + r"\s*LUFS")
_SUMMARY_LRA = re.compile(r"Loudness range:\s*\n\s*LRA:\s*" + _NUMBER + r"\s*LU")
_SUMMARY_PEAK = re.compile(r"True peak:\s*\n\s*Peak:\s*" + _NUMBER + r"\s*dBFS")


def _number(text: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError):
        return math.nan
    return value


def _finite(value: float) -> float | None:
    return round(value, 2) if math.isfinite(value) else None


def _floor(value: float, floor: float = SILENCE_FLOOR_LUFS) -> float:
    """A point of the series is always a number: a chart cannot plot `null`.

    A value ffmpeg could not produce reads as the filter's own floor, which is
    what it prints for "nothing measured here" anyway. `floor` carries the unit
    of the column being filled -- LUFS for m/s/i, dBFS for the peak.
    """
    return round(value, 2) if math.isfinite(value) else floor


@dataclass
class LoudnessSeries:
    """A part's loudness over time, plus the numbers a receipt would record."""

    points: list[dict] = field(default_factory=list)
    integrated_lufs: float = math.nan
    loudness_range_lu: float = math.nan
    true_peak_dbtp: float = math.nan
    target_lufs: float = math.nan
    duration_s: float = 0.0
    frames: int = 0  # lines parsed before downsampling

    def to_dict(self) -> dict:
        """The wire shape the QC tab's chart reads.

        `target_lufs` -- the -23 LUFS reference `ebur128` normalises its own
        output to -- is deliberately not here: the line a reader wants drawn is
        the profile's delivery target, which the endpoint adds as `target_i`.
        """
        return {
            "points": self.points,
            "point_count": len(self.points),
            "frames": self.frames,
            "integrated": _finite(self.integrated_lufs),
            "lra": _finite(self.loudness_range_lu),
            "true_peak": _finite(self.true_peak_dbtp),
            "duration_s": round(self.duration_s, 3),
        }


def _downsample(points: list[dict], limit: int = MAX_POINTS) -> list[dict]:
    """At most `limit` points, keeping the loud end of every bucket.

    A meter that averaged its buckets would hide exactly what it is read for:
    the overshoot. Momentary, short-term and true peak keep the bucket's
    maximum; the running integrated value keeps the bucket's last sample,
    because it is a cumulative figure whose last sample is the current one.
    """
    if limit <= 0 or len(points) <= limit:
        return points
    buckets: list[dict] = []
    count = len(points)
    for index in range(limit):
        first = (index * count) // limit
        last = max(first + 1, ((index + 1) * count) // limit)
        block = points[first:last]
        tail = block[-1]
        buckets.append({
            "t": tail["t"],
            "m": max(p["m"] for p in block),
            "s": max(p["s"] for p in block),
            "i": tail["i"],
            "tp": max(p["tp"] for p in block),
        })
    return buckets


def parse_ebur128(stderr: str, *, limit: int = MAX_POINTS) -> LoudnessSeries:
    """Turn one `ebur128=peak=true` run's stderr into a bounded series.

    Written as a pure parser so the shape of the series can be tested without
    ffmpeg, and so a future ffmpeg whose framelog gains a column still parses:
    every field is matched by name, never by position.
    """
    points: list[dict] = []
    target = math.nan
    for line in stderr.splitlines():
        match = _FRAME.search(line)
        if not match:
            continue
        t, target_text, momentary, short, integrated = (match.group(index) for index in range(1, 6))
        if math.isnan(target):
            target = _number(target_text)
        peak = math.nan
        peaks = _FTPK.search(line)
        if peaks:
            values = [_number(value) for value in peaks.group(1).split()]
            finite = [value for value in values if math.isfinite(value)]
            peak = max(finite) if finite else math.nan
        points.append({
            "t": round(_number(t), 3),
            "m": _floor(_number(momentary)),
            "s": _floor(_number(short)),
            "i": _floor(_number(integrated)),
            "tp": _floor(peak, SILENCE_FLOOR_DBFS),
            # The running LRA is deliberately dropped: only the final one (from
            # the summary block below) means anything to a reader.
        })
    summary_i = _SUMMARY_I.search(stderr)
    summary_lra = _SUMMARY_LRA.search(stderr)
    summary_peak = _SUMMARY_PEAK.search(stderr)
    duration = points[-1]["t"] if points else 0.0
    frames = len(points)
    return LoudnessSeries(
        points=_downsample(points, limit),
        integrated_lufs=_number(summary_i.group(1)) if summary_i else math.nan,
        loudness_range_lu=_number(summary_lra.group(1)) if summary_lra else math.nan,
        true_peak_dbtp=_number(summary_peak.group(1)) if summary_peak else math.nan,
        target_lufs=target,
        duration_s=float(duration),
        frames=frames,
    )


def measure_loudness_series(path: Path, config: AppConfig | None = None,
                            *, limit: int = MAX_POINTS) -> LoudnessSeries:
    """One `ebur128=peak=true` pass over `path`, parsed into a series."""
    path = Path(path)
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    result = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-nostats", "-i", str(path),
         "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        raise FFmpegError(f"ebur128 measurement failed for {path}: {result.stderr.strip()}")
    series = parse_ebur128(result.stderr, limit=limit)
    if not series.points:
        raise FFmpegError(f"ebur128 produced no measurements for {path}")
    return series
