from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Callable

from .config import AppConfig, resolve_ffmpeg_binaries


class FFmpegError(RuntimeError):
    pass


class FFmpegCancelled(FFmpegError):
    """Raised when `should_cancel()` asked for the run to stop.

    A subclass of FFmpegError so every existing `except FFmpegError` still
    catches it, but distinguishable by the render job, which reports
    `cancelled` (and deletes the partial output) rather than `failed`.
    """


# How often the cancel watchdog below asks `should_cancel()`. A render of a
# 66-minute part emits progress lines continuously, but the reader loop can
# still sit in `readline` for a while, so the kill decision lives on its own
# thread rather than between two parsed lines.
CANCEL_POLL_S = 0.1


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Terminate `proc` and everything it spawned (`ai_adapters._stop`).

    ffmpeg itself spawns no children, but it is started through a shell
    wrapper on some installs, so the tree -- never a process *name* -- is what
    gets killed. On POSIX this relies on the caller having started the process
    in its own session (see `start_new_session` below); without one, killing
    the group would reach this interpreter too, so the plain kill is used.
    """
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover - defensive
        pass


def run_ffprobe_json(path: Path, config: AppConfig | None = None) -> dict:
    _, ffprobe = resolve_ffmpeg_binaries(config)
    cmd = [
        str(ffprobe),
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    # ffmpeg/ffprobe output can contain metadata in encodings that are not
    # representable by the Windows system codec (commonly cp1252).  Explicit
    # decoding keeps a single malformed log byte from aborting an otherwise
    # valid probe and being reported by the upload API as HTTP 415.
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise FFmpegError(f"ffprobe failed for {path}: {result.stderr.strip()}")
    return json.loads(result.stdout)


def parse_progress_time(line: str, duration: float | None = None) -> float | None:
    """Parse out_time or out_time_ms/out_time_us from an ffmpeg progress line into seconds.

    Returns seconds as a float, or None if the line does not contain time info.
    """
    text = line.strip()
    if not text or "=" not in text:
        return None
    key, val = text.split("=", 1)
    key = key.strip()
    val = val.strip()

    if key == "out_time":
        if val == "N/A":
            return None
        if ":" in val:
            parts = val.split(":")
            try:
                if len(parts) == 3:
                    h = float(parts[0])
                    m = float(parts[1])
                    s = float(parts[2])
                    sign = -1.0 if parts[0].strip().startswith("-") else 1.0
                    return sign * (abs(h) * 3600 + m * 60 + s)
                elif len(parts) == 2:
                    m = float(parts[0])
                    s = float(parts[1])
                    sign = -1.0 if parts[0].strip().startswith("-") else 1.0
                    return sign * (abs(m) * 60 + s)
            except ValueError:
                return None
        try:
            return float(val)
        except ValueError:
            return None

    if key in ("out_time_ms", "out_time_us"):
        if val == "N/A":
            return None
        try:
            return float(val) / 1_000_000.0
        except ValueError:
            return None

    return None


def parse_ffmpeg_progress_line(line: str, duration: float, expected_bytes: float | None = None) -> float | None:
    """Extract fraction complete (0.0 to 1.0) from an ffmpeg -progress line against duration."""
    text = line.strip()
    if text == "progress=end":
        return 1.0
    if duration is None or duration <= 0 or not math.isfinite(duration):
        return None
    elapsed = parse_progress_time(text, duration=duration)
    if elapsed is not None:
        return round(min(1.0, max(0.0, elapsed / duration)), 4)
    if expected_bytes is not None and expected_bytes > 0 and text.startswith("total_size="):
        val = text.split("=", 1)[1].strip()
        if val.isdigit():
            bytes_done = float(val)
            if bytes_done > 0:
                return round(min(0.99, max(0.0, bytes_done / expected_bytes)), 4)
    return None


def parse_ffmpeg_progress(lines: Iterable[str], duration: float) -> list[float]:
    """Parse an iterable of progress lines and return all extracted fractions (0.0 .. 1.0)."""
    fractions: list[float] = []
    for line in lines:
        frac = parse_ffmpeg_progress_line(line, duration)
        if frac is not None:
            fractions.append(frac)
    return fractions


def run_ffmpeg(
    args: list[str],
    config: AppConfig | None = None,
    *,
    duration: float | None = None,
    progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess:
    if (progress is not None or should_cancel is not None) and duration is not None:
        return run_ffmpeg_with_progress(args, duration=duration, progress=progress, config=config,
                                        should_cancel=should_cancel)
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    cmd = [str(ffmpeg), "-hide_banner", "-y", *args]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise FFmpegError(f"ffmpeg failed: {' '.join(cmd)}\n{result.stderr}")
    return result


def run_ffmpeg_with_progress(
    args: list[str],
    duration: float,
    progress: Callable[[float], None] | None = None,
    config: AppConfig | None = None,
    stats_period: float | None = 0.001,
    min_interval: float = 0.1,
    min_delta: float = 0.02,
    should_cancel: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess:
    """Run ffmpeg via Popen with -progress pipe:1 -nostats, streaming fraction-complete (0..1).

    Parses out_time_ms / out_time lines against duration and invokes progress(fraction).
    Emissions are throttled to at most once every min_interval seconds (default 0.1s)
    or when progress advances by min_delta (default 0.02 / 2%), with guaranteed final
    emission at 1.0. Process lifecycle is strictly guarded with cleanup on any exception.
    """
    if (progress is None and should_cancel is None) or duration is None or duration <= 0:
        return run_ffmpeg(args, config)

    # Estimate expected output bytes from audio bitrate to support fallback progress
    # reporting when ffmpeg intermittently reports out_time=N/A before trailer write.
    bitrate = 128_000.0
    for i, a in enumerate(args):
        if a in ("-b:a", "-b", "-ab") and i + 1 < len(args):
            v = args[i + 1].lower()
            if v.endswith("k"):
                try:
                    bitrate = float(v[:-1]) * 1000.0
                except ValueError:
                    pass
            elif v.isdigit():
                bitrate = float(v)
    expected_bytes = (bitrate / 8.0) * duration if duration and duration > 0 else None

    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    cmd = [str(ffmpeg), "-hide_banner", "-nostats", "-progress", "pipe:1"]
    if stats_period is not None and stats_period > 0:
        cmd.extend(["-stats_period", f"{stats_period:g}"])
    cmd.extend(["-y", *args])

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        # Only when a cancel can arrive: `kill_process_tree` uses killpg on
        # POSIX, which would reach this interpreter if ffmpeg shared its
        # process group.
        **({"start_new_session": True} if (should_cancel is not None and os.name != "nt") else {}),
    )

    cancelled = threading.Event()
    watchdog: threading.Thread | None = None
    if should_cancel is not None:
        def _watch_for_cancel() -> None:
            while proc.poll() is None:
                try:
                    wants_stop = bool(should_cancel())
                except Exception:  # pragma: no cover - a broken predicate must not wedge the render
                    return
                if wants_stop:
                    cancelled.set()
                    kill_process_tree(proc)
                    return
                time.sleep(CANCEL_POLL_S)

        watchdog = threading.Thread(target=_watch_for_cancel, name="ffmpeg-cancel-watchdog", daemon=True)
        watchdog.start()

    stderr_lines: list[str] = []

    def _collect_stderr():
        if proc.stderr:
            for err_line in proc.stderr:
                stderr_lines.append(err_line)

    err_thread = threading.Thread(target=_collect_stderr, daemon=True)
    err_thread.start()

    stdout_lines: list[str] = []
    last_emitted_fraction: float | None = None
    last_emitted_time: float = 0.0

    try:
        if proc.stdout:
            for line in proc.stdout:
                stdout_lines.append(line)
                frac = parse_ffmpeg_progress_line(line, duration, expected_bytes=expected_bytes)
                if progress is not None and frac is not None and frac != last_emitted_fraction:
                    now = time.monotonic()
                    should_emit = (
                        last_emitted_fraction is None
                        or (now - last_emitted_time >= min_interval)
                        or (frac - last_emitted_fraction >= min_delta)
                        or frac >= 1.0
                    )
                    if should_emit:
                        progress(frac)
                        last_emitted_fraction = frac
                        last_emitted_time = now
    except BaseException:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            if proc.stdout:
                proc.stdout.read()
        except Exception:
            pass
        raise
    finally:
        try:
            proc.wait(timeout=5.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5.0)
            except Exception:
                pass
        err_thread.join(timeout=5.0)
        if watchdog is not None:
            watchdog.join(timeout=5.0)

    stderr_text = "".join(stderr_lines)
    stdout_text = "".join(stdout_lines)

    if cancelled.is_set():
        raise FFmpegCancelled("ffmpeg was cancelled")

    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg failed: {' '.join(cmd)}\n{stderr_text}")

    if progress is not None and (last_emitted_fraction is None or last_emitted_fraction < 1.0):
        progress(1.0)

    return subprocess.CompletedProcess(
        args=cmd,
        returncode=proc.returncode,
        stdout=stdout_text,
        stderr=stderr_text,
    )


def _parse_loudnorm_json(stderr_text: str) -> dict:
    start = stderr_text.rfind("{")
    end = stderr_text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise FFmpegError("Could not find loudnorm JSON block in ffmpeg output")
    return json.loads(stderr_text[start:end + 1])


def measure_loudness(path: Path, config: AppConfig | None = None) -> dict:
    """Run loudnorm in measure-only mode and parse the JSON block ffmpeg prints to stderr."""
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    cmd = [
        str(ffmpeg),
        "-hide_banner", "-nostats",
        "-i", str(path),
        "-af", "loudnorm=print_format=json",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise FFmpegError(f"loudnorm measure failed for {path}: {result.stderr.strip()}")
    return _parse_loudnorm_json(result.stderr)


def measure_mean_volume(path: Path, start: float, duration: float, config: AppConfig | None = None) -> float:
    """Mean volume in dBFS of a cropped window, via the volumedetect filter."""
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    cmd = [
        str(ffmpeg), "-hide_banner", "-nostats",
        "-ss", f"{start:.6f}", "-t", f"{duration:.6f}",
        "-i", str(path),
        "-af", "volumedetect",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise FFmpegError(f"volumedetect failed for {path}: {result.stderr.strip()}")
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?) dB", result.stderr)
    if not match:
        raise FFmpegError(f"volumedetect produced no mean_volume for {path}")
    return float(match.group(1))


def decode_pcm_s16le_mono(path: Path, config: AppConfig | None = None, *, start: float | None = None,
                          duration: float | None = None, sample_rate: int | None = None) -> bytes:
    """Decode `path` to raw little-endian 16-bit mono PCM.

    Native sample rate unless `sample_rate` is given, in which case ffmpeg
    resamples to it. A caller that converts sample counts back into seconds
    must pass the rate it is going to assume: a file whose real rate differs
    from the caller's (a re-encoded part, a hand-edited plan) otherwise yields
    samples that are positioned and measured against the wrong clock.
    """
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    cmd = [
        str(ffmpeg), "-hide_banner", "-nostats",
        *(["-ss", f"{start:.6f}"] if start is not None else []),
        "-i", str(path),
        *(["-t", f"{duration:.6f}"] if duration is not None else []),
        "-ac", "1",
        *(["-ar", str(int(sample_rate))] if sample_rate else []),
        "-f", "s16le", "-acodec", "pcm_s16le", "-",
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        raise FFmpegError(f"pcm decode failed for {path}: {result.stderr.decode(errors='replace')}")
    return result.stdout


def ffmpeg_version(config: AppConfig | None = None) -> str:
    ffmpeg, _ = resolve_ffmpeg_binaries(config)
    result = subprocess.run(
        [str(ffmpeg), "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    return result.stdout.splitlines()[0] if result.stdout else "unknown"


def generate_synthetic_audio(path: Path, duration: float = 30.0, config: AppConfig | None = None) -> None:
    """Create a mono 44.1kHz WAV: a steady tone mixed with white noise, for selftest."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    args = [
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-f", "lavfi", "-i", f"anoisesrc=duration={duration}:color=white:amplitude=0.05",
        "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=first,volume=0.8[out]",
        "-map", "[out]",
        "-ar", "44100", "-ac", "1",
        str(path),
    ]
    run_ffmpeg(args, config)
