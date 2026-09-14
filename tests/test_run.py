from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from podcast_autopilot import run as run_mod
from podcast_autopilot.config import AppConfig
from podcast_autopilot.ffmpeg import generate_synthetic_audio


def _make_episode(tmp_path: Path) -> Path:
    for name in ("part1.wav", "part2.wav"):
        generate_synthetic_audio(tmp_path / name, duration=3.0)
    manifest = {
        "title": "Test Episode",
        "episode": 1,
        "parts": ["part1.wav", "part2.wav"],
    }
    episode_yaml = tmp_path / "episode.yaml"
    episode_yaml.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return episode_yaml


def test_run_episode_end_to_end_produces_report_and_mp3(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    report = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )

    assert len(report.parts) == 2
    for part in report.parts:
        assert part.edited_wav.is_file()
        assert part.transcript_path.is_file()
        statuses = {s.name: s.status for s in part.stages}
        assert statuses["probe"] == "ran"
        assert statuses["apply"] == "ran"
    assert report.assemble_result is not None
    output_mp3 = Path(report.assemble_result["output"])
    assert output_mp3.is_file()
    assert output_mp3.suffix == ".mp3"

    report_path = run_mod.write_run_report(report, report.episode_root / "RUN_REPORT.md")
    text = report_path.read_text(encoding="utf-8")
    assert "# Run Report" in text
    assert "Re-apply after editing plan.json" in text
    assert run_mod.reapply_command(report) in text


def test_force_cannot_overwrite_protected_clean_audio(tmp_path: Path, monkeypatch):
    from podcast_autopilot.plan import PlanItem, load_plan, save_plan

    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"
    run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    for path in out_dir.rglob("plan.json"):
        plan = load_plan(path)
        plan.items.append(PlanItem(id="human-protection", kind="protect", start=.1, end=.2))
        plan.items.sort(key=lambda item: item.start)
        save_plan(plan, path)
    assert any(out_dir.rglob("plan.json"))

    def forbidden_clean(*args, **kwargs):
        pytest.fail("Protected clean audio must not be overwritten")

    monkeypatch.setattr(run_mod.voice_chain_mod, "clean_audio", forbidden_clean)
    with pytest.raises(run_mod.RunError, match="protected regions"):
        run_mod.run_episode(
            episode_yaml, config, profile_name="default", profile_config_path=None,
            model_size="small", out_dir=out_dir, force=True,
        )


def test_run_episode_second_run_hits_cache_for_every_stage(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    second = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )

    for part in second.parts:
        statuses = {s.name: s.status for s in part.stages}
        for stage in ("clean", "plan-pauses", "transcribe", "plan-fillers", "audit", "apply"):
            assert statuses[stage] == "cached", (stage, statuses)
    assert second.assemble_stage.status == "cached"


def test_run_episode_force_reruns_everything(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    forced = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir, force=True,
    )

    for part in forced.parts:
        statuses = {s.name: s.status for s in part.stages}
        for stage in ("clean", "plan-pauses", "transcribe", "plan-fillers", "audit", "apply"):
            assert statuses[stage] == "ran", (stage, statuses)
    assert forced.assemble_stage.status == "ran"


def test_run_episode_dry_run_previews_without_side_effects(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    report = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir, dry_run=True,
    )

    assert not out_dir.exists() or not any(out_dir.rglob("*.wav"))
    for part in report.parts:
        for stage in part.stages:
            assert stage.status in ("planned", "cached")
    assert report.assemble_stage.status == "planned"


def test_run_episode_editing_plan_json_only_invalidates_audit_apply_assemble(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )

    part1_dir = out_dir / "episode" / "parts" / "part1"
    plan_path = part1_dir / "plan.json"
    plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
    plan_data["items"][0]["enabled"] = plan_data["items"][0].get("enabled", True)
    plan_path.write_text(json.dumps(plan_data), encoding="utf-8")

    second = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    part1 = next(p for p in second.parts if p.stem == "part1")
    statuses = {s.name: s.status for s in part1.stages}
    assert statuses["clean"] == "cached"
    assert statuses["plan-pauses"] == "cached"
    assert statuses["transcribe"] == "cached"
    assert statuses["plan-fillers"] == "cached"
    assert statuses["audit"] == "ran"
    assert statuses["apply"] == "ran"
    # assemble's cache key is the content hash of the edited parts, not the plan
    # text, so a plan edit that renders byte-identical audio correctly still
    # hits the assemble cache -- only a plan edit that changes the rendered
    # output would invalidate it too.


