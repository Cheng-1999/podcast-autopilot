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


def _autopilot_episode(tmp_path: Path, mode: str, with_plan: bool = True) -> tuple[Path, Path, Path]:
    """An episode manifest plus one already-run part, ready for `autopilot`."""
    import yaml

    source = tmp_path / "voice.wav"
    generate_synthetic_audio(source, duration=3.0)
    episode_yaml = tmp_path / "demo.yaml"
    episode_yaml.write_text(
        yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8"
    )
    part_dir = tmp_path / "out" / "demo" / "parts" / "voice"
    part_dir.mkdir(parents=True)
    clean_wav = part_dir / "voice.clean.wav"
    generate_synthetic_audio(clean_wav, duration=3.0)
    if with_plan:
        plan = {
            "schema": "podcast-autopilot.edit-plan/v1",
            "created": "2026-09-10T00:00:00+00:00",
            "source": {"path": str(clean_wav), "sha256": audit_mod.sha256_of_file(clean_wav),
                       "duration": 3.0, "sr": 44100, "channels": 1},
            "profile": {"name": "default", "sha256": None, "max_removed_fraction": 0.25},
            "items": [
                {"id": "keep-0001", "kind": "keep", "start": 0.0, "end": 3.0, "reason": "identity", "enabled": True},
                {"id": "filler-0001", "kind": "filler", "start": 1.0, "end": 1.2,
                 "reason": "filler:嗯 p=0.95", "enabled": False, "confidence": 0.95},
            ],
        }
        (part_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    profile_path = tmp_path / "profile.yaml"
    # `join_guard: false`: the fixture is a continuous synthetic tone, so the
    # splice-quality guard would demote its one candidate for having no pause
    # at the join -- which is not what these CLI tests are about. The guard has
    # its own tests in tests/test_autopilot.py::test_join_guard_*.
    profile_path.write_text(
        yaml.safe_dump({"name": "default", "autopilot": {"mode": mode, "join_guard": False}}),
        encoding="utf-8")
    return episode_yaml, profile_path, part_dir


def test_autopilot_command_tiers_a_part_and_writes_its_record(tmp_path: Path):
    episode_yaml, profile_path, part_dir = _autopilot_episode(tmp_path, "assist")
    result = runner.invoke(app, ["autopilot", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--config", str(profile_path)])
    assert result.exit_code == 0, result.output
    summary = json.loads(result.output.strip().splitlines()[-1])
    assert summary["part"] == "voice" and summary["ok"] is True and summary["mode"] == "assist"
    assert summary["summary"]["auto"] == 1

    record = json.loads((part_dir / "autopilot.json").read_text(encoding="utf-8"))
    assert record["schema"] == "podcast-autopilot.autopilot/v1"
    items = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))["items"]
    assert next(item for item in items if item["id"] == "filler-0001")["enabled"] is True


def test_autopilot_command_exits_1_when_the_mode_is_off(tmp_path: Path):
    episode_yaml, profile_path, part_dir = _autopilot_episode(tmp_path, "off")
    result = runner.invoke(app, ["autopilot", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--config", str(profile_path)])
    assert result.exit_code == 1
    assert not (part_dir / "autopilot.json").exists()


def test_autopilot_command_exits_1_when_a_part_was_never_run(tmp_path: Path):
    episode_yaml, profile_path, _part_dir = _autopilot_episode(tmp_path, "review", with_plan=False)
    result = runner.invoke(app, ["autopilot", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--config", str(profile_path)])
    assert result.exit_code == 1
    assert json.loads(result.output.strip().splitlines()[-1])["ok"] is False


def test_autopilot_command_rejects_an_unknown_part(tmp_path: Path):
    episode_yaml, profile_path, _part_dir = _autopilot_episode(tmp_path, "review")
    result = runner.invoke(app, ["autopilot", str(episode_yaml), "--part", "nope",
                                 "--out-dir", str(tmp_path / "out"), "--config", str(profile_path)])
    assert result.exit_code == 1
    assert "no part 'nope'" in result.output


def test_autopilot_command_rejects_an_invalid_policy(tmp_path: Path):
    import yaml

    episode_yaml, profile_path, _part_dir = _autopilot_episode(tmp_path, "review")
    profile_path.write_text(yaml.safe_dump({"name": "default", "autopilot": {"mode": "turbo"}}), encoding="utf-8")
    result = runner.invoke(app, ["autopilot", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--config", str(profile_path)])
    assert result.exit_code == 1
    assert "autopilot.mode" in result.output

def test_autopilot_command_archives_the_replaced_revision_and_honours_declines(tmp_path: Path):
    """The CLI writes through the same history path as the editor endpoint,
    and reads the same declined list, so neither can undo the other's work."""
    import hashlib

    from podcast_autopilot import autopilot as autopilot_mod

    episode_yaml, profile_path, part_dir = _autopilot_episode(tmp_path, "assist")
    plan_path = part_dir / "plan.json"
    previous = plan_path.read_bytes()
    revision = hashlib.sha256(previous).hexdigest()
    autopilot_mod.write_record(part_dir, autopilot_mod.empty_record(
        json.loads(previous)["source"]["sha256"], declined=["filler-0001"]))

    result = runner.invoke(app, ["autopilot", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--config", str(profile_path)])
    assert result.exit_code == 0, result.output
    assert (part_dir / "editor-history" / f"{revision}.json").read_bytes() == previous
    items = json.loads(plan_path.read_text(encoding="utf-8"))["items"]
    assert next(item for item in items if item["id"] == "filler-0001")["enabled"] is False
    record = json.loads((part_dir / "autopilot.json").read_text(encoding="utf-8"))
    assert record["declined"] == ["filler-0001"]
    assert [(d["item_id"], d["tier"]) for d in record["decisions"]] == [("filler-0001", "review")]


# --- splits (Part E2) --------------------------------------------------------


def _splits_episode(tmp_path: Path, duration: float = 200.0) -> tuple[Path, Path]:
    """An episode whose one part is already run, ready for a split."""
    import yaml

    source = tmp_path / "voice.wav"
    generate_synthetic_audio(source, duration=1.0)
    episode_yaml = tmp_path / "demo.yaml"
    episode_yaml.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}),
                            encoding="utf-8")
    part_dir = tmp_path / "out" / "demo" / "parts" / "voice"
    part_dir.mkdir(parents=True)
    clean_wav = part_dir / "voice.clean.wav"
    generate_synthetic_audio(clean_wav, duration=1.0)
    plan = {
        "schema": "podcast-autopilot.edit-plan/v1",
        "created": "2026-09-13T00:00:00+00:00",
        "source": {"path": str(clean_wav), "sha256": audit_mod.sha256_of_file(clean_wav),
                   "duration": duration, "sr": 44100, "channels": 1},
        "profile": {"name": "default", "sha256": None, "max_removed_fraction": 0.25},
        "items": [{"id": "keep-0001", "kind": "keep", "start": 0.0, "end": duration,
                   "reason": "identity", "enabled": True}],
    }
    (part_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return episode_yaml, part_dir


def test_splits_add_accepts_a_timecode_and_archives_the_replaced_revision(tmp_path: Path):
    episode_yaml, part_dir = _splits_episode(tmp_path)
    result = runner.invoke(app, ["splits", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--at", "2:00", "--title", "EP10 券商與投行", "--episode", "10"])
    assert result.exit_code == 0, result.output
    summary = json.loads(result.output.strip().splitlines()[-1])
    assert summary == {"part": "voice", "ok": True, "id": "split-0001", "at": 120.0,
                       "title": "EP10 券商與投行", "episode": 10, "splits": 1}

    saved = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))["splits"]
    assert saved == [{"id": "split-0001", "at": 120.0, "title": "EP10 券商與投行", "episode": 10}]
    # Same write path as the editor: the replaced revision has an undo point.
    assert list((part_dir / "editor-history").glob("*.json"))


def test_splits_add_numbers_the_next_split_and_keeps_them_sorted(tmp_path: Path):
    episode_yaml, part_dir = _splits_episode(tmp_path)
    out = ["--out-dir", str(tmp_path / "out")]
    assert runner.invoke(app, ["splits", str(episode_yaml), *out, "--at", "120"]).exit_code == 0
    assert runner.invoke(app, ["splits", str(episode_yaml), *out, "--at", "60"]).exit_code == 0
    saved = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))["splits"]
    assert [(row["id"], row["at"]) for row in saved] == [("split-0002", 60.0), ("split-0001", 120.0)]


def test_splits_add_is_gated_by_the_audit_and_exits_1(tmp_path: Path):
    episode_yaml, part_dir = _splits_episode(tmp_path)
    before = (part_dir / "plan.json").read_bytes()
    result = runner.invoke(app, ["splits", str(episode_yaml), "--out-dir", str(tmp_path / "out"),
                                 "--at", "500"])
    assert result.exit_code == 1
    assert "split-0001" in result.output
    assert (part_dir / "plan.json").read_bytes() == before

    too_close = runner.invoke(app, ["splits", str(episode_yaml), "--out-dir", str(tmp_path / "out"), "--at", "60"])
    assert too_close.exit_code == 0
    crowded = runner.invoke(app, ["splits", str(episode_yaml), "--out-dir", str(tmp_path / "out"), "--at", "70"])
    assert crowded.exit_code == 1
    assert "at least" in crowded.output


def test_splits_list_prints_what_is_saved(tmp_path: Path):
    episode_yaml, _part_dir = _splits_episode(tmp_path)
    out = ["--out-dir", str(tmp_path / "out")]
    empty = runner.invoke(app, ["splits", str(episode_yaml), *out, "--list"])
    assert empty.exit_code == 0 and "no splits" in empty.output

    runner.invoke(app, ["splits", str(episode_yaml), *out, "--at", "2:00", "--title", "Two", "--episode", "10"])
    listed = runner.invoke(app, ["splits", str(episode_yaml), *out, "--list"])
    assert listed.exit_code == 0, listed.output
    assert "split-0001" in listed.output and "120.000s" in listed.output and "Two" in listed.output


def test_splits_rejects_an_unknown_part_a_missing_at_and_an_unrun_part(tmp_path: Path):
    episode_yaml, part_dir = _splits_episode(tmp_path)
    out = ["--out-dir", str(tmp_path / "out")]
    assert runner.invoke(app, ["splits", str(episode_yaml), *out, "--part", "nope", "--at", "60"]).exit_code == 1
    missing_at = runner.invoke(app, ["splits", str(episode_yaml), *out])
    assert missing_at.exit_code == 1 and "--at is required" in missing_at.output
    assert runner.invoke(app, ["splits", str(episode_yaml), *out, "--at", "nonsense"]).exit_code == 1
    (part_dir / "plan.json").unlink()
    never_run = runner.invoke(app, ["splits", str(episode_yaml), *out, "--at", "60"])
    assert never_run.exit_code == 1 and "run the pipeline first" in never_run.output
