from unittest.mock import Mock

import pytest

from podcast_autopilot import qc


@pytest.mark.parametrize("measured,expected", [(-18.01, False), (-18, True), (-16, True), (-14, True), (-13.99, False)])
def test_loudness_tolerance_controls_compliance(tmp_path, monkeypatch, measured, expected):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"fixture")
    monkeypatch.setattr(qc, "measure_loudness", lambda *args: {
        "input_i": str(measured), "input_tp": "-2", "input_lra": "4", "input_thresh": "-26",
    })
    monkeypatch.setattr(qc, "resolve_ffmpeg_binaries", lambda *args: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr(qc, "inspect_pcm", lambda *args: {"full_scale_samples": 0})
    monkeypatch.setattr(qc.subprocess, "run", lambda *args, **kwargs: Mock(returncode=0, stderr=(
        "Overall\nDC offset: 0\nPeak level dB: -2\nRMS level dB: -20\nNumber of clipped samples: 0\n"
    )))
    report = qc.measure_qc(audio, target_loudness_lufs=-16)
    assert report.compliant is expected
    assert any("deviates" in warning for warning in report.warnings) is not expected


@pytest.mark.parametrize("kwargs", [
    {"target_loudness_lufs": float("nan")},
    {"max_true_peak_dbtp": float("inf")},
    {"silence_noise_db": float("-inf")},
    {"min_silence_sec": 0},
    {"min_silence_sec": -1},
    {"total_duration": -1},
    {"total_duration": float("nan")},
])
def test_invalid_settings_rejected_before_analysis(tmp_path, monkeypatch, kwargs):
    analyzer = Mock(side_effect=AssertionError("Analyzer must not run"))
    monkeypatch.setattr(qc, "measure_loudness", analyzer)
    with pytest.raises(ValueError):
        qc.measure_qc(tmp_path / "unused.wav", **kwargs)
    analyzer.assert_not_called()


@pytest.mark.parametrize("query", ["min_silence_sec=0", "min_silence_sec=-1", "target_loudness_lufs=nan", "max_true_peak_dbtp=inf"])
def test_bad_http_settings_are_client_errors(tmp_path, monkeypatch, query):
    from fastapi.testclient import TestClient
    from podcast_autopilot.server.app import create_app

    analyzer = Mock(side_effect=AssertionError("Analyzer must not run"))
    monkeypatch.setattr(qc, "measure_qc", analyzer)
    with TestClient(create_app(project_root=tmp_path)) as client:
        response = client.get("/api/episodes/demo/parts/voice/qc?" + query)
    assert response.status_code == 422, response.text
    analyzer.assert_not_called()
