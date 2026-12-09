"""Part F: a rerun must never silently delete a human's editing decisions.

The bug this file pins down happened on a real episode: editing
`ai_suggest.timeout_s` in a profile changed the digest the stage cache was
keyed on, so `run` re-ran every stage, `clean` produced a WAV with a new
digest, and `plan-pauses` overwrote plan.json with 19 fresh pause cuts --
deleting 38 accepted AI candidates, 3 manual cuts and a split, with no archive
to recover them from.

F1 `merge_replan`   -- replanning pauses keeps every other decision.
F2 `config_fingerprint` + `cache rekey` -- a stage is only invalidated by the
                       settings it reads, and an existing cache can be carried
                       onto the new keys without re-running anything.
F3 `migrate_plan`   -- a re-rendered clean WAV migrates the plan, never
                       discards it.
F4                  -- `clean` is deterministic, so F3 is a safety net rather
                       than a routine event.
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
import wave
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_autopilot import plan as plan_mod
from podcast_autopilot import run as run_mod
from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.cli import app
from podcast_autopilot.config import (
    AppConfig,
    AutopilotConfig,
    LoudnessConfig,
    PauseConfig,
    SpliceConfig,
    VoiceChainConfig,
)
from podcast_autopilot.ffmpeg import generate_synthetic_audio
from podcast_autopilot.pauses import build_pause_plan
from podcast_autopilot.plan import (
    EditPlan,
    MergeError,
    MigrationError,
    PlanItem,
    ProfileInfo,
    SourceInfo,
    SplitPoint,
    load_plan,
    make_identity_keep_plan,
    merge_replan,
    migrate_plan,
    save_plan,
)
from podcast_autopilot.server import create_app

runner = CliRunner()

# Everything but plan-pauses (and `audit`, which has no skip switch): these
# tests are about what the replanning stage does to plan.json, and running a
# transcription for that would add a minute per test for nothing.
SKIP_TO_PAUSES = {"probe", "clean", "transcribe", "plan-fillers", "plan-repeats", "autopilot", "apply"}
SR = 16000


def _write_wav(path: Path, blocks: list[tuple[str, float]], amplitude: int = 12000) -> None:
    """A mono WAV of alternating tone / digital-silence blocks.

    Real silence and real programme, so the pause planner finds exactly the
    cut the test is about; `amplitude` changes the bytes without changing the
    length, which is how these tests produce "the same recording, re-rendered".
    """
    frames = bytearray()
    for kind, seconds in blocks:
        count = int(SR * seconds)
        if kind == "silence":
            frames.extend(b"\0\0" * count)
        else:
            for index in range(count):
                frames.extend(struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 220 * index / SR))))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SR)
        output.writeframes(bytes(frames))


def _pause_config(target: float = 0.6) -> AppConfig:
    # An absolute threshold (the blocks are digital silence) and a removal
    # budget wide enough for a 3s pause inside a 9s file.
    return AppConfig(pauses=PauseConfig(noise="-50dB", target=target, max_removed_fraction=0.6))


@pytest.fixture
def part(tmp_path, monkeypatch):
    """A part whose clean WAV is tone / 3s silence / tone, ready to replan."""
    monkeypatch.setattr(run_mod, "_loudness_after_clean", lambda *a, **k: None)
    source = tmp_path / "voice.wav"
    generate_synthetic_audio(source, duration=1.0)
    parts_dir = tmp_path / "out" / "demo" / "parts"
    part_dir = parts_dir / "voice"
    part_dir.mkdir(parents=True)
    clean_wav = part_dir / "voice.clean.wav"
    _write_wav(clean_wav, [("tone", 3.0), ("silence", 3.0), ("tone", 3.0)])
    (part_dir / "voice.edited.wav").write_bytes(b"placeholder")
    # Only so `--skip transcribe` is satisfied; nothing here reads it.
    (part_dir / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    return source, parts_dir, part_dir, clean_wav


def _replan(source: Path, parts_dir: Path, config: AppConfig) -> run_mod.PartReport:
    return run_mod.run_part(
        source=source, parts_dir=parts_dir, config=config, profile_sha="legacy",
        model_size="small", skip=set(SKIP_TO_PAUSES), force=False, dry_run=False,
    )


def _plan_with(items: list[PlanItem], duration: float = 60.0, sha: str = "a" * 64,
               splits: list[SplitPoint] | None = None) -> EditPlan:
    return EditPlan(
        schema=plan_mod.SCHEMA_ID, created="2026-09-13T00:00:00+00:00",
        source=SourceInfo(path="x.wav", sha256=sha, duration=duration, sr=SR, channels=1),
        profile=ProfileInfo(name="default"), items=items, splits=list(splits or []),
    )


def _pause(id_: str, start: float, end: float) -> PlanItem:
    return PlanItem(id=id_, kind="cut", start=start, end=end, reason=f"pause {end - start:.2f}s -> 0.60s")


# --- F1: merge_replan ---------------------------------------------------------


def test_merge_replan_keeps_every_human_decision_and_retakes_the_pause_cuts():
    previous = _plan_with(
        [
            _pause("cut-0001", 1.0, 2.0),
            PlanItem(id="manual-0001", kind="cut", start=10.0, end=11.0, reason="manual", gain_db=-3.0,
                     splice=plan_mod.SpliceOverride(gap_ms=120.0)),
            PlanItem(id="ai-0007", kind="cut", start=20.0, end=21.0, reason="ai: tangent", mode="mute"),
            PlanItem(id="filler-0001", kind="filler", start=30.0, end=30.4, reason="filler", enabled=False),
            PlanItem(id="repeat-0001", kind="repeat", start=40.0, end=41.0, reason="repeat", enabled=True),
            PlanItem(id="protect-0001", kind="protect", start=50.0, end=51.0, reason="keep this"),
        ],
        splits=[SplitPoint(id="split-0001", at=45.0, title="Second half", episode=10)],
    )
    previous.render.crossfade_ms = 33
    fresh = _plan_with([_pause("cut-0001", 3.0, 4.0), _pause("cut-0002", 5.0, 6.0)])

    result = merge_replan(previous, fresh)
    items = {item.id: item for item in result.plan.items}

    assert [item.id for item in result.plan.items] == sorted(items, key=lambda i: items[i].start)
    assert set(items) == {"cut-0001", "cut-0002", "manual-0001", "ai-0007",
                          "filler-0001", "repeat-0001", "protect-0001"}
    assert (items["cut-0001"].start, items["cut-0001"].end) == (3.0, 4.0)
    assert items["manual-0001"].gain_db == -3.0 and items["manual-0001"].splice.gap_ms == 120.0
    assert items["ai-0007"].mode == "mute"
    assert items["filler-0001"].enabled is False and items["repeat-0001"].enabled is True
    assert [split.id for split in result.plan.splits] == ["split-0001"]
    assert result.plan.render.crossfade_ms == 33
    assert result.dropped_pauses == [] and result.dropped_proposals == []


def test_merge_replan_drops_a_pause_cut_that_collides_with_a_human_item():
    previous = _plan_with([
        PlanItem(id="manual-0001", kind="cut", start=3.5, end=4.5, reason="manual"),
        PlanItem(id="protect-0001", kind="protect", start=8.0, end=9.0, reason="keep"),
    ])
    fresh = _plan_with([_pause("cut-0001", 3.0, 4.0), _pause("cut-0002", 8.5, 8.8),
                        _pause("cut-0003", 20.0, 21.0)])

    result = merge_replan(previous, fresh)

    assert result.dropped_pauses == ["cut-0001", "cut-0002"]
    assert [item.id for item in result.plan.items] == ["manual-0001", "protect-0001", "cut-0003"]
    assert any("overlaps cut manual-0001" in note for note in result.notes)
    assert any("overlaps protect protect-0001" in note for note in result.notes)


def test_merge_replan_drops_a_pause_cut_that_would_swallow_a_split():
    previous = _plan_with([PlanItem(id="manual-0001", kind="cut", start=1.0, end=2.0, reason="manual")],
                          splits=[SplitPoint(id="split-0001", at=30.5)])
    fresh = _plan_with([_pause("cut-0001", 30.0, 31.0)])

    result = merge_replan(previous, fresh)

    assert result.dropped_pauses == ["cut-0001"]
    assert result.plan.splits[0].at == 30.5
    assert any("contains split split-0001" in note for note in result.notes)


def test_merge_replan_drops_a_proposal_the_new_pause_cuts_removed():
    previous = _plan_with([PlanItem(id="filler-0001", kind="filler", start=5.0, end=5.4, reason="filler")])
    fresh = _plan_with([_pause("cut-0001", 4.0, 6.0)])

    result = merge_replan(previous, fresh)

    assert result.dropped_proposals == ["filler-0001"]
    assert [item.id for item in result.plan.items] == ["cut-0001"]
    assert any("no keep span left" in note for note in result.notes)


def test_merge_replan_refuses_to_merge_across_a_different_source():
    previous = _plan_with([_pause("cut-0001", 1.0, 2.0)], sha="a" * 64)
    fresh = _plan_with([_pause("cut-0001", 2.0, 3.0)], sha="b" * 64)

    with pytest.raises(MergeError, match="migrate the plan first"):
        merge_replan(previous, fresh)


def test_replanning_pauses_keeps_manual_cuts_and_splits_and_archives_the_old_plan(part):
    source, parts_dir, part_dir, clean_wav = part
    _replan(source, parts_dir, _pause_config(target=0.6))
    plan_path = part_dir / "plan.json"
    first = load_plan(plan_path)
    assert [item.id for item in first.items] == ["cut-0001"]

    first.items.append(PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual: cough"))
    first.items.append(PlanItem(id="ai-0001", kind="cut", start=7.0, end=7.4, reason="ai: tangent", enabled=False))
    first.items.sort(key=lambda item: item.start)
    first.splits = [SplitPoint(id="split-0001", at=7.8, title="Second half", episode=2)]
    save_plan(first, plan_path)
    before = plan_path.read_bytes()

    # Only `pauses.target` changed: a different pause plan, the same audio.
    report = _replan(source, parts_dir, _pause_config(target=1.2))

    merged = load_plan(plan_path)
    ids = {item.id: item for item in merged.items}
    assert "manual-0001" in ids and "ai-0001" in ids
    assert ids["ai-0001"].enabled is False
    assert [split.id for split in merged.splits] == ["split-0001"]
    assert (ids["cut-0001"].start, ids["cut-0001"].end) != (first.items[1].start, first.items[1].end)
    assert audit_plan(merged, clean_wav).ok
    archived = part_dir / "editor-history" / f"{hashlib.sha256(before).hexdigest()}.json"
    assert archived.is_file() and archived.read_bytes() == before
    assert report.merge["kept_items"] == 2
    cached = json.loads((part_dir / "stage_cache.json").read_text(encoding="utf-8"))
    assert cached["plan-pauses"]["kept_items"] == 2


def test_replanning_reports_the_pause_cuts_it_dropped_for_human_items(part, tmp_path):
    source, parts_dir, part_dir, _clean = part
    _replan(source, parts_dir, _pause_config(target=0.6))
    plan_path = part_dir / "plan.json"
    plan = load_plan(plan_path)
    # A manual cut drawn straight through the silence the planner wants.
    plan.items = [PlanItem(id="manual-0001", kind="cut", start=3.2, end=5.8, reason="manual: dead air")]
    save_plan(plan, plan_path)

    report = _replan(source, parts_dir, _pause_config(target=1.2))

    assert report.merge["pauses_dropped"] == 1
    assert [item.id for item in load_plan(plan_path).items] == ["manual-0001"]
    run_report = run_mod.RunReport(episode_yaml=tmp_path / "demo.yaml", profile="default",
                                   profile_config_path=None, episode_root=tmp_path, parts=[report])
    text = run_mod.write_run_report(run_report, tmp_path / "RUN_REPORT.md").read_text(encoding="utf-8")
    assert "pauses dropped for human items: 1" in text


def test_a_replan_that_fails_the_audit_leaves_the_saved_plan_untouched(part, monkeypatch):
    source, parts_dir, part_dir, _clean = part
    _replan(source, parts_dir, _pause_config(target=0.6))
    plan_path = part_dir / "plan.json"
    plan = load_plan(plan_path)
    plan.items.append(PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual"))
    plan.items.sort(key=lambda item: item.start)
    save_plan(plan, plan_path)
    before = plan_path.read_bytes()

    real_merge = plan_mod.merge_replan

    def broken_merge(previous, fresh):
        result = real_merge(previous, fresh)
        result.plan.items[0].end = result.plan.source.duration + 5.0  # out of bounds
        return result

    monkeypatch.setattr(run_mod.plan_mod, "merge_replan", broken_merge)
    with pytest.raises(run_mod.RunError, match="left untouched"):
        _replan(source, parts_dir, _pause_config(target=1.2))
    assert plan_path.read_bytes() == before


# --- F2: per-stage config fingerprints ---------------------------------------


def test_changing_the_ai_timeout_changes_no_stage_fingerprint():
    before = AppConfig(ai_suggest_timeout_s=120.0)
    after = AppConfig(ai_suggest_timeout_s=600.0)
    assert all(run_mod.config_fingerprint(stage, before) == run_mod.config_fingerprint(stage, after)
               for stage in run_mod.ALL_STAGES)


# Every setting any stage reads, and the exact set of stages it must move.
# Read this as the contract in both directions: a stage missing from a row is
# a stage that would go on serving a cached output the new setting changes
# (the Part F review found `splice` missing from `autopilot` and `ffmpeg_path`
# missing from `apply` that way), and a stage appearing in a row it does not
# belong to is 13 minutes of transcription for nothing.
SETTING_TO_STAGES: list[tuple[str, AppConfig, set[str]]] = [
    ("denoise_engine", AppConfig(denoise_engine="afftdn"), {"clean"}),
    ("voice_chain", AppConfig(voice_chain=VoiceChainConfig(highpass_hz=120.0)), {"clean"}),
    ("loudness.preset", AppConfig(loudness=LoudnessConfig(preset="music")),
     {"clean", "plan-pauses", "audit", "apply", "assemble"}),
    ("loudness_target_i", AppConfig(loudness_target_i=-14.0),
     {"clean", "plan-pauses", "audit", "apply", "assemble"}),
    ("ffmpeg_path", AppConfig(ffmpeg_path="C:/x/ffmpeg.exe"),
     {"clean", "audit", "apply", "assemble"}),
    ("pauses.target", AppConfig(pauses=PauseConfig(target=1.5)), {"plan-pauses"}),
    ("profile_name", AppConfig(profile_name="loud"), {"plan-pauses"}),
    ("whisper_model_size", AppConfig(whisper_model_size="medium"), {"transcribe"}),
    ("whisper_language", AppConfig(whisper_language="zh"), {"transcribe"}),
    ("filler_words", AppConfig(filler_words=["um"]), {"plan-fillers"}),
    ("filler_min_probability", AppConfig(filler_min_probability=0.9), {"plan-fillers"}),
    ("filler_pause_threshold_s", AppConfig(filler_pause_threshold_s=0.5), {"plan-fillers"}),
    ("filler_pre_roll_s", AppConfig(filler_pre_roll_s=0.4), {"plan-fillers"}),
    ("filler_post_roll_s", AppConfig(filler_post_roll_s=0.4), {"plan-fillers"}),
    ("filler_carve_padding_start_s", AppConfig(filler_carve_padding_start_s=0.05),
     {"plan-fillers", "autopilot", "audit", "apply"}),
    ("filler_carve_padding_end_s", AppConfig(filler_carve_padding_end_s=0.05),
     {"plan-fillers", "autopilot", "audit", "apply"}),
    ("repeat_min_similarity", AppConfig(repeat_min_similarity=0.9), {"plan-repeats"}),
    ("repeat_window_s", AppConfig(repeat_window_s=30.0), {"plan-repeats"}),
    ("repeat_min_chars", AppConfig(repeat_min_chars=12), {"plan-repeats"}),
    ("autopilot.mode", AppConfig(autopilot=AutopilotConfig(mode="full")), {"autopilot"}),
    ("ai_suggest_proposer", AppConfig(ai_suggest_proposer="claude"), {"autopilot"}),
    ("ai_suggest_command", AppConfig(ai_suggest_command=["echo"]), {"autopilot"}),
    ("ai_suggest_reviewers", AppConfig(ai_suggest_reviewers={"codex": ["review"]}), {"autopilot"}),
    ("splice.silence_db", AppConfig(splice=SpliceConfig(silence_db="-40dB")),
     {"autopilot", "audit", "apply"}),
    ("splice.enabled", AppConfig(splice=SpliceConfig(enabled=False)),
     {"autopilot", "audit", "apply"}),
    ("ai_suggest_timeout_s", AppConfig(ai_suggest_timeout_s=600.0), set()),
]


@pytest.mark.parametrize("name,config,stages", SETTING_TO_STAGES, ids=[row[0] for row in SETTING_TO_STAGES])
def test_each_stage_is_invalidated_by_exactly_the_settings_it_reads(name, config, stages):
    base = AppConfig()
    moved = {stage for stage in run_mod.ALL_STAGES
             if run_mod.config_fingerprint(stage, config) != run_mod.config_fingerprint(stage, base)}
    assert moved == stages, f"{name}: missing {stages - moved}, unexpected {moved - stages}"


def test_changing_the_ai_timeout_keeps_the_pause_plan_and_every_stage_cached(part):
    source, parts_dir, part_dir, _clean = part
    _replan(source, parts_dir, _pause_config())
    plan_path = part_dir / "plan.json"
    plan = load_plan(plan_path)
    plan.items.append(PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual"))
    plan.items.sort(key=lambda item: item.start)
    save_plan(plan, plan_path)
    before = plan_path.read_bytes()

    config = _pause_config()
    config.ai_suggest_timeout_s = 600.0
    report = _replan(source, parts_dir, config)

    assert {stage.name: stage.status for stage in report.stages}["plan-pauses"] == "cached"
    assert plan_path.read_bytes() == before


def _episode(tmp_path: Path) -> Path:
    generate_synthetic_audio(tmp_path / "part1.wav", duration=3.0)
    episode_yaml = tmp_path / "episode.yaml"
    episode_yaml.write_text(yaml.safe_dump({"title": "T", "episode": 1, "parts": ["part1.wav"]}), encoding="utf-8")
    return episode_yaml


def _statuses(report: run_mod.RunReport) -> dict[str, str]:
    statuses = {stage.name: stage.status for stage in report.parts[0].stages}
    statuses["assemble"] = report.assemble_stage.status if report.assemble_stage else "absent"
    return statuses


def test_cache_rekey_carries_a_legacy_cache_onto_the_new_fingerprints(tmp_path: Path):
    episode_yaml = _episode(tmp_path)
    config = AppConfig()
    out_dir = tmp_path / "out"
    run_mod.run_episode(episode_yaml, config, profile_name="default", profile_config_path=None,
                        model_size="small", out_dir=out_dir)

    # What every cache on disk looks like before Part F2: one digest of the
    # whole profile file, shared by every stage. It has to be the digest of the
    # profile *as it stands* -- that is what proves the settings have not moved
    # since, and rekey now refuses anything else (Part F review H2).
    legacy = run_mod._profile_sha256(None)
    caches = [out_dir / "episode" / "parts" / "part1" / "stage_cache.json",
              out_dir / "episode" / "assemble_cache.json"]
    for path in caches:
        data = json.loads(path.read_text(encoding="utf-8"))
        for record in data.values():
            record["profile_sha256"] = legacy
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    stale = _statuses(run_mod.run_episode(episode_yaml, config, profile_name="default", profile_config_path=None,
                                          model_size="small", out_dir=out_dir, dry_run=True))
    assert set(stale.values()) == {"planned"}

    summary = run_mod.rekey_stage_caches(episode_yaml, config, out_dir=out_dir)
    assert summary["rekeyed"] == len(run_mod.ALL_STAGES), summary

    after = _statuses(run_mod.run_episode(episode_yaml, config, profile_name="default", profile_config_path=None,
                                          model_size="small", out_dir=out_dir, dry_run=True))
    assert set(after.values()) == {"cached"}, after


def test_cache_rekey_command_reports_what_it_rewrote(tmp_path: Path, monkeypatch):
    episode_yaml = _episode(tmp_path)
    monkeypatch.chdir(tmp_path)
    run_mod.run_episode(episode_yaml, AppConfig(), profile_name="default", profile_config_path=None,
                        model_size="small", out_dir=tmp_path / "out")
    cache_path = tmp_path / "out" / "episode" / "parts" / "part1" / "stage_cache.json"
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    legacy = run_mod._profile_sha256(None)  # no profiles/ under tmp_path
    for record in data.values():
        record["profile_sha256"] = legacy
    cache_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    result = runner.invoke(app, ["cache", "rekey", str(episode_yaml), "--out-dir", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output.strip().splitlines()[-1])["rekeyed"] == len(run_mod.STAGE_ORDER)
    rekeyed = json.loads(cache_path.read_text(encoding="utf-8"))
    assert all(record["profile_sha256"] != legacy for record in rekeyed.values())


# --- F3: migrating a plan onto a re-rendered clean WAV ------------------------


def test_migrate_plan_keeps_every_item_and_split_on_the_new_digest(part):
    _source, _parts_dir, part_dir, clean_wav = part
    plan = build_pause_plan(clean_wav, _pause_config())
    plan.items.append(PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual"))
    plan.items.sort(key=lambda item: item.start)
    plan.splits = [SplitPoint(id="split-0001", at=7.8, title="Second half", episode=2)]
    old_sha = plan.source.sha256

    _write_wav(clean_wav, [("tone", 3.0), ("silence", 3.0), ("tone", 3.0)], amplitude=9000)
    new_source = run_mod.source_info_for(clean_wav, _pause_config())
    assert new_source.sha256 != old_sha and new_source.duration == plan.source.duration

    migrated = migrate_plan(plan, new_source, clean_wav)

    assert [item.id for item in migrated.items] == [item.id for item in plan.items]
    assert [split.id for split in migrated.splits] == ["split-0001"]
    assert migrated.source.sha256 == new_source.sha256
    assert all(item.provenance == f"migrated_from:{old_sha[:12]}" for item in migrated.items)
    assert audit_plan(migrated, clean_wav).ok
    assert "provenance" in plan_mod.plan_document(migrated)["items"][0]


def test_migrate_plan_refuses_audio_of_a_different_length(part):
    _source, _parts_dir, part_dir, clean_wav = part
    plan = build_pause_plan(clean_wav, _pause_config())
    plan_path = part_dir / "plan.json"
    save_plan(plan, plan_path)
    before = plan_path.read_bytes()

    _write_wav(clean_wav, [("tone", 3.0), ("silence", 3.0), ("tone", 4.0)])
    new_source = run_mod.source_info_for(clean_wav, _pause_config())

    with pytest.raises(MigrationError, match="differs by"):
        migrate_plan(plan, new_source, clean_wav)
    assert plan_path.read_bytes() == before


def test_a_re_rendered_clean_wav_migrates_the_plan_instead_of_rebuilding_it(part):
    source, parts_dir, part_dir, clean_wav = part
    _replan(source, parts_dir, _pause_config())
    plan_path = part_dir / "plan.json"
    plan = load_plan(plan_path)
    plan.items.append(PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual: cough"))
    plan.items.sort(key=lambda item: item.start)
    plan.splits = [SplitPoint(id="split-0001", at=7.8, title="Second half", episode=2)]
    save_plan(plan, plan_path)
    old_source_sha = plan.source.sha256
    before = plan_path.read_bytes()

    # `clean` re-rendered: same programme, same length, different bytes.
    _write_wav(clean_wav, [("tone", 3.0), ("silence", 3.0), ("tone", 3.0)], amplitude=9000)
    report = _replan(source, parts_dir, _pause_config())

    migrated = load_plan(plan_path)
    assert migrated.source.sha256 == sha256_of_file(clean_wav)
    assert "manual-0001" in {item.id for item in migrated.items}
    assert [split.id for split in migrated.splits] == ["split-0001"]
    assert report.migrated["from"] == old_source_sha
    archive = part_dir / "editor-history" / f"{hashlib.sha256(before).hexdigest()}.json"
    assert archive.read_bytes() == before


def test_a_re_rendered_clean_wav_of_another_length_fails_the_run(part):
    source, parts_dir, part_dir, clean_wav = part
    _replan(source, parts_dir, _pause_config())
    plan_path = part_dir / "plan.json"
    before = plan_path.read_bytes()

    _write_wav(clean_wav, [("tone", 3.0), ("silence", 3.0), ("tone", 4.0)])

    with pytest.raises(run_mod.RunError, match="was left untouched"):
        _replan(source, parts_dir, _pause_config())
    assert plan_path.read_bytes() == before


def test_plan_migrate_command_restores_an_archived_version(part, tmp_path, monkeypatch):
    source, parts_dir, part_dir, clean_wav = part
    episode_yaml = tmp_path / "out" / "demo.yaml"
    episode_yaml.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": [str(source)]}), encoding="utf-8")
    _replan(source, parts_dir, _pause_config())
    plan_path = part_dir / "plan.json"

    # The plan a human had before something overwrote it, archived by hand the
    # way `save_plan_with_history` would have.
    wanted = load_plan(plan_path)
    wanted.items.append(PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual: cough"))
    wanted.items.sort(key=lambda item: item.start)
    wanted.splits = [SplitPoint(id="split-0001", at=7.8, title="Second half", episode=2)]
    raw = json.dumps(plan_mod.plan_document(wanted), indent=2).encode("utf-8")
    history = part_dir / "editor-history"
    history.mkdir(exist_ok=True)
    revision = hashlib.sha256(raw).hexdigest()
    (history / f"{revision}.json").write_bytes(raw)
    _write_wav(clean_wav, [("tone", 3.0), ("silence", 3.0), ("tone", 3.0)], amplitude=9000)

    result = runner.invoke(app, ["plan", "migrate", str(episode_yaml), "--part", "voice",
                                 "--from", revision[:8], "--out-dir", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output.strip().splitlines()[-1])
    assert payload["items"] == len(wanted.items) and payload["splits"] == 1
    restored = load_plan(plan_path)
    assert "manual-0001" in {item.id for item in restored.items}
    assert restored.source.sha256 == sha256_of_file(clean_wav)
    assert runner.invoke(app, ["plan", "migrate", str(episode_yaml), "--part", "voice",
                               "--from", "0" * 8, "--out-dir", str(tmp_path / "out")]).exit_code == 1


@pytest.fixture
def editor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}),
                                        encoding="utf-8")
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    audio = directory / "voice.clean.wav"
    _write_wav(audio, [("tone", 10.0)])
    plan = make_identity_keep_plan(
        SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=10.0, sr=SR, channels=1),
        ProfileInfo(name="default"), "2026-09-13")
    save_plan(plan, directory / "plan.json")
    app_ = create_app(tmp_path)
    with TestClient(app_) as client:
        yield client, "/api/episodes/demo/parts/voice/editor", directory, app_.state.job_manager


def test_migrate_endpoint_moves_the_plan_onto_the_re_rendered_audio(editor):
    client, url, directory, manager = editor
    audio = directory / "voice.clean.wav"
    _write_wav(audio, [("tone", 10.0)], amplitude=9000)

    response = client.post(url + "/migrate", json={})

    assert response.status_code == 200, response.text
    assert response.json()["plan"]["source"]["sha256"] == sha256_of_file(audio)
    assert client.get(url).status_code == 200


def test_migrate_endpoint_refuses_a_bad_revision_and_a_different_length(editor):
    client, url, directory, manager = editor
    assert client.post(url + "/migrate", json={"from_revision": "nope"}).status_code == 422
    assert client.post(url + "/migrate", json={"from_revision": "0" * 64}).status_code == 404

    audio = directory / "voice.clean.wav"
    raw = (directory / "plan.json").read_bytes()
    _write_wav(audio, [("tone", 12.0)])
    refused = client.post(url + "/migrate", json={})
    assert refused.status_code == 422 and "differs by" in refused.text
    assert (directory / "plan.json").read_bytes() == raw


def test_migrate_endpoint_is_409_while_the_episode_is_busy(editor):
    client, url, _directory, manager = editor
    with manager.edit_episode("demo"):
        assert client.post(url + "/migrate", json={}).status_code == 409


# --- F4: is `clean` deterministic? -------------------------------------------


@pytest.mark.parametrize("engine", ["afftdn", "noisereduce"])
def test_clean_audio_renders_the_same_bytes_twice(tmp_path: Path, engine: str):
    """If this ever fails, F3's migration stops being a safety net and starts
    being a step every rerun needs (see docs/PART-F-SPEC.md, F4)."""
    from podcast_autopilot import voice_chain as voice_chain_mod

    if engine == "noisereduce":
        pytest.importorskip("noisereduce")
    source = tmp_path / "take.wav"
    generate_synthetic_audio(source, duration=3.0)
    config = AppConfig(denoise_engine=engine)

    digests = []
    for index in ("a", "b"):
        out_dir = tmp_path / index
        output, _receipt = voice_chain_mod.clean_audio(source, out_dir, config)
        digests.append(sha256_of_file(output))
    assert digests[0] == digests[1]


# --- Part F review fixes (2026-09-14) ----------------------------------------
#
# One test per finding in `ops/reports/2026-09-14-review-part-f.md`. Each is
# written to go red against the code as it was, not merely to pass now.


def _write_stereo_wav(path: Path, seconds: float, amplitude: int = 12000) -> None:
    """The same programme, same length, two channels -- what commit 782a80c's
    stereo-preserving voice chain did to EP5's clean WAV."""
    frames = bytearray()
    for index in range(int(SR * seconds)):
        sample = struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 220 * index / SR)))
        frames.extend(sample * 2)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(SR)
        output.writeframes(bytes(frames))