def test_run_episode_unknown_skip_stage_raises(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    try:
        run_mod.run_episode(
            episode_yaml, config, profile_name="default", profile_config_path=None,
            model_size="small", out_dir=tmp_path / "out", skip=["not-a-stage"],
        )
        assert False, "expected RunError"
    except run_mod.RunError as exc:
        assert "unknown --skip stage" in str(exc)


def test_run_episode_probe_is_cached_and_restored_on_second_run(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    first = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    second = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    for before, after in zip(first.parts, second.parts):
        assert {s.name: s.status for s in before.stages}["probe"] == "ran"
        assert {s.name: s.status for s in after.stages}["probe"] == "cached"
        # The cached probe is restored, so the report still shows "before" loudness.
        assert after.probe_before == before.probe_before
        assert after.probe_before["input_i"] == before.probe_before["input_i"]


def test_run_episode_changing_model_invalidates_transcribe_cache_only(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    # Preview only (medium would download a second model): a different model
    # must be a cache miss for transcribe while clean/plan-pauses stay cached.
    preview = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="medium", out_dir=out_dir, dry_run=True,
    )
    for part in preview.parts:
        statuses = {s.name: s.status for s in part.stages}
        assert statuses["clean"] == "cached"
        assert statuses["plan-pauses"] == "cached"
        assert statuses["transcribe"] == "planned", statuses
    same_model = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir, dry_run=True,
    )
    for part in same_model.parts:
        assert {s.name: s.status for s in part.stages}["transcribe"] == "cached"
    cache = json.loads((out_dir / "episode" / "parts" / "part1" / "stage_cache.json").read_text(encoding="utf-8"))
    assert cache["transcribe"]["model_size"] == "small"


def test_run_report_records_loudness_before_and_after_clean(tmp_path: Path):
    from podcast_autopilot.config import LoudnessConfig

    episode_yaml = _make_episode(tmp_path)
    # Mono parts: dual-mono compensation is switched off explicitly so the
    # target asserted below stays the profile's nominal -16 LUFS rather than
    # the compensated -19 (tests/test_loudness_presets.py covers both).
    config = AppConfig(loudness=LoudnessConfig(dual_mono_compensation=False))
    out_dir = tmp_path / "out"

    report = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    for part in report.parts:
        assert part.loudness_after_clean is not None
        assert part.loudness_after_clean["source"] == "clean_receipt"
        assert abs(part.loudness_after_clean["input_i"] - config.voice_chain.loudness_target_i) <= 1.0
    text = run_mod.write_run_report(report, report.episode_root / "RUN_REPORT.md").read_text(encoding="utf-8")
    assert "Loudness before clean:" in text
    assert "Loudness after clean:" in text
    assert "Loudness after clean: n/a" not in text


def test_reapply_command_pins_model_out_dir_config_and_skips(tmp_path: Path):
    episode_yaml = tmp_path / "ep.yaml"
    profile_path = tmp_path / "custom.yaml"
    report = run_mod.RunReport(
        episode_yaml=episode_yaml,
        profile="default",
        profile_config_path=profile_path,
        episode_root=tmp_path / "out" / "ep",
        model_size="medium",
        out_dir=tmp_path / "out",
        skip=["transcribe"],
    )
    cmd = run_mod.reapply_command(report)
    assert cmd.startswith(f'python -m podcast_autopilot run "{episode_yaml}"')
    assert "--profile default" in cmd
    assert "--model medium" in cmd
    assert f'--out-dir "{tmp_path / "out"}"' in cmd
    assert f'--config "{profile_path}"' in cmd
    assert "--skip transcribe" in cmd

    builtin = run_mod.RunReport(
        episode_yaml=episode_yaml, profile="default", profile_config_path=None,
        episode_root=tmp_path / "out" / "ep",
    )
    assert "--config" not in run_mod.reapply_command(builtin)


def test_run_episode_report_carries_reapply_settings(tmp_path: Path):
    episode_yaml = _make_episode(tmp_path)
    out_dir = tmp_path / "out"
    report = run_mod.run_episode(
        episode_yaml, AppConfig(), profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir, skip=["assemble"], dry_run=True,
    )
    assert report.model_size == "small"
    assert report.out_dir == out_dir
    assert report.skip == ["assemble"]
    assert f'--out-dir "{out_dir}"' in run_mod.reapply_command(report)


def test_run_episode_plan_fillers_reruns_when_plan_pauses_was_invalidated(tmp_path: Path, monkeypatch):
    """A rebuilt pause plan is a fresh pause-only plan.json; plan-fillers must
    merge its proposals into it again even though its own key (clean wav +
    transcript) is unchanged, otherwise the proposals silently vanish."""
    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"

    run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    monkeypatch.setitem(run_mod.STAGE_VERSIONS, "plan-pauses", run_mod.STAGE_VERSIONS["plan-pauses"] + 1)
    second = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    for part in second.parts:
        statuses = {s.name: s.status for s in part.stages}
        assert statuses["clean"] == "cached"
        assert statuses["transcribe"] == "cached"
        assert statuses["plan-pauses"] == "ran"
        assert statuses["plan-fillers"] == "ran"
        assert statuses["apply"] == "ran"


def test_run_episode_produces_disabled_repeat_proposal_for_duplicated_sentence(tmp_path: Path, monkeypatch):
    """A retake (near-duplicate sentence spoken twice) in the transcript must
    surface as a disabled 'repeat' proposal in the final plan.json, mirroring
    how plan-fillers surfaces filler words."""
    from podcast_autopilot.transcribe import Segment

    generate_synthetic_audio(tmp_path / "part1.wav", duration=6.0)
    manifest = {"title": "Repeat Episode", "episode": 1, "parts": ["part1.wav"]}
    episode_yaml = tmp_path / "episode.yaml"
    episode_yaml.write_text(yaml.safe_dump(manifest), encoding="utf-8")

    duplicated_text = "這是一段重複又重複的句子內容"

    def fake_transcribe_audio(audio_path, model_size="small", config=None, **kwargs):
        return {
            "schema": "podcast-autopilot.transcript/v1",
            "created": "2026-09-07T00:00:00+00:00",
            "source": {"path": str(audio_path)},
            "model": {"size": model_size, "compute_type": "int8", "device": "cpu"},
            "language": "zh",
            "language_probability": 1.0,
            "opencc_chars_changed": 0,
            "segments": [
                Segment(id=0, start=0.5, end=1.5, text=duplicated_text),
                Segment(id=1, start=2.0, end=3.0, text=duplicated_text),
            ],
        }

    monkeypatch.setattr(run_mod.transcribe_mod, "transcribe_audio", fake_transcribe_audio)

    config = AppConfig()
    out_dir = tmp_path / "out"
    report = run_mod.run_episode(
        episode_yaml, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )

    part = report.parts[0]
    statuses = {s.name: s.status for s in part.stages}
    assert statuses["plan-repeats"] == "ran"

    plan_data = json.loads((part.part_dir / "plan.json").read_text(encoding="utf-8"))
    repeat_items = [it for it in plan_data["items"] if it["kind"] == "repeat"]
    assert len(repeat_items) == 1
    assert repeat_items[0]["enabled"] is False
    assert repeat_items[0]["start"] == pytest.approx(0.5)
    assert repeat_items[0]["end"] == pytest.approx(1.5)


def test_repeat_proposal_toggle_then_apply_end_to_end(tmp_path: Path, monkeypatch):
    """Full-stack end-to-end integration test for repeat/redundancy proposals:
    1. Pipeline run on a zh-TW fixture episode produces a disabled 'repeat' item.
    2. GET the plan via the dashboard API confirms the repeat item has enabled=False.
    3. PUT the plan via the API toggles the repeat item to enabled=True (validated via audit_plan).
    4. GET the plan again confirms enabled=True.
    5. A subsequent apply run actually carves out and removes that span from the rendered audio."""
    from fastapi.testclient import TestClient
    from podcast_autopilot.probe import probe_audio
    from podcast_autopilot.server import create_app
    from podcast_autopilot.transcribe import Segment

    monkeypatch.chdir(tmp_path)

    episodes_dir = tmp_path / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)
    part_wav = episodes_dir / "part1.wav"
    generate_synthetic_audio(part_wav, duration=10.0)

    manifest = {"title": "Repeat Integration Episode", "episode": 1, "parts": ["part1.wav"]}
    manifest_path = episodes_dir / "repeat-e2e.yaml"
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")

    # Known duplicated zh-TW sentence across two segments
    duplicated_text = "這是一段完全重複需要被剪除的語句內容"

    def fake_transcribe_audio(audio_path, model_size="small", config=None, **kwargs):
        return {
            "schema": "podcast-autopilot.transcript/v1",
            "created": "2026-09-07T00:00:00+00:00",
            "source": {"path": str(audio_path)},
            "model": {"size": model_size, "compute_type": "int8", "device": "cpu"},
            "language": "zh",
            "language_probability": 1.0,
            "opencc_chars_changed": 0,
            "segments": [
                Segment(id=0, start=1.0, end=2.5, text=duplicated_text),
                Segment(id=1, start=3.5, end=5.0, text=duplicated_text),
            ],
        }

    monkeypatch.setattr(run_mod.transcribe_mod, "transcribe_audio", fake_transcribe_audio)

    config = AppConfig()
    out_dir = tmp_path / "out"

    # Step 1: Initial pipeline run produces the repeat item (disabled by default)
    first_report = run_mod.run_episode(
        manifest_path, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    part0 = first_report.parts[0]
    initial_probe = probe_audio(part0.edited_wav, config)
    assert initial_probe["duration"] >= 9.5

    # Step 2: GET plan via dashboard API and confirm presence with enabled=false
    app = create_app(project_root=tmp_path)
    with TestClient(app) as client:
        get_resp = client.get("/api/episodes/repeat-e2e/parts/part1/plan")
        assert get_resp.status_code == 200, get_resp.text
        plan_data = get_resp.json()

        repeat_items = [it for it in plan_data["items"] if it["kind"] == "repeat"]
        assert len(repeat_items) == 1
        repeat_item = repeat_items[0]
        assert repeat_item["enabled"] is False
        assert repeat_item["start"] == pytest.approx(1.0)
        assert repeat_item["end"] == pytest.approx(2.5)

        # Step 3: Toggle via existing PUT plan endpoint
        put_resp = client.put(
            "/api/episodes/repeat-e2e/parts/part1/plan",
            json=[{"id": repeat_item["id"], "enabled": True}],
        )
        assert put_resp.status_code == 200, put_resp.text
        assert put_resp.json()["ok"] is True

        # Step 4: Confirm GET plan now shows enabled=true
        verify_resp = client.get("/api/episodes/repeat-e2e/parts/part1/plan")
        assert verify_resp.status_code == 200
        verify_repeat = next(it for it in verify_resp.json()["items"] if it["id"] == repeat_item["id"])
        assert verify_repeat["enabled"] is True

    # Step 5: Subsequent apply run actually removes the repeat span
    second_report = run_mod.run_episode(
        manifest_path, config, profile_name="default", profile_config_path=None,
        model_size="small", out_dir=out_dir,
    )
    second_part = second_report.parts[0]
    second_probe = probe_audio(second_part.edited_wav, config)

    # 1.5s repeat span [1.0, 2.5] was carved out (minus 15ms crossfade overlap)
    duration_difference = initial_probe["duration"] - second_probe["duration"]
    assert duration_difference >= 1.4, f"Expected ~1.5s removed, got {duration_difference:.3f}s"
    assert second_probe["duration"] < 8.6


def test_plan_fillers_stage_version_v2_invalidates_v1_cache(tmp_path: Path):
    from podcast_autopilot.run import STAGE_VERSIONS, _cache_hit

    assert STAGE_VERSIONS["plan-fillers"] == 2

    fake_file = tmp_path / "plan.json"
    fake_file.write_text("{}", encoding="utf-8")
    cache = {
        "plan-fillers": {
            "cache_key": "abc",
            "profile_sha256": "def",
            "version": 1,
        }
    }
    # Version 1 cache entry must NOT hit for plan-fillers (now v2)
    assert not _cache_hit(cache, "plan-fillers", "abc", "def", [fake_file])
    # Version 2 cache entry hits
    cache["plan-fillers"]["version"] = 2
    assert _cache_hit(cache, "plan-fillers", "abc", "def", [fake_file])


def test_run_episode_relative_out_dir_with_manifest_in_subdirectory(tmp_path: Path, monkeypatch):
    """The bundled layout: manifest in examples/, default --out-dir "out" relative
    to the repo root. assemble resolves manifest-relative part paths, so the
    edited parts handed to it must not be re-rooted under examples/."""
    examples = tmp_path / "examples"
    examples.mkdir()
    episode_yaml = _make_episode(examples)
    monkeypatch.chdir(tmp_path)

    report = run_mod.run_episode(
        Path("examples") / "episode.yaml", AppConfig(), profile_name="default", profile_config_path=None,
        model_size="small", out_dir=Path("out"),
    )
    assert report.assemble_result is not None
    assert Path(report.assemble_result["output"]).is_file()
    assert (tmp_path / "out" / "episode" / "ep01" / "ep01.mp3").is_file()
    assert not (examples / "out").exists()


def test_bundled_example_manifest_chapters_fit_generated_placeholder_parts():
    """`run.ps1 examples\episode.example.yaml` on a fresh clone assembles the
    make-example placeholders (EXAMPLE_PART_DURATION_S each); a chapter that
    starts past their combined length makes assemble fail the one-command run."""
    from podcast_autopilot import cli
    from podcast_autopilot.assemble import load_manifest, parse_timecode

    repo_root = Path(__file__).resolve().parents[1]
    manifest = load_manifest(repo_root / "examples" / "episode.example.yaml")
    assert manifest.parts == cli.EXAMPLE_PART_NAMES
    total = len(cli.EXAMPLE_PART_NAMES) * cli.EXAMPLE_PART_DURATION_S
    for chapter in manifest.chapters:
        assert parse_timecode(chapter.start) < total, (
            f"chapter {chapter.title!r} at {chapter.start} is outside the {total:.0f}s placeholder episode"
        )


def test_emit_omits_progress_fields_when_absent():
    """T-0026-P1: existing start/finish call sites pass no progress/current/
    total, and must keep emitting the same payload shape as before."""
    events: list[dict] = []
    run_mod._emit(events.append, "transcribe", "part1", "started")
    assert events == [{"stage": "transcribe", "part": "part1", "event": "started", "elapsed": 0.0}]


def test_emit_passes_through_progress_current_total_when_given():
    events: list[dict] = []
    run_mod._emit(events.append, "transcribe", "part1", "progress", progress=0.5, current=5, total=10)
    assert events == [{
        "stage": "transcribe", "part": "part1", "event": "progress", "elapsed": 0.0,
        "progress": 0.5, "current": 5, "total": 10,
    }]


def test_transcribe_stage_forwards_progress_to_emit(monkeypatch, tmp_path):
    """T-0026-P2: transcribe stage wires incremental progress to _emit."""
    from podcast_autopilot.transcribe import Segment

    part_source = tmp_path / "part1.wav"
    generate_synthetic_audio(part_source, duration=2.0)
    parts_dir = tmp_path / "parts"
    part_dir = parts_dir / "part1"
    part_dir.mkdir(parents=True)
    clean_wav = part_dir / f"{part_source.stem}.clean.wav"
    generate_synthetic_audio(clean_wav, duration=2.0)
    (part_dir / f"{part_source.stem}.edited.wav").write_bytes(b"dummy")
    from podcast_autopilot.pauses import build_pause_plan
    from podcast_autopilot.plan import save_plan
    save_plan(build_pause_plan(clean_wav, None), part_dir / "plan.json")

    def fake_transcribe_audio(path, model_size="small", config=None, progress=None, **kwargs):
        if progress is not None:
            progress(0.5, 5, None)
            progress(1.0, 11, None)
        return {
            "schema": "podcast-autopilot.transcript/v1",
            "created": "2026-09-07T00:00:00+00:00",
            "source": {"path": str(path)},
            "model": {"size": model_size, "compute_type": "int8", "device": "cpu"},
            "language": "en",
            "language_probability": 0.99,
            "opencc_chars_changed": 0,
            "segments": [Segment(id=0, start=0.0, end=1.0, text="hi")],
        }

    monkeypatch.setattr(run_mod.transcribe_mod, "transcribe_audio", fake_transcribe_audio)
    monkeypatch.setattr(run_mod.probe_mod, "probe_audio", lambda *a, **k: {"format": "wav"})

    events: list[dict] = []
    run_mod.run_part(
        source=part_source,
        parts_dir=parts_dir,
        config=None,
        profile_sha="profile-sha",
        model_size="small",
        skip={"probe", "clean", "plan-pauses", "plan-fillers", "plan-repeats", "autopilot", "audit", "apply"},
        force=True,
        dry_run=False,
        progress=events.append,
    )

    progress_events = [e for e in events if e.get("event") == "progress"]
    assert len(progress_events) == 2
    assert progress_events[0] == {
        "stage": "transcribe",
        "part": "part1",
        "event": "progress",
        "elapsed": 0.0,
        "progress": 0.5,
        "current": 5,
    }
    assert progress_events[1] == {
        "stage": "transcribe",
        "part": "part1",
        "event": "progress",
        "elapsed": 0.0,
        "progress": 1.0,
        "current": 11,
    }


def test_assemble_stage_forwards_progress_to_emit(monkeypatch, tmp_path):
    """T-0026-P6: assemble stage wires mp3 export progress to _emit."""
    episode_yaml = tmp_path / "episode.yaml"
    episode_yaml.write_text(
        "schema: podcast-autopilot.episode/v1\ntitle: Ep1\nepisode: 1\nparts:\n  - part1.wav\n",
        encoding="utf-8",
    )
    part_wav = tmp_path / "part1.wav"
    part_wav.write_bytes(b"dummy")

    def fake_run_part(source, parts_dir, *args, **kwargs):
        from podcast_autopilot.run import PartReport
        return PartReport(stem="part1", source=source, part_dir=parts_dir / "part1", edited_wav=source)

    monkeypatch.setattr(run_mod, "run_part", fake_run_part)

    def fake_assemble_from_manifest(manifest, base_dir, out_dir, config, manifest_record=None, progress=None):
        if progress is not None:
            progress(0.42)
            progress(1.0)
        return {"output": out_dir / "ep01" / "ep01.mp3", "receipt": out_dir / "ep01" / "receipt.json"}

    monkeypatch.setattr(run_mod.assemble_mod, "assemble_from_manifest", fake_assemble_from_manifest)

    events: list[dict] = []
    run_mod.run_episode(
        episode_yaml,
        AppConfig(),
        profile_name="default",
        profile_config_path=None,
        model_size="small",
        out_dir=tmp_path / "out",
        skip=["clean", "plan-pauses", "transcribe", "plan-fillers", "plan-repeats", "autopilot", "audit", "apply"],
        force=True,
        progress=events.append,
    )

    assemble_progress_events = [e for e in events if e.get("event") == "progress" and e.get("stage") == "assemble"]
    assert len(assemble_progress_events) == 2
    assert assemble_progress_events[0] == {
        "stage": "assemble",
        "part": None,
        "event": "progress",
        "elapsed": 0.0,
        "progress": 0.42,
    }
    assert assemble_progress_events[1] == {
        "stage": "assemble",
        "part": None,
        "event": "progress",
        "elapsed": 0.0,
        "progress": 1.0,
    }


AUTOPILOT_SKIP = {"probe", "clean", "plan-pauses", "transcribe", "plan-fillers", "plan-repeats", "apply"}


def _autopilot_part(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """A part that only needs the autopilot + audit stages to run."""
    from podcast_autopilot.audit import sha256_of_file

    monkeypatch.setattr(run_mod, "_loudness_after_clean", lambda *a, **k: None)
    source = tmp_path / "voice.wav"
    generate_synthetic_audio(source, duration=3.0)
    parts_dir = tmp_path / "out" / "demo" / "parts"
    part_dir = parts_dir / "voice"
    part_dir.mkdir(parents=True)
    clean_wav = part_dir / "voice.clean.wav"
    generate_synthetic_audio(clean_wav, duration=3.0)
    (part_dir / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    (part_dir / "voice.edited.wav").write_bytes(b"")  # only so `--skip apply` is satisfied
    plan = {
        "schema": "podcast-autopilot.edit-plan/v1",
        "created": "2026-09-10T00:00:00+00:00",
        "source": {"path": str(clean_wav), "sha256": sha256_of_file(clean_wav),
                   "duration": 3.0, "sr": 44100, "channels": 1},
        "profile": {"name": "default", "sha256": None, "max_removed_fraction": 0.25},
        "items": [
            {"id": "keep-0001", "kind": "keep", "start": 0.0, "end": 3.0, "reason": "identity", "enabled": True},
            {"id": "filler-0001", "kind": "filler", "start": 1.0, "end": 1.2,
             "reason": "filler:嗯 p=0.95", "enabled": False, "confidence": 0.95},
        ],
    }
    (part_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return source, parts_dir, part_dir


def _run_autopilot_stage(source: Path, parts_dir: Path, mode: str, force: bool = False) -> run_mod.PartReport:
    from podcast_autopilot.config import AutopilotConfig

    return run_mod.run_part(
        source=source,
        parts_dir=parts_dir,
        # The fixture is a continuous synthetic tone: the splice-quality guard
        # would demote its one candidate for having no pause at the join, which
        # is not what these stage-plumbing tests are about.
        config=AppConfig(autopilot=AutopilotConfig(mode=mode, join_guard=False)),
        profile_sha="profile-sha",
        model_size="small",
        skip=set(AUTOPILOT_SKIP),
        force=force,
        dry_run=False,
    )


def test_autopilot_stage_sits_between_plan_repeats_and_audit():
    assert run_mod.STAGE_ORDER.index("plan-repeats") + 1 == run_mod.STAGE_ORDER.index("autopilot")
    assert run_mod.STAGE_ORDER.index("autopilot") + 1 == run_mod.STAGE_ORDER.index("audit")
    assert "autopilot" in run_mod.ALL_STAGES and run_mod.STAGE_VERSIONS["autopilot"] == 1


def test_episode_autopilot_uses_selected_profiles_archive(tmp_path, monkeypatch):
    from podcast_autopilot.autopilot import suggestion_archive_path
    from podcast_autopilot.config import AutopilotConfig

    _, _, part_dir = _autopilot_part(tmp_path, monkeypatch)
    episode = tmp_path / "demo.yaml"
    episode.write_text("title: Demo\nepisode: 1\nparts:\n  - voice.wav\n", encoding="utf-8")
    plan = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))
    for profile, start in [("default", .4), ("broadcast", .1)]:
        archive = suggestion_archive_path(part_dir, profile, plan["source"]["sha256"])
        archive.parent.mkdir(exist_ok=True)
        archive.write_text(json.dumps({"suggestions": [{
            "start": start, "end": start + .1, "reason": profile,
            "valid": True, "consensus": "approved", "reviews": [
                {"provider": provider, "decision": "approve", "reason": "checked"}
                for provider in ("claude", "codex", "antigravity")
            ],
        }]}), encoding="utf-8")
    run_mod.run_episode(
        episode, AppConfig(autopilot=AutopilotConfig(mode="full", join_guard=False)),
        profile_name="broadcast", profile_config_path=None, model_size="small",
        out_dir=tmp_path / "out", skip=sorted(AUTOPILOT_SKIP | {"assemble"}),
    )
    saved = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))
    cuts = [item for item in saved["items"] if item["kind"] == "cut"]
    assert len(cuts) == 1
    assert cuts[0]["reason"] == "broadcast"
    assert cuts[0]["enabled"] is True


