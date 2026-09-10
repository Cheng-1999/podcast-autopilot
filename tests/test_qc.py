from __future__ import annotations

import math
import wave
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from podcast_autopilot import qc as qc_mod
from podcast_autopilot.config import FFmpegNotFoundError, resolve_ffmpeg_binaries
from podcast_autopilot.ffmpeg import generate_synthetic_audio
from podcast_autopilot.server.app import create_app


SAMPLE_ASTATS_OVERALL = """
[Parsed_astats_0 @ 000001] Channel: 1
[Parsed_astats_0 @ 000001] DC offset: 0.000120
[Parsed_astats_0 @ 000001] Min level: -0.707107
[Parsed_astats_0 @ 000001] Max level: 0.707107
[Parsed_astats_0 @ 000001] Peak level dB: -3.010300
[Parsed_astats_0 @ 000001] RMS level dB: -6.020600
[Parsed_astats_0 @ 000001] Number of clipped samples: 1
[Parsed_astats_0 @ 000001] Channel: 2
[Parsed_astats_0 @ 000001] DC offset: -0.000250
[Parsed_astats_0 @ 000001] Min level: -0.800000
[Parsed_astats_0 @ 000001] Max level: 0.800000
[Parsed_astats_0 @ 000001] Peak level dB: -1.938200
[Parsed_astats_0 @ 000001] RMS level dB: -5.500000
[Parsed_astats_0 @ 000001] Number of clipped samples: 2
[Parsed_astats_0 @ 000001] Overall
[Parsed_astats_0 @ 000001] DC offset: -0.000250
[Parsed_astats_0 @ 000001] Min level: -0.800000
[Parsed_astats_0 @ 000001] Max level: 0.800000
[Parsed_astats_0 @ 000001] Peak level dB: -1.938200
[Parsed_astats_0 @ 000001] RMS level dB: -5.750000
[Parsed_astats_0 @ 000001] Flat factor: 0.000000
[Parsed_astats_0 @ 000001] Peak count: 4
[Parsed_astats_0 @ 000001] Bit depth: 32/32
[Parsed_astats_0 @ 000001] Number of clipped samples: 3
"""

SAMPLE_ASTATS_MONO = """
[Parsed_astats_0 @ 000001] Channel: 1
[Parsed_astats_0 @ 000001] DC offset: 0.000045
[Parsed_astats_0 @ 000001] Min level: -0.500000
[Parsed_astats_0 @ 000001] Max level: 0.500000
[Parsed_astats_0 @ 000001] Peak level dB: -6.020600
[Parsed_astats_0 @ 000001] RMS level dB: -9.030900
[Parsed_astats_0 @ 000001] Number of clipped samples: 0
"""

SAMPLE_SILENCE = """
[silencedetect @ 000001] silence_start: 2.5
[silencedetect @ 000001] silence_end: 6.8 | silence_duration: 4.3
[silencedetect @ 000001] silence_start: 12.0
[silencedetect @ 000001] silence_end: 13.5 | silence_duration: 1.5
[silencedetect @ 000001] silence_start: 18.0
"""


def test_parse_astats_output_multi_channel():
    stats = qc_mod.parse_astats_output(SAMPLE_ASTATS_OVERALL)
    assert stats["dc_offset"] == -0.00025
    assert stats["clipped_samples"] == 3
    assert abs(stats["peak_level_db"] - (-1.9382)) < 1e-4
    assert abs(stats["rms_level_db"] - (-5.75)) < 1e-4


def test_parse_astats_output_single_channel():
    stats = qc_mod.parse_astats_output(SAMPLE_ASTATS_MONO)
    assert abs(stats["dc_offset"] - 0.000045) < 1e-6
    assert stats["clipped_samples"] == 0
    assert abs(stats["peak_level_db"] - (-6.0206)) < 1e-4
    assert abs(stats["rms_level_db"] - (-9.0309)) < 1e-4