def _write_ai_archive(folder: Path, fingerprint: str, source_hash: str, key: str, payload: list) -> None:
    """One AI archive family (latest pointer + one content-addressed run)."""
    folder.mkdir(parents=True, exist_ok=True)
    record = {
        "ok": True,
        key: payload,
        "source_hash": source_hash,
        "provenance": {"schema": "podcast-autopilot.ai-run/v1", "profile": "default",
                       "completed_at": "2026-09-11T06:15:38+00:00",
                       "input_fingerprint": fingerprint},
    }
    raw = json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8")
    (folder / f"{fingerprint}.json").write_bytes(raw)
    runs = folder / "runs" / fingerprint
    runs.mkdir(parents=True, exist_ok=True)
    (runs / f"{hashlib.sha256(raw).hexdigest()}.json").write_bytes(raw)


# H1: a keep left behind by a human's carve is part of the partition ----------


def test_merge_replan_carves_the_keeps_a_human_split_instead_of_overlapping_them():
    """The exact repro from the review: one cut drawn on an identity keep, then
    a replan. Before the fix the merged plan contained `keep-0001-b [2, 9)` and
    `cut-0001 [5, 7)` at the same time, which `audit_plan` rejects -- so every
    later run of the episode failed until a human edited plan.json."""
    previous = _plan_with([
        PlanItem(id="keep-0001-a", kind="keep", start=0.0, end=1.0, reason="no cuts found"),
        PlanItem(id="manual-0001", kind="cut", start=1.0, end=2.0, reason="manual: cough"),
        PlanItem(id="keep-0001-b", kind="keep", start=2.0, end=9.0, reason="no cuts found"),
    ], duration=9.0)
    fresh = _plan_with([_pause("cut-0001", 5.0, 7.0)], duration=9.0)

    result = merge_replan(previous, fresh)
    spans = [(item.id, item.start, item.end) for item in result.plan.items
             if item.kind in ("keep", "cut", "fade")]

    assert result.dropped_pauses == []
    assert ("cut-0001", 5.0, 7.0) in spans
    assert all(a[2] <= b[1] for a, b in zip(spans, spans[1:])), spans
    assert {"keep-0001-b-a", "keep-0001-b-b"} <= {item.id for item in result.plan.items}


