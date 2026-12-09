"""Bounded-memory integer PCM WAV integrity and full-scale-risk measurement."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


def inspect_pcm(path: Path, *, block_frames: int = 65536) -> dict:
    if not 1 <= block_frames <= 1048576:
        raise ValueError("block_frames must be between 1 and 1048576")
    with wave.open(str(path), "rb") as audio:
        channels, width, rate, declared = audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()
        if width not in (1, 2, 3, 4) or channels < 1 or channels > 64 or rate <= 0:
            raise ValueError("Unsupported PCM format")
        counts = np.zeros(channels, dtype=np.int64)
        sums = np.zeros(channels, dtype=np.float64)
        peaks = np.zeros(channels, dtype=np.float64)
        frames = 0
        scale = 2 ** (8 * width - 1)
        while raw := audio.readframes(block_frames):
            if len(raw) % (channels * width):
                raise ValueError("Truncated PCM frame")
            if width == 1:
                values = np.frombuffer(raw, dtype=np.uint8).astype(np.int64) - 128
            elif width == 3:
                octets = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int64)
                values = octets[:, 0] | (octets[:, 1] << 8) | (octets[:, 2] << 16)
                values = (values ^ 0x800000) - 0x800000
            else:
                values = np.frombuffer(raw, dtype=f"<i{width}").astype(np.int64)
            values = values.reshape(-1, channels)
            frames += len(values)
            counts += ((values == -scale) | (values == scale - 1)).sum(axis=0)
            normalized = values / scale
            sums += normalized.sum(axis=0)
            peaks = np.maximum(peaks, np.abs(normalized).max(axis=0))
        if frames != declared:
            raise ValueError("PCM frame count differs from WAV header; file may be truncated")
        if frames == 0:
            raise ValueError("PCM audio contains no frames")
        return {
            "sample_rate": rate, "channels": channels, "sample_width_bits": width * 8,
            "frames": frames, "duration_seconds": frames / rate,
            "full_scale_samples": int(counts.sum()),
            "per_channel": [{"channel": i + 1, "full_scale_samples": int(counts[i]),
                             "sample_peak": float(peaks[i]), "dc_offset": float(sums[i] / frames)}
                            for i in range(channels)],
            "method": "integer-pcm-endpoint-count/v1",
        }