def test_parse_silence_output():
    # Only spans >= min_silence_sec (default 3.0s) should be returned
    spans = qc_mod.parse_silence_output(SAMPLE_SILENCE, total_duration=22.0, min_silence_sec=3.0)
    assert len(spans) == 2
    assert spans[0].start == 2.5
    assert spans[0].end == 6.8
    assert abs(spans[0].duration - 4.3) < 1e-3

    # Trailing silence at 18.0 to 22.0 is 4.0s >= 3.0s
    assert spans[1].start == 18.0
    assert spans[1].end == 22.0
    assert abs(spans[1].duration - 4.0) < 1e-3


def test_compliance_evaluation_clean():
    report = qc_mod.AudioQCReport(
        integrated_loudness_lufs=-16.1,
        true_peak_dbtp=-1.5,
        loudness_range_lu=5.0,
        threshold_lufs=-26.0,
        peak_level_db=-1.5,
        rms_level_db=-16.5,
        clipped_samples=0,
        dc_offset=0.00001,
        silence_spans=[],
        target_loudness_lufs=-16.0,
        max_true_peak_dbtp=-1.0,
        compliant=True,
        warnings=[],
    )
    d = report.to_dict()
    assert d["compliant"] is True
    assert len(d["warnings"]) == 0
    assert d["clipped_samples"] == 0


def test_measure_qc_with_mocked_ffmpeg(tmp_path: Path):
    audio_file = tmp_path / "test.wav"
    audio_file.write_bytes(b"RIFF" + b"\x00" * 40)

    fake_loudness = {
        "input_i": "-16.2",
        "input_tp": "-0.8",  # Exceeds -1.0 dBTP limit!
        "input_lra": "6.0",
        "input_thresh": "-26.5",
    }
    fake_completed = mock.Mock(
        returncode=0,
        stdout="",
        stderr=SAMPLE_ASTATS_OVERALL + SAMPLE_SILENCE,
    )

    with mock.patch("podcast_autopilot.qc.measure_loudness", return_value=fake_loudness),          mock.patch("podcast_autopilot.qc.resolve_ffmpeg_binaries", return_value=(Path("ffmpeg"), Path("ffprobe"))),          mock.patch("podcast_autopilot.qc.subprocess.run", return_value=fake_completed):
        report = qc_mod.measure_qc(audio_file, target_loudness_lufs=-16.0, max_true_peak_dbtp=-1.0)

    assert report.compliant is False
    assert any("True Peak" in w for w in report.warnings)
    assert any("clipping" in w.lower() for w in report.warnings)
    assert any("silence" in w.lower() for w in report.warnings)
    assert report.clipped_samples == 3
    assert len(report.silence_spans) >= 1


def test_qc_endpoint_integration(tmp_path: Path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    episodes_dir = project_root / "episodes"
    episodes_dir.mkdir(parents=True)
    out_dir = project_root / "out" / "ep1" / "parts" / "part1"
    out_dir.mkdir(parents=True)

    # Prepare manifest and part audio
    manifest_yaml = """
title: Test Episode
episode: 1
parts:
  - part1.wav
"""
    (episodes_dir / "ep1.yaml").write_text(manifest_yaml, encoding="utf-8")
    clean_wav = out_dir / "part1.clean.wav"
    with wave.open(str(clean_wav), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0\0" * 16000)

    app = create_app(project_root=project_root)
    client = TestClient(app)

    fake_loudness = {"input_i": "-16.0", "input_tp": "-1.5", "input_lra": "4.5", "input_thresh": "-26.0"}
    fake_completed = mock.Mock(returncode=0, stdout="", stderr=SAMPLE_ASTATS_MONO)

    with mock.patch("podcast_autopilot.qc.measure_loudness", return_value=fake_loudness),          mock.patch("podcast_autopilot.qc.resolve_ffmpeg_binaries", return_value=(Path("ffmpeg"), Path("ffprobe"))),          mock.patch("podcast_autopilot.qc.subprocess.run", return_value=fake_completed):
        res = client.get("/api/episodes/ep1/parts/part1/qc")

    assert res.status_code == 200
    data = res.json()
    assert data["integrated_loudness_lufs"] == -16.0
    assert data["true_peak_dbtp"] == -1.5
    assert data["compliant"] is True
    assert data["clipped_samples"] == 0

    # 404 on missing part
    res_404 = client.get("/api/episodes/ep1/parts/nonexistent/qc")
    assert res_404.status_code == 404