def test_replanning_over_a_carved_identity_keep_stays_auditable_twice(part):
    source, parts_dir, part_dir, clean_wav = part
    plan_path = part_dir / "plan.json"
    info = run_mod.source_info_for(clean_wav, _pause_config())
    identity = EditPlan(
        schema=plan_mod.SCHEMA_ID, created="2026-09-14T00:00:00+00:00", source=info,
        profile=ProfileInfo(name="default"),
        items=[PlanItem(id="keep-0001", kind="keep", start=0.0, end=info.duration,
                        reason="no cuts found")])
    # One manual cut drawn on it, through the same carve the editor uses.
    identity.items = sorted(
        [*plan_mod.carve_for_cut(identity.items, 1.0, 1.5),
         PlanItem(id="manual-0001", kind="cut", start=1.0, end=1.5, reason="manual: cough")],
        key=lambda item: item.start)
    assert {"keep-0001-a", "keep-0001-b"} <= {item.id for item in identity.items}
    save_plan(identity, plan_path)

    _replan(source, parts_dir, _pause_config(target=0.6))
    first = load_plan(plan_path)
    assert audit_plan(first, clean_wav).ok
    assert any(plan_mod.is_pause_item(item) for item in first.items)

    _replan(source, parts_dir, _pause_config(target=1.2))
    second = load_plan(plan_path)
    assert audit_plan(second, clean_wav).ok
    assert "manual-0001" in {item.id for item in second.items}