def test_autopilot_stage_is_skipped_when_the_mode_is_off(tmp_path: Path, monkeypatch):
    source, parts_dir, part_dir = _autopilot_part(tmp_path, monkeypatch)
    report = _run_autopilot_stage(source, parts_dir, "off")
    assert {s.name: s.status for s in report.stages}["autopilot"] == "skipped"
    assert not (part_dir / "autopilot.json").exists()
    assert json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))["items"][1]["enabled"] is False


def test_autopilot_stage_runs_then_caches_on_rerun(tmp_path: Path, monkeypatch):
    source, parts_dir, part_dir = _autopilot_part(tmp_path, monkeypatch)
    report = _run_autopilot_stage(source, parts_dir, "assist")
    assert {s.name: s.status for s in report.stages}["autopilot"] == "ran"

    record = json.loads((part_dir / "autopilot.json").read_text(encoding="utf-8"))
    assert record["mode"] == "assist"
    assert [(d["item_id"], d["tier"]) for d in record["decisions"]] == [("filler-0001", "auto")]
    items = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))["items"]
    assert next(item for item in items if item["id"] == "filler-0001")["enabled"] is True

    again = _run_autopilot_stage(source, parts_dir, "assist")
    assert {s.name: s.status for s in again.stages}["autopilot"] == "cached"


