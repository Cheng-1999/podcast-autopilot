"""D2: loudness presets, the EBU true-peak rule and dual-mono compensation.

One pair of numbers reaches every consumer -- `voice_chain`, `assemble`,
`plan.render`, the QC endpoint -- and a mono output is rendered 3 LU lower
because `ebur128` measures it as if it were dual-mono.
"""
from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from podcast_autopilot.assemble import EpisodeManifest, assemble_from_manifest
from podcast_autopilot.config import (
    DUAL_MONO_COMPENSATION_LU,
    LOUDNESS_PRESETS,
    AppConfig,
    LoudnessConfig,
    LoudnessConfigError,
    VoiceChainConfig,
    effective_loudness_target_i,
    load_config,
    part_loudness_targets,
    resolve_loudness_targets,
    true_peak_ceiling,
)
from podcast_autopilot.ffmpeg import measure_loudness, run_ffmpeg
from podcast_autopilot.pauses import build_pause_plan
from podcast_autopilot.server.app import create_app
from podcast_autopilot.voice_chain import clean_audio


def _profile(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "profile.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _speech_wav(path: Path, config: AppConfig, seconds: float = 12.0, channels: int = 1) -> None:
    """A mono/stereo tone bed with pauses, loud enough to measure reliably."""
    run_ffmpeg([
        "-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=44100:duration={seconds}",
        "-af", "volume='if(lt(mod(t,4),3),0.3,0.0005)':eval=frame",
        "-ac", str(channels), "-c:a", "pcm_f32le", str(path),
    ], config)


# --- the preset table -------------------------------------------------------


@pytest.mark.parametrize("preset,expected", [
    ("podcast", (-16.0, -1.5)),
    ("spotify", (-14.0, -1.0)),
    ("apple", (-16.0, -1.0)),
    ("youtube", (-14.0, -1.0)),
    ("ebu", (-23.0, -1.0)),
    ("custom", (-16.0, -1.5)),
])
def test_every_preset_resolves_to_its_documented_pair(preset, expected):
    assert resolve_loudness_targets(preset) == expected


def test_preset_fills_targets_for_every_consumer(tmp_path: Path):
    config = load_config(_profile(tmp_path, "name: spotify\nloudness:\n  preset: spotify\n"))
    assert (config.loudness_target_i, config.loudness_target_tp) == (-14.0, -1.0)
    assert (config.voice_chain.loudness_target_i, config.voice_chain.loudness_target_tp) == (-14.0, -1.0)
    assert config.loudness.preset == "spotify"


def test_explicit_targets_override_the_preset(tmp_path: Path):
    config = load_config(_profile(
        tmp_path, "name: x\nloudness:\n  preset: spotify\nloudness_target_i: -18\nloudness_target_tp: -3\n"))
    assert (config.loudness_target_i, config.loudness_target_tp) == (-18.0, -3.0)
    assert (config.voice_chain.loudness_target_i, config.voice_chain.loudness_target_tp) == (-18.0, -3.0)


def test_unknown_preset_is_refused(tmp_path: Path):
    with pytest.raises(LoudnessConfigError, match="loudness.preset must be one of"):
        load_config(_profile(tmp_path, "name: x\nloudness:\n  preset: vinyl\n"))


def test_presets_endpoint_serves_the_table():
    with TestClient(create_app(project_root=Path.cwd())) as browser:
        payload = browser.get("/api/loudness/presets").json()
    assert payload["dual_mono_compensation_lu"] == DUAL_MONO_COMPENSATION_LU
    rows = {row["name"]: row for row in payload["presets"]}
    assert set(rows) == set(LOUDNESS_PRESETS)
    assert (rows["ebu"]["i"], rows["ebu"]["tp"]) == (-23.0, -1.0)
    assert all(row["note"] for row in payload["presets"])


# --- the EBU R128 s1 true-peak rule -----------------------------------------


@pytest.mark.parametrize("target_i,ceiling", [
    (-14.0, -1.0), (-16.0, -1.0), (-22.9, -1.0),
    (-23.0, None), (-23.5, None),
    (-24.0, -2.0), (-27.0, -2.0),
])
def test_true_peak_ceiling_follows_the_rule(target_i, ceiling):
    assert true_peak_ceiling(target_i) == ceiling


def test_rule_tightens_a_preset_ceiling_but_never_loosens_it(tmp_path: Path):
    # A -30 LUFS integrated target pulls the preset's -1.5 dBTP down to -2.
    config = load_config(_profile(tmp_path, "name: x\nloudness_target_i: -30\n"))
    assert (config.loudness_target_i, config.loudness_target_tp) == (-30.0, -2.0)
    # ...and a stricter explicit ceiling is left exactly where the profile put it.
    stricter = load_config(_profile(tmp_path, "name: x\nloudness_target_i: -30\nloudness_target_tp: -6\n"))
    assert stricter.loudness_target_tp == -6.0


def test_explicit_ceiling_above_the_rule_is_refused_by_name(tmp_path: Path):
    with pytest.raises(LoudnessConfigError) as failure:
        load_config(_profile(tmp_path, "name: x\nloudness_target_i: -16\nloudness_target_tp: -0.2\n"))
    message = str(failure.value)
    assert "EBU R128 s1 true-peak rule" in message
    assert "-1 dBTP ceiling" in message


# --- dual-mono compensation -------------------------------------------------


@pytest.mark.parametrize("channels,compensation,expected,flagged", [
    (1, True, -19.0, True),
    (1, False, -16.0, False),
    (2, True, -16.0, False),
    (None, True, -16.0, False),
])
def test_only_a_mono_output_is_compensated(channels, compensation, expected, flagged):
    assert effective_loudness_target_i(-16.0, channels=channels,
                                       dual_mono_compensation=compensation) == (expected, flagged)


@pytest.mark.parametrize("compensation,expected", [(True, -19.0), (False, -16.0)])
def test_mono_part_is_cleaned_to_the_compensated_target(tmp_path: Path, compensation, expected):
    config = AppConfig(voice_chain=VoiceChainConfig(denoise_engine="off"),
                       loudness=LoudnessConfig(dual_mono_compensation=compensation))
    source = tmp_path / "mono.wav"
    _speech_wav(source, config)
    output, receipt_path = clean_audio(source, tmp_path / "out", config)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["loudness"] == {
        "preset": "podcast", "target_i": -16.0, "target_i_effective": expected,
        "target_tp": -1.5, "dual_mono_compensated": compensation,
    }
    assert abs(float(measure_loudness(output, config)["input_i"]) - expected) <= 1.0


def test_stereo_part_keeps_the_uncompensated_target(tmp_path: Path):
    config = AppConfig(voice_chain=VoiceChainConfig(denoise_engine="off"))
    source = tmp_path / "stereo.wav"
    _speech_wav(source, config, channels=2)
    _output, receipt_path = clean_audio(source, tmp_path / "out", config)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["loudness"]["dual_mono_compensated"] is False
    assert receipt["loudness"]["target_i_effective"] == -16.0


def test_assemble_receipt_records_the_preset_and_compensation(tmp_path: Path):
    config = load_config(_profile(
        tmp_path,
        "name: ebu\nloudness:\n  preset: ebu\n  dual_mono_compensation: true\n"))
    part = tmp_path / "part1.wav"
    _speech_wav(part, config, seconds=6.0)
    manifest = EpisodeManifest(title="Preset", episode=9, parts=[str(part)])
    result = assemble_from_manifest(manifest, tmp_path, tmp_path / "out", config)
    receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
    assert receipt["loudness"]["preset"] == "ebu"
    assert receipt["loudness"]["target_i"] == -23.0
    assert receipt["loudness"]["target_i_effective"] == -26.0
    assert receipt["loudness"]["dual_mono_compensated"] is True
    assert abs(receipt["loudness"]["input_i"] - (-26.0)) <= 1.5, receipt["loudness"]


def test_plan_render_carries_the_effective_targets(tmp_path: Path):
    config = load_config(_profile(
        tmp_path,
        "name: spotify\nloudness:\n  preset: spotify\n  dual_mono_compensation: true\n"))
    source = tmp_path / "planned.wav"
    _speech_wav(source, config, seconds=8.0)
    plan = build_pause_plan(source, config)
    # Mono source, compensation opted into: -14 preset becomes -17 effective.
    assert plan.render.loudness_target_i == -17.0
    assert plan.render.loudness_target_tp == -1.0


def test_plan_render_keeps_the_nominal_target_by_default(tmp_path: Path):
    """Compensation is opt-in: an unconfigured profile renders mono to -14, not -17."""
    config = load_config(_profile(tmp_path, "name: spotify\nloudness:\n  preset: spotify\n"))
    source = tmp_path / "planned.wav"
    _speech_wav(source, config, seconds=8.0)
    plan = build_pause_plan(source, config)
    assert plan.render.loudness_target_i == -14.0
    assert plan.render.loudness_target_tp == -1.0


# --- the QC endpoint --------------------------------------------------------


def _qc_project(tmp_path: Path, profile_name: str, profile_body: str) -> Path:
    """A project whose single part carries a real mono WAV, a plan and a profile."""
    config = AppConfig()
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text(
        "title: Demo\nepisode: 1\nparts:\n  - voice.wav\n", encoding="utf-8")
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / f"{profile_name}.yaml").write_text(profile_body, encoding="utf-8")
    part = tmp_path / "out" / "demo" / "parts" / "voice"
    part.mkdir(parents=True)
    _speech_wav(part / "voice.clean.wav", config, seconds=5.0)
    (part / "plan.json").write_text(json.dumps({
        "schema": "podcast-autopilot.edit-plan/v1", "created": "2026-09-12T00:00:00+00:00",
        "source": {"path": "voice.clean.wav", "sha256": "0" * 64, "duration": 5.0,
                   "sr": 44100, "channels": 1},
        "profile": {"name": profile_name, "max_removed_fraction": 0.25},
        "items": [{"id": "keep-0001", "kind": "keep", "start": 0.0, "end": 5.0, "reason": "identity",
                   "enabled": True}],
    }), encoding="utf-8")
    return tmp_path