# H2: rekey may not carry a cache across a settings change --------------------


def test_cache_rekey_refuses_a_stage_whose_settings_changed(tmp_path: Path):
    episode_yaml = _episode(tmp_path)
    profile = tmp_path / "default.yaml"
    profile.write_text(yaml.safe_dump({"pauses": {"target": 0.6}}), encoding="utf-8")
    out_dir = tmp_path / "out"
    before = AppConfig(pauses=PauseConfig(target=0.6))
    run_mod.run_episode(episode_yaml, before, profile_name="default", profile_config_path=profile,
                        model_size="small", out_dir=out_dir)

    cache_path = out_dir / "episode" / "parts" / "part1" / "stage_cache.json"
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    for record in data.values():  # a pre-Part-F2 cache: one digest of the whole file
        record["profile_sha256"] = run_mod._profile_sha256(profile)
    cache_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # The user edits a setting plan-pauses really reads, then runs `cache rekey`
    # the way the README used to suggest.
    profile.write_text(yaml.safe_dump({"pauses": {"target": 1.5}}), encoding="utf-8")
    after = AppConfig(pauses=PauseConfig(target=1.5))
    summary = run_mod.rekey_stage_caches(episode_yaml, after, out_dir=out_dir, config_path=profile)

    assert summary["parts"][0]["stages"]["plan-pauses"] == "settings-changed", summary
    statuses = _statuses(run_mod.run_episode(episode_yaml, after, profile_name="default",
                                             profile_config_path=profile, model_size="small",
                                             out_dir=out_dir, dry_run=True))
    assert statuses["plan-pauses"] == "planned", statuses