def test_new_ai_archive_invalidates_autopilot_cache(tmp_path, monkeypatch):
    from podcast_autopilot.autopilot import suggestion_archive_path

    source, parts_dir, part_dir = _autopilot_part(tmp_path, monkeypatch)
    _run_autopilot_stage(source, parts_dir, "review")
    cached = _run_autopilot_stage(source, parts_dir, "review")
    assert {stage.name: stage.status for stage in cached.stages}["autopilot"] == "cached"
    plan = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))
    archive = suggestion_archive_path(part_dir, "default", plan["source"]["sha256"])
    archive.parent.mkdir(exist_ok=True)
    archive.write_text(json.dumps({"suggestions": [{"start": .1, "end": .2, "reason": "new review", "valid": True}]}), encoding="utf-8")
    rerun = _run_autopilot_stage(source, parts_dir, "review")
    assert {stage.name: stage.status for stage in rerun.stages}["autopilot"] == "ran"
    record = json.loads((part_dir / "autopilot.json").read_text(encoding="utf-8"))
    assert any(decision["reason"] == "new review" for decision in record["decisions"])

def test_autopilot_stage_keeps_a_declined_proposal_disabled(tmp_path: Path, monkeypatch):
    """The editor queue's Skip has to survive a pipeline rerun: without the
    declined list a plan-fillers rerun re-enables what the human refused."""
    from podcast_autopilot import autopilot as autopilot_mod

    source, parts_dir, part_dir = _autopilot_part(tmp_path, monkeypatch)
    plan = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))
    autopilot_mod.write_record(part_dir, autopilot_mod.empty_record(
        plan["source"]["sha256"], declined=["filler-0001"]))

    report = _run_autopilot_stage(source, parts_dir, "assist")
    assert {s.name: s.status for s in report.stages}["autopilot"] == "ran"
    record = json.loads((part_dir / "autopilot.json").read_text(encoding="utf-8"))
    assert [(d["item_id"], d["tier"], d["rules"]) for d in record["decisions"]] == [
        ("filler-0001", "review", ["declined by human"])]
    assert record["declined"] == ["filler-0001"]
    items = json.loads((part_dir / "plan.json").read_text(encoding="utf-8"))["items"]
    assert next(item for item in items if item["id"] == "filler-0001")["enabled"] is False


