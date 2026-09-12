from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

from .config import AppConfig
from .ffmpeg import measure_loudness, run_ffprobe_json

# `probe_audio` costs a full loudnorm pass over the file, and the splice engine
# and the loudness meter ask for the same part's numbers repeatedly within one
# request (a relative `silence_db`, then a join analysis, then a series). The
# key is the triple every build system trusts -- (path, size, mtime) -- so a
# re-rendered or re-encoded file measures again. In-process only: nothing is
# written to disk and a new interpreter starts empty.
_PROBE_CACHE: "OrderedDict[tuple[str, int, int], dict]" = OrderedDict()
_PROBE_CACHE_MAX = 64
# Render jobs probe from worker threads while a request probes on the event
# loop: an unguarded `move_to_end` racing another thread's eviction of the same
# key raises `KeyError` out of `probe_audio`. The lock only ever wraps the
# dict mutations -- never the ffmpeg pass, which is the slow part and must stay
# concurrent.
_PROBE_CACHE_LOCK = threading.Lock()


def _cache_key(path: Path) -> tuple[str, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))


def clear_probe_cache() -> None:
    """Forget every memoized probe (tests, and a caller that rewrote a file)."""
    with _PROBE_CACHE_LOCK:
        _PROBE_CACHE.clear()


def probe_audio_format(path: Path, config: AppConfig | None = None) -> dict:
    """Return codec/format info (ffprobe) quickly without measuring loudness."""
    path = Path(path)
    info = run_ffprobe_json(path, config)

    audio_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio_streams:
        raise ValueError(f"No audio stream found in {path}")
    stream = audio_streams[0]
    fmt = info.get("format", {})

    duration_raw = fmt.get("duration") or stream.get("duration")
    duration = float(duration_raw) if duration_raw is not None else 0.0

    return {
        "path": str(path),
        "codec": stream.get("codec_name"),
        "sr": int(stream["sample_rate"]) if stream.get("sample_rate") else None,
        "channels": stream.get("channels"),
        "sample_fmt": stream.get("sample_fmt"),
        "duration": duration,
    }


def probe_audio(path: Path, config: AppConfig | None = None) -> dict:
    """Return codec/format info (ffprobe) plus integrated loudness (ffmpeg loudnorm measure pass).

    Memoized on (path, size, mtime): the same file is measured at most once per
    process until it changes. Each caller gets its own dict, so a caller that
    adds a key to the result cannot poison the next one's.
    """
    path = Path(path)
    key = _cache_key(path)
    if key is not None:
        with _PROBE_CACHE_LOCK:
            cached = _PROBE_CACHE.get(key)
            if cached is not None:
                _PROBE_CACHE.move_to_end(key)
                cached = dict(cached)
        if cached is not None:
            return cached
    res = probe_audio_format(path, config)
    loudness = measure_loudness(path, config)

    res.update({
        "input_i": float(loudness.get("input_i", "nan")),
        "input_tp": float(loudness.get("input_tp", "nan")),
        "input_lra": float(loudness.get("input_lra", "nan")),
        "input_thresh": float(loudness.get("input_thresh", "nan")),
    })
    if key is not None:
        with _PROBE_CACHE_LOCK:
            _PROBE_CACHE[key] = dict(res)
            while len(_PROBE_CACHE) > _PROBE_CACHE_MAX:
                _PROBE_CACHE.popitem(last=False)
    return res