# H3: re-running the proposal stages keeps every per-item override ------------


def test_merge_filler_items_keeps_a_muted_filler_muted():
    from podcast_autopilot.transcribe import merge_filler_items

    existing = PlanItem(id="filler-0001", kind="filler", start=5.0, end=5.4, reason="filler:um p=0.90",
                        mode="mute", gain_db=-6.0, fade_in_s=0.01,
                        splice=plan_mod.SpliceOverride(gap_ms=150.0), provenance="migrated_from:0f3af588ad6a")

    merged = merge_filler_items([existing], [{"start": 5.02, "end": 5.42, "word": "um", "probability": 0.9}])

    item = next(it for it in merged if it.id == "filler-0001")
    assert (item.mode, item.gain_db, item.fade_in_s) == ("mute", -6.0, 0.01)
    assert item.splice is not None and item.splice.gap_ms == 150.0
    assert item.provenance == "migrated_from:0f3af588ad6a"
    assert (item.start, item.end) == (5.02, 5.42)  # the span still follows the detector


def test_merge_repeat_items_keeps_a_muted_repeat_muted():
    from podcast_autopilot.redundancy import merge_repeat_items

    existing = PlanItem(id="repeat-0001", kind="repeat", start=5.0, end=6.0, reason="repeat:0.90",
                        enabled=True, mode="mute", gain_db=-3.0,
                        splice=plan_mod.SpliceOverride(gap_ms=90.0))

    merged = merge_repeat_items([existing], [{"start": 5.05, "end": 6.05, "similarity": 0.91}])

    item = next(it for it in merged if it.id == "repeat-0001")
    assert (item.mode, item.gain_db, item.enabled) == ("mute", -3.0, True)
    assert item.splice is not None and item.splice.gap_ms == 90.0
    assert (item.start, item.end) == (5.05, 6.05)