@pytest.fixture
def qc_project(tmp_path: Path):
    root = _qc_project(
        tmp_path, "spotify",
        "name: spotify\nloudness:\n  preset: spotify\n  dual_mono_compensation: true\n")
    with TestClient(create_app(project_root=root)) as browser:
        yield browser


def test_qc_targets_come_from_the_profile_preset_and_are_compensated(qc_project):
    payload = qc_project.get("/api/episodes/demo/parts/voice/qc").json()
    assert payload["loudness_preset"] == "spotify"
    assert payload["target_loudness_lufs"] == -17.0
    assert payload["max_true_peak_dbtp"] == -1.0
    assert payload["dual_mono_compensated"] is True


def test_qc_targets_are_uncompensated_by_default(tmp_path: Path):
    """Compensation is opt-in, so a mono part is measured as the mono file it is.

    Spotify and Apple measure the delivered file; compensating by default
    re-targeted every existing -16 LUFS mono export to -19 and reported it
    non-compliant with nothing having changed (2026-09-12).
    """
    root = _qc_project(tmp_path, "podcast", "name: podcast\nloudness:\n  preset: podcast\n")
    with TestClient(create_app(project_root=root)) as browser:
        payload = browser.get("/api/episodes/demo/parts/voice/qc").json()
    assert payload["loudness_preset"] == "podcast"
    assert payload["target_loudness_lufs"] == -16.0
    assert payload["max_true_peak_dbtp"] == -1.5
    assert payload["dual_mono_compensated"] is False