def test_dry_run_does_not_report_autopilot_cached_when_a_proposal_stage_would_rerun(tmp_path: Path, monkeypatch):
    source, parts_dir, part_dir = _autopilot_part(tmp_path, monkeypatch)
    assert {s.name: s.status for s in _run_autopilot_stage(source, parts_dir, "assist").stages}["autopilot"] == "ran"

    from podcast_autopilot.config import AutopilotConfig

    def preview(skip: set[str]) -> dict[str, str]:
        report = run_mod.run_part(
            source=source, parts_dir=parts_dir,
            # Exactly the config `_run_autopilot_stage` wrote the cache with:
            # since Part F2 the autopilot stage is keyed on the autopilot
            # settings, so previewing with a different policy is a real miss.
            config=AppConfig(autopilot=AutopilotConfig(mode="assist", join_guard=False)),
            profile_sha="profile-sha", model_size="small", skip=skip, force=False, dry_run=True,
        )
        return {stage.name: stage.status for stage in report.stages}

    assert preview(set(AUTOPILOT_SKIP))["autopilot"] == "cached"
    # plan-repeats has no cache entry, so a real run would rewrite the
    # proposals and autopilot would rerun; the preview must say so.
    cascaded = preview(set(AUTOPILOT_SKIP) - {"plan-repeats"})
    assert cascaded["plan-repeats"] == "planned"
    assert cascaded["autopilot"] == "planned"