# M3: the AI evidence follows the plan onto the new digest --------------------


def test_migrating_a_plan_carries_the_ai_evidence_onto_the_new_fingerprint(editor):
    client, url, directory, _manager = editor
    (directory / "transcript.json").write_text('{"segments": [{"start": 0, "end": 1, "text": "hi"}]}',
                                               encoding="utf-8")
    old_sha = load_plan(directory / "plan.json").source.sha256
    # EP5's real situation: the transcript was regenerated too, so the old
    # fingerprint cannot be recomputed -- only the archive's own `source_hash`
    # identifies the family.
    stale = "ab" * 32
    _write_ai_archive(directory / "ai-suggestions", stale, old_sha, "suggestions",
                      [{"start": 1.0, "end": 1.4, "reason": "ai: filler", "decision": "accept"}])
    _write_ai_archive(directory / "editorial", stale, old_sha, "marks",
                      [{"start": 1.0, "end": 1.4, "kind": "cut", "reason": "filler", "severity": 1}])
    _write_wav(directory / "voice.clean.wav", [("tone", 10.0)], amplitude=9000)

    response = client.post(url + "/migrate", json={})

    assert response.status_code == 200, response.text
    evidence = response.json()["evidence"]
    assert evidence["suggestions"]["status"] == "migrated", evidence
    assert evidence["editorial"]["status"] == "migrated", evidence

    saved = client.get("/api/episodes/demo/parts/voice/plan/ai-suggest")
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["suggestions"]) == 1
    assert saved.json()["provenance"]["migrated_from"]["source_hash"] == old_sha
    assert saved.json()["source_hash"] == load_plan(directory / "plan.json").source.sha256

    editorial = client.get(url + "/editorial")
    assert editorial.status_code == 200 and len(editorial.json()["marks"]) == 1
    runs = client.get(url + "/editorial/runs")
    assert runs.status_code == 200
    assert runs.json()["total"] == 2 and all(row["readable"] for row in runs.json()["runs"])
    # The old archives are never deleted.
    assert (directory / "ai-suggestions" / f"{stale}.json").is_file()