def test_qc_query_parameters_still_win(qc_project):
    payload = qc_project.get(
        "/api/episodes/demo/parts/voice/qc?target_loudness_lufs=-23&max_true_peak_dbtp=-2").json()
    assert payload["target_loudness_lufs"] == -23.0
    assert payload["max_true_peak_dbtp"] == -2.0
    assert payload["dual_mono_compensated"] is False


def test_profile_example_documents_the_loudness_block():
    example = Path("profiles/default.example.yaml").read_text(encoding="utf-8")
    assert "loudness:" in example
    assert "dual_mono_compensation: false" in example, "compensation is opt-in"
    assert yaml.safe_load(example) is not None


def test_wave_fixture_is_mono(tmp_path: Path):
    """Guards the fixtures above: a stereo fixture would silently skip the rule."""
    path = tmp_path / "probe.wav"
    _speech_wav(path, AppConfig(), seconds=1.0)
    run_ffmpeg(["-i", str(path), "-ac", "1", "-c:a", "pcm_s16le", str(tmp_path / "mono.wav")], AppConfig())
    with wave.open(str(tmp_path / "mono.wav"), "rb") as handle:
        assert handle.getnchannels() == 1


# --- a voice chain pointed away from the episode master ---------------------
#
# `voice_chain.loudness_target_i/_tp` is the pair `clean` renders a *part* to,
# and a profile may point it away from the episode master's. Every part-level
# reader has to quote that pair; reading the top-level one instead reported each
# part off-target by exactly the size of the override (review 2026-09-12, 中-1).

_CHAIN_PROFILE = ("name: chain\nloudness:\n  preset: spotify\n  dual_mono_compensation: true\n"
                  "voice_chain:\n  loudness_target_i: -23\n  loudness_target_tp: -1.0\n")


def test_a_voice_chain_override_is_the_pair_every_part_level_reader_quotes(tmp_path: Path):
    config = load_config(_profile(tmp_path, _CHAIN_PROFILE))
    # The episode master keeps the preset; the chain -- and so every part -- does not.
    assert (config.loudness_target_i, config.loudness_target_tp) == (-14.0, -1.0)
    assert part_loudness_targets(config) == (-23.0, -1.0)


def test_plan_render_follows_the_voice_chain_the_part_was_cleaned_with(tmp_path: Path):
    config = load_config(_profile(tmp_path, _CHAIN_PROFILE))
    source = tmp_path / "chained.wav"
    _speech_wav(source, config, seconds=6.0)
    plan = build_pause_plan(source, config)
    # Mono source, compensation opted into: the chain's -23 becomes -26 effective. The
    # top-level pair (-14, -17 compensated) must not appear anywhere.
    assert plan.render.loudness_target_i == -26.0
    assert plan.render.loudness_target_tp == -1.0


def test_qc_targets_follow_the_voice_chain_override(tmp_path: Path):
    root = _qc_project(tmp_path, "chain", _CHAIN_PROFILE)
    with TestClient(create_app(project_root=root)) as browser:
        payload = browser.get("/api/episodes/demo/parts/voice/qc").json()
    assert payload["target_loudness_lufs"] == -26.0
    assert payload["max_true_peak_dbtp"] == -1.0
    assert payload["dual_mono_compensated"] is True


def test_the_true_peak_refusal_names_the_block_the_ceiling_came_from(tmp_path: Path):
    """低-6: a ceiling refused because of the voice chain must say so."""
    with pytest.raises(LoudnessConfigError) as failure:
        load_config(_profile(tmp_path, "name: x\nvoice_chain:\n  loudness_target_tp: -0.2\n"))
    assert "voice_chain.loudness_target_tp" in str(failure.value)
