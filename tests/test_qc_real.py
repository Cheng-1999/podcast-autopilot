import json
import math
import wave

import numpy as np
import pytest

from podcast_autopilot.qc import measure_qc, parse_astats_output


def test_silence_statistics_support_negative_infinity():
    stats = parse_astats_output("Overall\nDC offset: 0.000000\nPeak level dB: -inf\nRMS level dB: -inf\n")
    assert stats["peak_level_db"] == -math.inf
    assert stats["rms_level_db"] == -math.inf
    assert stats["clipped_samples"] is None


@pytest.mark.parametrize("silent", [True, False])
def test_actual_ffmpeg_qc_serializes_and_does_not_invent_clip_counts(tmp_path, silent):
    rate = 16000
    t = np.arange(rate * 4) / rate
    samples = np.zeros(t.shape) if silent else .1 * np.sin(2 * np.pi * 440 * t)
    audio = tmp_path / "fixture.wav"
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes((samples * 32767).astype("<i2").tobytes())
    report = measure_qc(audio)
    json.dumps(report.to_dict(), allow_nan=False)
    assert report.clipped_samples is None
    assert report.pcm["full_scale_samples"] == 0
    assert report.pcm["frames"] == rate * 4
    if silent:
        assert not report.compliant
        assert report.to_dict()["integrated_loudness_lufs"] is None
    else:
        assert report.peak_level_db == pytest.approx(-20, abs=.05)


def test_missing_statistics_do_not_become_zero():
    stats = parse_astats_output("unrelated output")
    assert math.isnan(stats["dc_offset"])
    assert math.isnan(stats["peak_level_db"])


def test_silent_audio_http_report_is_valid_json(tmp_path):
    from fastapi.testclient import TestClient
    from podcast_autopilot.server.app import create_app

    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text("title: Demo\nepisode: 1\nparts:\n  - voice.wav\n", encoding="utf-8")
    part = tmp_path / "out" / "demo" / "parts" / "voice"
    part.mkdir(parents=True)
    with wave.open(str(part / "voice.clean.wav"), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0" * (16000 * 4 * 4))
    with TestClient(create_app(project_root=tmp_path)) as client:
        response = client.get("/api/episodes/demo/parts/voice/qc")
    assert response.status_code == 200, response.text
    assert response.json()["compliant"] is False
    assert response.json()["clipped_samples"] is None
    assert response.json()["peak_level_db"] is None


def test_full_scale_stereo_risk_reaches_compliance_report(tmp_path):
    audio = tmp_path / "full-scale.wav"
    # Distinct channel behavior: saturated left, quiet right.
    values = np.zeros((64000, 2), dtype="<i2")
    values[::2, 0] = -32768
    values[1::2, 0] = 32767
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(values.tobytes())
    report = measure_qc(audio)
    assert report.compliant is False
    assert report.pcm["full_scale_samples"] == 64000
    assert [row["full_scale_samples"] for row in report.pcm["per_channel"]] == [64000, 0]
    assert any("Clipping risk" in warning for warning in report.warnings)