def test_migrating_ai_evidence_never_overwrites_an_archive_already_there(tmp_path: Path):
    from podcast_autopilot import autopilot as autopilot_mod

    part_dir = tmp_path / "voice"
    part_dir.mkdir()
    (part_dir / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    old_sha, new_sha = "1" * 64, "2" * 64
    fingerprint = autopilot_mod.input_fingerprint(part_dir, "default", new_sha)
    _write_ai_archive(part_dir / "ai-suggestions", "ab" * 32, old_sha, "suggestions", [{"start": 0.0, "end": 1.0}])
    _write_ai_archive(part_dir / "ai-suggestions", fingerprint, new_sha, "suggestions", [])
    before = (part_dir / "ai-suggestions" / f"{fingerprint}.json").read_bytes()

    result = autopilot_mod.migrate_ai_evidence(part_dir, "default", old_sha, new_sha)

    assert result["suggestions"]["status"] == "already-present"
    assert result["editorial"]["status"] == "nothing-to-migrate"
    assert (part_dir / "ai-suggestions" / f"{fingerprint}.json").read_bytes() == before


# M4: migrate is a write like any other --------------------------------------


def test_migrate_endpoint_refuses_a_revision_that_is_not_the_one_on_disk(editor):
    client, url, directory, _manager = editor
    _write_wav(directory / "voice.clean.wav", [("tone", 10.0)], amplitude=9000)
    before = (directory / "plan.json").read_bytes()

    stale = client.post(url + "/migrate", json={"revision": "0" * 64})

    assert stale.status_code == 409
    assert (directory / "plan.json").read_bytes() == before
    current = hashlib.sha256(before).hexdigest()
    assert client.post(url + "/migrate", json={"revision": current}).status_code == 200


def test_save_plan_with_history_refuses_to_discard_a_protected_region(tmp_path: Path):
    path = tmp_path / "plan.json"
    keep = PlanItem(id="keep-0001", kind="keep", start=0.0, end=60.0, reason="keep")
    protect = PlanItem(id="protect-0001", kind="protect", start=5.0, end=6.0, reason="do not cut")
    save_plan(_plan_with([keep, protect]), path)
    revision = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(ValueError, match="protected regions"):
        plan_mod.save_plan_with_history(path, revision, _plan_with([keep]))
    assert hashlib.sha256(path.read_bytes()).hexdigest() == revision

    # Disabling one is a decision the editor offers, and still goes through.
    disabled = protect.model_copy(update={"enabled": False})
    plan_mod.save_plan_with_history(path, revision, _plan_with([keep, disabled]))
    assert load_plan(path).items[1].enabled is False


# L1/L2/L4/L5/L7 -------------------------------------------------------------


def test_merge_replan_takes_the_fresh_delivery_targets_and_keeps_the_human_crossfade():
    previous = _plan_with([_pause("cut-0001", 1.0, 2.0)])
    previous.render.crossfade_ms = 33
    fresh = _plan_with([_pause("cut-0001", 3.0, 4.0)])
    fresh.render.loudness_target_i = -14.0
    fresh.render.loudness_target_tp = -2.0

    merged = merge_replan(previous, fresh).plan

    assert merged.render.crossfade_ms == 33
    assert (merged.render.loudness_target_i, merged.render.loudness_target_tp) == (-14.0, -2.0)


def test_a_renamed_pause_cut_does_not_accumulate_across_replans():
    """L2: the rename used to produce `cut-0001-r2`, which no longer matched
    `is_pause_item` -- so every later replan kept it *and* added another."""
    previous = _plan_with([PlanItem(id="cut-0001", kind="cut", start=10.0, end=11.0, reason="manual: cough")])

    first = merge_replan(previous, _plan_with([_pause("cut-0001", 1.0, 2.0)])).plan
    renamed = next(item for item in first.items if item.id != "cut-0001")
    assert renamed.id == "cut-0001-b" and plan_mod.is_pause_item(renamed)

    second = merge_replan(first, _plan_with([_pause("cut-0001", 3.0, 4.0)])).plan
    assert len(second.items) == 2, [item.id for item in second.items]
    assert {item.id for item in second.items} == {"cut-0001", "cut-0001-b"}


def test_plan_migrate_refuses_a_from_argument_that_is_not_a_revision(part, tmp_path):
    source, parts_dir, part_dir, clean_wav = part
    episode_yaml = tmp_path / "out" / "demo.yaml"
    episode_yaml.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": [str(source)]}),
                            encoding="utf-8")
    _replan(source, parts_dir, _pause_config())
    history = part_dir / "editor-history"
    history.mkdir(exist_ok=True)
    raw = (part_dir / "plan.json").read_bytes()
    (history / f"{hashlib.sha256(raw).hexdigest()}.json").write_bytes(raw)

    for bad in ("", ".json", "abc"):
        result = runner.invoke(app, ["plan", "migrate", str(episode_yaml), "--part", "voice",
                                     "--from", bad, "--out-dir", str(tmp_path / "out")])
        assert result.exit_code == 1, (bad, result.output)
        assert "at least 8 hex characters" in result.output


