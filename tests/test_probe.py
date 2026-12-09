"""probe_audio must emit the contract field names: codec, sr, channels, sample_fmt, duration + loudness."""
from __future__ import annotations

from pathlib import Path
from unittest import mock

from podcast_autopilot import probe as probe_mod

PROBE_KEYS = {"codec", "sr", "channels", "sample_fmt", "duration", "input_i", "input_tp", "input_lra", "input_thresh"}


def test_probe_uses_contract_field_names() -> None:
    fake_ffprobe = {
        "streams": [{"codec_type": "audio", "codec_name": "pcm_f32le", "sample_rate": "44100", "channels": 1, "sample_fmt": "flt"}],
        "format": {"duration": "1200.5"},
    }
    fake_loudness = {"input_i": "-23.1", "input_tp": "-3.2", "input_lra": "7.5", "input_thresh": "-33.4"}
    with mock.patch.object(probe_mod, "run_ffprobe_json", return_value=fake_ffprobe), mock.patch.object(
        probe_mod, "measure_loudness", return_value=fake_loudness
    ):
        info = probe_mod.probe_audio(Path("fake.wav"))

    assert PROBE_KEYS <= set(info)
    assert "codec_name" not in info and "sample_rate" not in info
    assert info["codec"] == "pcm_f32le"
    assert info["sr"] == 44100
    assert info["channels"] == 1
    assert info["sample_fmt"] == "flt"
    assert info["duration"] == 1200.5
    assert info["input_i"] == -23.1


def test_probe_audio_format_skips_loudness_measurement() -> None:
    fake_ffprobe = {
        "streams": [{"codec_type": "audio", "codec_name": "pcm_f32le", "sample_rate": "44100", "channels": 2, "sample_fmt": "flt"}],
        "format": {"duration": "600.0"},
    }
    with mock.patch.object(probe_mod, "run_ffprobe_json", return_value=fake_ffprobe), mock.patch.object(
        probe_mod, "measure_loudness"
    ) as mock_loudness:
        info = probe_mod.probe_audio_format(Path("fast.wav"))
        mock_loudness.assert_not_called()

    assert info["codec"] == "pcm_f32le"
    assert info["sr"] == 44100
    assert info["channels"] == 2
    assert info["duration"] == 600.0
    assert "input_i" not in info


# --- D5: probe results are memoized per (path, size, mtime) -----------------

FAKE_FFPROBE = {
    "streams": [{"codec_type": "audio", "codec_name": "pcm_s16le", "sample_rate": "16000",
                 "channels": 1, "sample_fmt": "s16"}],
    "format": {"duration": "12.0"},
}
FAKE_LOUDNESS = {"input_i": "-19.0", "input_tp": "-2.0", "input_lra": "5.0", "input_thresh": "-29.0"}


def test_probe_audio_measures_a_file_once_per_process(tmp_path, monkeypatch) -> None:
    probe_mod.clear_probe_cache()
    audio = tmp_path / "part.wav"
    audio.write_bytes(b"a" * 1024)
    measurements: list[Path] = []
    monkeypatch.setattr(probe_mod, "run_ffprobe_json", lambda *args, **kwargs: FAKE_FFPROBE)
    monkeypatch.setattr(probe_mod, "measure_loudness",
                        lambda path, *args, **kwargs: measurements.append(path) or FAKE_LOUDNESS)

    first = probe_mod.probe_audio(audio)
    second = probe_mod.probe_audio(audio)

    assert first == second
    assert len(measurements) == 1

    # A caller that adds a key to its own result must not poison the next one.
    second["input_i"] = 0.0
    assert probe_mod.probe_audio(audio)["input_i"] == -19.0
    assert len(measurements) == 1


def test_probe_audio_measures_again_when_the_file_changes(tmp_path, monkeypatch) -> None:
    probe_mod.clear_probe_cache()
    audio = tmp_path / "part.wav"
    audio.write_bytes(b"a" * 1024)
    measurements: list[Path] = []
    monkeypatch.setattr(probe_mod, "run_ffprobe_json", lambda *args, **kwargs: FAKE_FFPROBE)
    monkeypatch.setattr(probe_mod, "measure_loudness",
                        lambda path, *args, **kwargs: measurements.append(path) or FAKE_LOUDNESS)

    probe_mod.probe_audio(audio)
    audio.write_bytes(b"b" * 4096)  # a re-render: different size, different numbers
    probe_mod.probe_audio(audio)
    assert len(measurements) == 2

    probe_mod.clear_probe_cache()
    probe_mod.probe_audio(audio)
    assert len(measurements) == 3


def test_the_cache_survives_concurrent_probes_from_render_threads(tmp_path, monkeypatch) -> None:
    """低-8: `move_to_end` racing an eviction of the same key raised KeyError.

    More distinct files than `_PROBE_CACHE_MAX`, probed from several threads at
    once, so every worker both inserts and evicts while the others read.
    """
    import threading

    probe_mod.clear_probe_cache()
    files = []
    for index in range(probe_mod._PROBE_CACHE_MAX * 2):
        audio = tmp_path / f"part-{index}.wav"
        audio.write_bytes(b"a" * (1024 + index))
        files.append(audio)
    monkeypatch.setattr(probe_mod, "run_ffprobe_json", lambda *args, **kwargs: FAKE_FFPROBE)
    monkeypatch.setattr(probe_mod, "measure_loudness", lambda *args, **kwargs: FAKE_LOUDNESS)

    failures: list[BaseException] = []

    def worker(order):
        try:
            for _round in range(4):
                for audio in order:
                    assert probe_mod.probe_audio(audio)["input_i"] == -19.0
        except BaseException as exc:  # pragma: no cover - the race is the failure
            failures.append(exc)

    threads = [threading.Thread(target=worker, args=(files if index % 2 else files[::-1],))
               for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert len(probe_mod._PROBE_CACHE) <= probe_mod._PROBE_CACHE_MAX
