from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from podcast_autopilot import audit as audit_mod
from podcast_autopilot.cli import app
from podcast_autopilot.ffmpeg import generate_synthetic_audio

runner = CliRunner()


def test_plan_repeats_merges_into_plan_without_touching_filler_or_cut_items(tmp_path: Path):
    audio_path = tmp_path / "src.wav"
    generate_synthetic_audio(audio_path, duration=1.0)
    out_dir = tmp_path / "out"
    target_dir = out_dir / audio_path.stem
    target_dir.mkdir(parents=True)

    duplicated_text = "這是一段重複又重複的句子內容"
    transcript = {
        "schema": "podcast-autopilot.transcript/v1",
        "created": "2026-09-07T00:00:00+00:00",
        "source": {"path": str(audio_path)},
        "model": {"size": "small", "compute_type": "int8", "device": "cpu"},
        "language": "zh",
        "language_probability": 1.0,
        "opencc_chars_changed": 0,
        "segments": [
            {"id": 0, "start": 1.0, "end": 1.5, "text": duplicated_text, "words": []},
            {"id": 1, "start": 2.0, "end": 2.5, "text": duplicated_text, "words": []},
        ],
    }
    (target_dir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")

    sha256 = audit_mod.sha256_of_file(audio_path)
    plan = {
        "schema": "podcast-autopilot.edit-plan/v1",
        "created": "2026-09-07T00:00:00+00:00",
        "source": {"path": str(audio_path), "sha256": sha256, "duration": 10.0, "sr": 44100, "channels": 1},
        "profile": {"name": "test", "sha256": None, "max_removed_fraction": 0.25},
        "items": [
            {"id": "cut-0001", "kind": "cut", "start": 5.0, "end": 6.0, "reason": "pause", "enabled": True},
            {"id": "filler-0001", "kind": "filler", "start": 0.2, "end": 0.4, "reason": "filler:嗯", "enabled": False},
        ],
    }
    plan_path = target_dir / "plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    result = runner.invoke(app, ["plan-repeats", str(audio_path), "--out-dir", str(out_dir)])
    assert result.exit_code == 0, result.output

    updated = json.loads(plan_path.read_text(encoding="utf-8"))
    items_by_id = {it["id"]: it for it in updated["items"]}

    assert items_by_id["cut-0001"] == plan["items"][0]
    assert items_by_id["filler-0001"] == plan["items"][1]

    repeat_items = [it for it in updated["items"] if it["kind"] == "repeat"]
    assert len(repeat_items) == 1
    assert repeat_items[0]["enabled"] is False
    assert repeat_items[0]["start"] == 1.0
    assert repeat_items[0]["end"] == 1.5


def test_plan_repeats_rejects_invalid_model_size(tmp_path: Path):
    audio_path = tmp_path / "src.wav"
    generate_synthetic_audio(audio_path, duration=1.0)
    result = runner.invoke(app, ["plan-repeats", str(audio_path), "--model", "large", "--out-dir", str(tmp_path)])
    assert result.exit_code != 0
    assert "small" in result.output and "medium" in result.output
