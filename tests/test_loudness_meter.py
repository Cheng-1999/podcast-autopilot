"""D4: the loudness meter -- one ebur128 pass, parsed, bounded and cached."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from podcast_autopilot import loudness as loudness_mod
from podcast_autopilot.config import AppConfig
from podcast_autopilot.ffmpeg import FFmpegError, measure_loudness, run_ffmpeg
from podcast_autopilot.loudness import MAX_POINTS, measure_loudness_series, parse_ebur128
from podcast_autopilot.server.app import create_app

FRAME = ("[Parsed_ebur128_0 @ 0000] t: {t:.6f}   TARGET:-23 LUFS    M: {m}  S:{s}     "
         "I: {i} LUFS       LRA:   0.0 LU  FTPK: {p} dBFS  TPK: {p} dBFS")
SUMMARY = """[Parsed_ebur128_0 @ 0000] Summary:

  Integrated loudness:
    I:         -18.3 LUFS
    Threshold: -28.3 LUFS

  Loudness range:
    LRA:         4.5 LU
    Threshold: -38.3 LUFS
    LRA low:   -21.0 LUFS
    LRA high:  -16.5 LUFS

  True peak:
    Peak:       -1.7 dBFS
"""


def _stderr(count: int) -> str:
    lines = [FRAME.format(t=(index + 1) / 10.0, m=f"{-30 + index * 0.01:.1f}",
                          s=f"{-31 + index * 0.01:.1f}", i="-18.3", p=f"{-2 - (index % 3):.1f}")
             for index in range(count)]
    return "\n".join(lines) + "\n" + SUMMARY


def _tone(path: Path, seconds: float = 10.0) -> None:
    run_ffmpeg([
        "-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=44100:duration={seconds}",
        "-af", "volume=0.35", "-ac", "1", "-c:a", "pcm_s16le", str(path),
    ], AppConfig())


# --- the parser -------------------------------------------------------------


def test_parser_reads_every_field_of_a_frame_line():
    series = parse_ebur128(_stderr(3))
    assert series.frames == 3
    assert series.points[0] == {"t": 0.1, "m": -30.0, "s": -31.0, "i": -18.3, "tp": -2.0}
    assert series.integrated_lufs == -18.3
    assert series.loudness_range_lu == 4.5
    assert series.true_peak_dbtp == -1.7
    assert series.target_lufs == -23.0
    assert series.duration_s == 0.3


def test_a_long_part_is_downsampled_to_the_point_limit():
    series = parse_ebur128(_stderr(40000))
    assert series.frames == 40000
    assert len(series.points) == MAX_POINTS
    assert series.points[0]["t"] < series.points[-1]["t"]
    # Buckets keep their loudest sample: an overshoot must survive downsampling.
    assert max(point["tp"] for point in series.points) == -2.0
    assert series.to_dict()["point_count"] == MAX_POINTS


def test_missing_summary_leaves_the_final_numbers_unknown():
    series = parse_ebur128("\n".join(_stderr(2).splitlines()[:2]))
    assert series.points
    assert series.to_dict()["integrated"] is None
    assert series.to_dict()["true_peak"] is None


def test_measurement_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(loudness_mod.subprocess, "run",
                        lambda *args, **kwargs: Mock(returncode=1, stderr="no such file"))
    with pytest.raises(FFmpegError, match="ebur128 measurement failed"):
        measure_loudness_series(tmp_path / "missing.wav")


def test_output_without_frames_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(loudness_mod.subprocess, "run",
                        lambda *args, **kwargs: Mock(returncode=0, stderr=SUMMARY))
    with pytest.raises(FFmpegError, match="produced no measurements"):
        measure_loudness_series(tmp_path / "silent.wav")


# --- the real measurement ---------------------------------------------------


def test_ten_second_file_agrees_with_measure_loudness(tmp_path):
    audio = tmp_path / "tone.wav"
    _tone(audio)
    series = measure_loudness_series(audio, AppConfig())
    assert 0 < len(series.points) <= MAX_POINTS
    assert series.duration_s == pytest.approx(10.0, abs=0.2)
    reference = float(measure_loudness(audio, AppConfig())["input_i"])
    assert abs(series.integrated_lufs - reference) <= 0.5, (series.integrated_lufs, reference)
    assert series.true_peak_dbtp < 0


# --- the endpoint -----------------------------------------------------------


@pytest.fixture
def project(tmp_path):
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text("title: Demo\nepisode: 1\nparts:\n  - voice.wav\n", encoding="utf-8")
    part = tmp_path / "out" / "demo" / "parts" / "voice"
    part.mkdir(parents=True)
    _tone(part / "voice.clean.wav", seconds=4.0)
    with TestClient(create_app(project_root=tmp_path)) as browser:
        yield browser, part


def test_endpoint_measures_once_and_serves_the_cache(project, monkeypatch):
    browser, part = project
    calls: list[Path] = []
    original = loudness_mod.measure_loudness_series

    def counting(path, config=None, **kwargs):
        calls.append(Path(path))
        return original(path, config, **kwargs)

    monkeypatch.setattr(loudness_mod, "measure_loudness_series", counting)
    first = browser.get("/api/episodes/demo/parts/voice/loudness")
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["variant"] == "source" and payload["filename"] == "voice.clean.wav"
    assert 0 < payload["point_count"] <= MAX_POINTS
    assert payload["integrated"] is not None
    assert payload["lra"] is not None and payload["true_peak"] is not None
    assert payload["target_i"] == -16.0  # mono, but compensation is opt-in
    assert payload["target_tp"] == -1.5 and payload["dual_mono_compensated"] is False
    assert all(isinstance(point[key], (int, float))
               for point in payload["points"] for key in ("t", "m", "s", "i", "tp"))
    assert (part / "loudness-source.json").is_file()

    second = browser.get("/api/episodes/demo/parts/voice/loudness")
    assert second.json() == payload
    assert len(calls) == 1


def test_cache_is_invalidated_by_a_new_render(project, monkeypatch):
    browser, part = project
    calls: list[Path] = []
    original = loudness_mod.measure_loudness_series
    monkeypatch.setattr(loudness_mod, "measure_loudness_series",
                        lambda path, config=None, **kwargs: (calls.append(Path(path))
                                                             or original(path, config, **kwargs)))
    first = browser.get("/api/episodes/demo/parts/voice/loudness").json()
    _tone(part / "voice.clean.wav", seconds=6.0)
    second = browser.get("/api/episodes/demo/parts/voice/loudness").json()
    assert len(calls) == 2
    assert second["sha256"] != first["sha256"]
    assert second["duration_s"] > first["duration_s"]
    cached = json.loads((part / "loudness-source.json").read_text(encoding="utf-8"))
    assert cached["sha256"] == second["sha256"]


def test_missing_export_and_bad_variant_are_refused(project):
    browser, part = project
    assert browser.get("/api/episodes/demo/parts/voice/loudness?variant=edited").status_code == 404
    assert browser.get("/api/episodes/demo/parts/voice/loudness?variant=nonsense").status_code == 422
    _tone(part / "voice.edited.wav", seconds=2.0)
    edited = browser.get("/api/episodes/demo/parts/voice/loudness?variant=edited")
    assert edited.status_code == 200
    assert edited.json()["filename"] == "voice.edited.wav"
    assert (part / "loudness-edited.json").is_file()


def test_symlinked_part_audio_is_refused(project, tmp_path):
    browser, part = project
    outside = tmp_path / "outside.wav"
    _tone(outside, seconds=2.0)
    link = part / "voice.edited.wav"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("this platform/user cannot create symlinks")
    response = browser.get("/api/episodes/demo/parts/voice/loudness?variant=edited")
    assert response.status_code == 400
    assert "symbolic link" in response.json()["detail"]


# --- the target line is the profile's, not the file's (review 低-4, 低-7) ----


def test_a_frame_with_nothing_to_measure_reports_each_column_in_its_own_unit():
    series = parse_ebur128(FRAME.format(t=0.1, m="-inf", s="-inf", i="-inf", p="-inf")
                           + "\n" + SUMMARY)
    point = series.points[0]
    assert point["m"] == point["s"] == point["i"] == loudness_mod.SILENCE_FLOOR_LUFS
    # The peak column is dBFS: it carries the dBFS floor, not a LUFS constant.
    assert point["tp"] == loudness_mod.SILENCE_FLOOR_DBFS


def test_a_profile_change_moves_the_target_line_without_remeasuring(tmp_path, monkeypatch):
    """The measurement is keyed by the file's sha; the target line is not.

    Editing the part's profile changes `target_i`/`target_tp` with no new
    audio, so a cache hit has to re-resolve them instead of replaying the
    numbers the first request happened to embed.
    """
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text("title: Demo\nepisode: 1\nparts:\n  - voice.wav\n",
                                        encoding="utf-8")
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    profile = profiles / "demo.yaml"
    profile.write_text(
        "name: demo\nloudness:\n  preset: podcast\n  dual_mono_compensation: true\n",
        encoding="utf-8")
    part = tmp_path / "out" / "demo" / "parts" / "voice"
    part.mkdir(parents=True)
    _tone(part / "voice.clean.wav", seconds=4.0)
    (part / "plan.json").write_text(json.dumps({
        "schema": "podcast-autopilot.edit-plan/v1", "created": "2026-09-12T00:00:00+00:00",
        "source": {"path": "voice.clean.wav", "sha256": "0" * 64, "duration": 4.0,
                   "sr": 44100, "channels": 1},
        "profile": {"name": "demo", "max_removed_fraction": 0.25},
        "items": [{"id": "keep-0001", "kind": "keep", "start": 0.0, "end": 4.0,
                   "reason": "identity", "enabled": True}],
    }), encoding="utf-8")

    calls: list[Path] = []
    original = loudness_mod.measure_loudness_series
    monkeypatch.setattr(loudness_mod, "measure_loudness_series",
                        lambda path, config=None, **kwargs: (calls.append(Path(path))
                                                             or original(path, config, **kwargs)))
    with TestClient(create_app(project_root=tmp_path)) as browser:
        first = browser.get("/api/episodes/demo/parts/voice/loudness").json()
        assert (first["loudness_preset"], first["target_i"], first["target_tp"]) == \
            ("podcast", -19.0, -1.5)
        profile.write_text(
            "name: demo\nloudness:\n  preset: spotify\n  dual_mono_compensation: true\n",
            encoding="utf-8")
        second = browser.get("/api/episodes/demo/parts/voice/loudness").json()

    assert len(calls) == 1, "the audio did not change; it must not be measured twice"
    assert (second["loudness_preset"], second["target_i"], second["target_tp"]) == \
        ("spotify", -17.0, -1.0)
    assert second["points"] == first["points"] and second["sha256"] == first["sha256"]