def test_a_migrate_with_nothing_to_do_leaves_the_plan_byte_for_byte(editor):
    client, url, directory, _manager = editor
    before = (directory / "plan.json").read_bytes()

    response = client.post(url + "/migrate", json={})

    assert response.status_code == 200, response.text
    assert response.json()["no_op"] is True
    assert (directory / "plan.json").read_bytes() == before
    assert not (directory / "editor-history").exists()


def test_a_stereo_re_render_of_the_same_length_is_reported_as_a_format_change(part):
    source, parts_dir, part_dir, clean_wav = part
    _replan(source, parts_dir, _pause_config())
    assert load_plan(part_dir / "plan.json").source.channels == 1

    _write_stereo_wav(clean_wav, 9.0)
    report = _replan(source, parts_dir, _pause_config())

    assert report.migrated["format_changed"] is True
    assert load_plan(part_dir / "plan.json").source.channels == 2


def test_plan_migrate_evidence_repairs_a_plan_migrated_by_an_older_build(part, tmp_path, monkeypatch):
    """EP5's real state: the plan was already migrated, so `plan migrate` has
    nothing left to do, but the AI archives are still under the old digest."""
    from podcast_autopilot import autopilot as autopilot_mod

    source, parts_dir, part_dir, clean_wav = part
    episode_yaml = tmp_path / "out" / "demo.yaml"
    episode_yaml.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": [str(source)]}),
                            encoding="utf-8")
    _replan(source, parts_dir, _pause_config())
    plan_path = part_dir / "plan.json"
    plan = load_plan(plan_path)
    old_sha = "3" * 64
    plan.items = [item.model_copy(update={"provenance": f"migrated_from:{old_sha[:12]}"})
                  for item in plan.items]
    save_plan(plan, plan_path)
    _write_ai_archive(part_dir / "ai-suggestions", "cd" * 32, old_sha, "suggestions",
                      [{"start": 1.0, "end": 1.4, "reason": "ai: filler"}])

    dry = runner.invoke(app, ["plan", "migrate-evidence", str(episode_yaml), "--part", "voice",
                              "--out-dir", str(tmp_path / "out"), "--dry-run"])
    assert dry.exit_code == 0, dry.output
    payload = json.loads(dry.output.strip().splitlines()[-1])
    assert payload["from"] == old_sha[:12]
    assert payload["evidence"]["suggestions"]["status"] == "would-migrate"
    fingerprint = payload["evidence"]["fingerprint"]
    assert not (part_dir / "ai-suggestions" / f"{fingerprint}.json").exists()

    result = runner.invoke(app, ["plan", "migrate-evidence", str(episode_yaml), "--part", "voice",
                                 "--out-dir", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output.strip().splitlines()[-1])["evidence"]["suggestions"]["status"] == "migrated"
    assert autopilot_mod.load_archived_suggestions(part_dir, "default", plan.source.sha256) != []


def test_resolve_archived_source_refuses_a_prefix_that_is_not_one_family(tmp_path: Path):
    from podcast_autopilot import autopilot as autopilot_mod

    part_dir = tmp_path / "voice"
    part_dir.mkdir()
    (part_dir / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    first, second = "abcdef012345" + "0" * 52, "abcdef012345" + "1" * 52
    _write_ai_archive(part_dir / "ai-suggestions", "aa" * 32, first, "suggestions", [])
    _write_ai_archive(part_dir / "editorial", "bb" * 32, second, "marks", [])

    assert autopilot_mod.resolve_archived_source(part_dir, "abcdef0123450") == first
    with pytest.raises(ValueError, match="matches 2 archived sources"):
        autopilot_mod.resolve_archived_source(part_dir, "abcdef01")
    with pytest.raises(ValueError, match="at least 8 hex characters"):
        autopilot_mod.resolve_archived_source(part_dir, "abc")
    with pytest.raises(ValueError, match="no AI archive"):
        autopilot_mod.resolve_archived_source(part_dir, "f" * 12)