def test_dry_run_reports_instead_of_raising_on_an_unreadable_plan(tmp_path: Path, monkeypatch):
    """--dry-run is a preview; a damaged plan.json must not turn it into a
    traceback before it has reported a single stage."""
    from podcast_autopilot.config import AutopilotConfig

    source, parts_dir, part_dir = _autopilot_part(tmp_path, monkeypatch)
    (part_dir / "plan.json").write_text("{}", encoding="utf-8")
    report = run_mod.run_part(
        source=source, parts_dir=parts_dir,
        config=AppConfig(autopilot=AutopilotConfig(mode="assist")),
        profile_sha="profile-sha", model_size="small", skip=set(AUTOPILOT_SKIP) | {"audit"},
        force=False, dry_run=True,
    )
    assert {stage.name: stage.status for stage in report.stages}["autopilot"] == "planned"


def test_run_episode_renders_one_mp3_per_split_and_lists_them_in_the_report(tmp_path: Path):
    """Part E2 end to end: mark a boundary, re-run, get two episodes."""
    from podcast_autopilot.plan import SplitPoint, load_plan, save_plan

    episode_yaml = _make_episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"
    kwargs = dict(profile_name="default", profile_config_path=None, model_size="small", out_dir=out_dir)

    first = run_mod.run_episode(episode_yaml, config, **kwargs)
    assert [episode["episode"] for episode in first.episodes] == [1]
    assert first.assemble_result["episodes"] == first.episodes
    edited_before = Path(first.parts[0].edited_wav).read_bytes()

    plan_path = first.parts[0].part_dir / "plan.json"
    plan = load_plan(plan_path)
    plan.splits = [SplitPoint(id="split-0001", at=1.5, title="The second episode", episode=2)]
    save_plan(plan, plan_path)

    second = run_mod.run_episode(episode_yaml, config, **kwargs)
    # The edited part is untouched: splitting never re-renders the edit.
    assert Path(second.parts[0].edited_wav).read_bytes() == edited_before
    assert second.assemble_stage.status == "ran"
    assert [(episode["episode"], episode["title"]) for episode in second.episodes] == [
        (1, "Test Episode"), (2, "The second episode"),
    ]
    for episode in second.episodes:
        assert Path(episode["output"]).is_file()
        assert Path(episode["receipt"]).is_file()
        assert Path(episode["output"]).name == f"ep{episode['episode']:02d}.mp3"
    # `assemble_result` still describes the first episode, for readers that
    # predate splitting.
    assert second.assemble_result["output"] == second.episodes[0]["output"]

    text = run_mod.write_run_report(second, second.episode_root / "RUN_REPORT.md").read_text(encoding="utf-8")
    assert "### Episodes (2)" in text
    assert "The second episode" in text

    # Re-running with the splits unchanged is a cache hit that still reports
    # every episode.
    third = run_mod.run_episode(episode_yaml, config, **kwargs)
    assert third.assemble_stage.status == "cached"
    assert [episode["episode"] for episode in third.episodes] == [1, 2]
