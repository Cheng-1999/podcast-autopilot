from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
import yaml

from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.autopilot import (
    AutopilotError,
    is_declined_key,
    load_archived_suggestions,
    normalize_declined,
    range_key,
    read_record,
    record_declined,
    run_autopilot,
    suggestion_archive_path,
    write_record,
)
from podcast_autopilot.config import AppConfig, AutopilotConfig, AutopilotConfigError, load_config
from podcast_autopilot.plan import SCHEMA_ID, EditPlan, PlanItem, ProfileInfo, SourceInfo, carve_for_cut

DURATION = 100.0


def _write_wav(path: Path, seconds: float = DURATION, sr: int = 16000) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sr)
        output.writeframes(b"\0\0" * int(sr * seconds))


def _config(**policy) -> AppConfig:
    """A tiering policy with the splice-quality guard off unless asked for.

    The guard (D1) is a second, independent gate: it reads the *sound* of the
    predicted join, not the proposal's provenance or confidence. These fixtures
    are digital silence, so leaving it on here would demote every candidate for
    a reason none of these tests is about. `test_join_guard_*` below turns it
    on explicitly, against fixtures built with real speech and pauses.
    """
    policy.setdefault("join_guard", False)
    return AppConfig(autopilot=AutopilotConfig(**policy))


@pytest.mark.parametrize("unanimous", [True, False])
@pytest.mark.parametrize("reviews", [
    [],
    [{"provider": "claude", "decision": "error", "reason": "timeout"}],
    [{"provider": "claude", "decision": "abstain", "reason": "uncertain"}],
    [{"provider": "claude", "decision": "approve", "reason": "ok"}] * 3,
    [{"provider": "unknown", "decision": "approve", "reason": "ok"}],
    [{"provider": "claude", "decision": "approve", "reason": "ok"}, {"provider": "codex", "decision": "unconfigured", "reason": "missing"}],
])
def test_untrusted_approved_label_never_overrides_bad_votes(part, unanimous, reviews):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="full", ai_require_unanimous=unanimous),
                           [_suggestion(60, 65, reviews=reviews)])
    assert not any(item.enabled and item.kind == "cut" for item in result.plan.items)
    assert result.record["decisions"][0]["tier"] == "review"


def test_single_approval_is_not_unanimous(part):
    audio, build = part
    suggestions = [_suggestion(60, 65, reviews=[{"provider": "claude", "decision": "approve", "reason": "ok"}])]
    strict = run_autopilot(build(), audio, _config(mode="full"), suggestions)
    assert strict.record["decisions"][0]["tier"] == "review"
    relaxed = run_autopilot(build(), audio, _config(mode="full", ai_require_unanimous=False), suggestions)
    assert relaxed.record["decisions"][0]["tier"] == "auto"


def _suggestion(start, end, *, reason="off-topic tangent", consensus="approved", valid=True, reviews=None):
    return {
        "start": start,
        "end": end,
        "reason": reason,
        "valid": valid,
        "errors": [],
        "consensus": consensus,
        "reviews": reviews if reviews is not None else [{"provider": provider, "decision": "approve", "reason": "ok"} for provider in ("claude", "codex", "antigravity")],
    }


@pytest.fixture
def part(tmp_path):
    """A synthetic 100 s part plus a builder for plans over it."""
    audio = tmp_path / "voice.clean.wav"
    _write_wav(audio)
    digest = sha256_of_file(audio)

    def build(extra_items=(), *, max_removed_fraction=0.25, cuts=(), sha256=None):
        items: list[PlanItem] = [PlanItem(id="keep-0001", kind="keep", start=0.0, end=DURATION, reason="identity")]
        for index, (start, end, enabled, reason) in enumerate(cuts, start=1):
            items = carve_for_cut(items, start, end)
            items.append(PlanItem(id=f"manual-{index:04d}", kind="cut", start=start, end=end,
                                  reason=reason, enabled=enabled))
        items = sorted([*items, *extra_items], key=lambda item: item.start)
        return EditPlan(
            schema=SCHEMA_ID,
            created="2026-09-10T00:00:00+00:00",
            source=SourceInfo(path=str(audio), sha256=sha256 or digest, duration=DURATION, sr=16000, channels=1),
            profile=ProfileInfo(name="default", max_removed_fraction=max_removed_fraction),
            items=items,
        )

    return audio, build


def _tiers(record: dict) -> dict[str, str]:
    return {decision["item_id"]: decision["tier"] for decision in record["decisions"]}


def _rules(record: dict, item_id: str) -> list[str]:
    return next(d["rules"] for d in record["decisions"] if d["item_id"] == item_id)


def _filler(item_id, start, end, confidence=0.91, enabled=False):
    return PlanItem(id=item_id, kind="filler", start=start, end=end,
                    reason=f"filler:嗯 p={confidence:.2f}", enabled=enabled, confidence=confidence)


def _repeat(item_id, start, end, similarity=0.9, enabled=False):
    return PlanItem(id=item_id, kind="repeat", start=start, end=end,
                    reason=f"repeat:{similarity:.2f}", enabled=enabled, confidence=similarity)


@pytest.mark.parametrize("start,end,pad_start,pad_end", [(2, 2.2, .15, 0), (.7, 1, 0, .15)])
def test_filler_padding_cannot_reach_protected_audio(part, start, end, pad_start, pad_end):
    audio, build = part
    plan = build([_filler("f", start, end), PlanItem(id="p", kind="protect", start=1, end=2)])
    config = _config(mode="assist")
    config.filler_carve_padding_start_s = pad_start
    config.filler_carve_padding_end_s = pad_end
    result = run_autopilot(plan, audio, config)
    assert _tiers(result.record)["f"] == "rejected"
    assert _rules(result.record, "f") == ["protected: filler padding"]
    assert next(item for item in result.plan.items if item.id == "f").enabled is False


def test_repeat_does_not_inherit_filler_padding(part):
    audio, build = part
    plan = build([_repeat("r", 2, 2.2), PlanItem(id="p", kind="protect", start=1, end=2)])
    config = _config(mode="assist")
    config.filler_carve_padding_start_s = .15
    assert _tiers(run_autopilot(plan, audio, config).record)["r"] == "auto"


def test_existing_enabled_padding_conflict_is_not_silently_disabled(part):
    audio, build = part
    plan = build([_filler("f", 2, 2.2, enabled=True), PlanItem(id="p", kind="protect", start=1, end=2)])
    config = _config(mode="assist")
    config.filler_carve_padding_start_s = .15
    with pytest.raises(AutopilotError, match="padding overlapping protected"):
        run_autopilot(plan, audio, config)
    assert next(item for item in plan.items if item.id == "f").enabled is True


# --- modes ------------------------------------------------------------------


def test_mode_off_leaves_plan_untouched_and_records_no_decisions(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4)])
    result = run_autopilot(plan, audio, _config(mode="off"), [_suggestion(60.0, 65.0)])
    assert result.record["mode"] == "off"
    assert result.record["decisions"] == []
    assert [item.model_dump() for item in result.plan.items] == [item.model_dump() for item in plan.items]


def test_mode_review_tiers_every_candidate_and_enables_nothing(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4), _repeat("repeat-0001", 30.0, 32.0)])
    result = run_autopilot(plan, audio, _config(mode="review"), [_suggestion(60.0, 65.0)])
    assert _tiers(result.record) == {"filler-0001": "review", "repeat-0001": "review", "ai-0001": "review"}
    assert not any(item.enabled for item in result.plan.items if item.kind in ("cut", "filler", "repeat"))
    assert "mode review" in _rules(result.record, "filler-0001")


def test_mode_assist_enables_proposals_but_keeps_ai_cuts_for_review(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4), _repeat("repeat-0001", 30.0, 32.0)])
    result = run_autopilot(plan, audio, _config(mode="assist"), [_suggestion(60.0, 65.0)])
    assert _tiers(result.record) == {"filler-0001": "auto", "repeat-0001": "auto", "ai-0001": "review"}
    enabled = {item.id for item in result.plan.items if item.enabled and item.kind != "keep"}
    assert enabled == {"filler-0001", "repeat-0001"}
    assert "mode assist keeps AI cuts for human review" in _rules(result.record, "ai-0001")


def test_mode_full_enables_a_unanimous_ai_cut(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4)])
    result = run_autopilot(plan, audio, _config(mode="full"), [_suggestion(60.0, 65.0)])
    assert _tiers(result.record) == {"filler-0001": "auto", "ai-0001": "auto"}
    ai_item = next(item for item in result.plan.items if item.id == "ai-0001")
    assert ai_item.kind == "cut" and ai_item.enabled and ai_item.reason == "off-topic tangent"
    assert audit_plan(result.plan, audio).ok


# --- rules ------------------------------------------------------------------


def test_protected_region_rejects_an_overlapping_proposal(part):
    audio, build = part
    plan = build([
        _filler("filler-0001", 10.0, 10.4),
        PlanItem(id="protect-0001", kind="protect", start=9.0, end=12.0, reason="keep this"),
    ])
    result = run_autopilot(plan, audio, _config(mode="full"), [])
    assert _tiers(result.record)["filler-0001"] == "rejected"
    assert _rules(result.record, "filler-0001") == ["protected"]
    assert not any(item.enabled for item in result.plan.items if item.kind in ("cut", "filler", "repeat"))


def test_ai_suggestion_inside_a_protected_region_is_never_added(part):
    audio, build = part
    plan = build([
        _filler("filler-0001", 10.0, 10.4),
        PlanItem(id="protect-0001", kind="protect", start=9.0, end=12.0, reason="keep this"),
    ])
    result = run_autopilot(plan, audio, _config(mode="full"), [_suggestion(9.5, 11.0), _suggestion(60.0, 65.0)])
    # The protected suggestion is dropped rather than added-and-rejected: the
    # item would have carved filler-0001 out of the protected region.
    assert [item.id for item in result.plan.items if item.kind == "cut"] == ["ai-0001"]
    assert next(item for item in result.plan.items if item.id == "ai-0001").start == 60.0
    assert any(item.id == "filler-0001" for item in result.plan.items)
    rejected = [decision for decision in result.record["decisions"] if decision["item_id"] is None]
    assert len(rejected) == 1
    assert rejected[0]["start"] == 9.5
    assert rejected[0]["tier"] == "rejected"
    assert rejected[0]["rules"] == ["protected"]


def test_overlapping_ai_candidate_is_recorded_without_changing_plan(part):
    audio, build = part
    plan = build(cuts=[(10, 11, True, "human cut")])
    result = run_autopilot(plan, audio, _config(mode="full"), [_suggestion(10.5, 11.5)])
    assert result.plan.items == plan.items
    rejected = [decision for decision in result.record["decisions"] if decision["item_id"] is None]
    assert len(rejected) == 1
    assert rejected[0]["rules"] == ["overlaps an existing cut or fade"]
    assert result.record["summary"]["rejected"] == 1


def test_candidate_that_alone_breaks_the_budget_is_rejected_as_invalid(part):
    audio, build = part
    # 30 s of a 100 s part is already over the 25% limit on its own, so
    # enabling it fails audit_plan before any tiering happens.
    plan = build([_filler("filler-0001", 10.0, 40.0)])
    result = run_autopilot(plan, audio, _config(mode="full"), [])
    assert _tiers(result.record)["filler-0001"] == "rejected"
    assert _rules(result.record, "filler-0001")[0].startswith("invalid: enabled cuts remove")


def test_human_enabled_item_is_recorded_as_auto_and_never_disabled(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4, confidence=0.10, enabled=True)])
    result = run_autopilot(plan, audio, _config(mode="review"), [])
    assert _tiers(result.record)["filler-0001"] == "auto"
    assert _rules(result.record, "filler-0001") == ["already enabled by human or earlier run"]
    assert next(item for item in result.plan.items if item.id == "filler-0001").enabled


def test_confidence_falls_back_to_parsing_the_reason(part):
    audio, build = part
    plan = build([
        PlanItem(id="filler-0001", kind="filler", start=10.0, end=10.4, reason="filler:嗯 p=0.91", enabled=False),
        PlanItem(id="repeat-0001", kind="repeat", start=30.0, end=32.0, reason="repeat:0.40", enabled=False),
        PlanItem(id="filler-0002", kind="filler", start=50.0, end=50.2, reason="filler", enabled=False),
    ])
    result = run_autopilot(plan, audio, _config(mode="assist"), [])
    confidence = {d["item_id"]: d["confidence"] for d in result.record["decisions"]}
    assert confidence == {"filler-0001": 0.91, "repeat-0001": 0.4, "filler-0002": 0.0}
    assert _tiers(result.record) == {"filler-0001": "auto", "repeat-0001": "review", "filler-0002": "review"}


def test_confidence_below_threshold_goes_to_review(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4, confidence=0.80)])
    result = run_autopilot(plan, audio, _config(mode="full", filler_min_probability=0.85), [])
    assert _tiers(result.record)["filler-0001"] == "review"
    assert _rules(result.record, "filler-0001") == ["confidence 0.80 < threshold 0.85"]


def test_removal_budget_demotes_in_confidence_order(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 25.0, confidence=0.86),
                  _filler("filler-0002", 40.0, 55.0, confidence=0.95)])
    result = run_autopilot(plan, audio, _config(mode="assist"), [])
    # 15 s each against a 25 s budget: the more confident one wins the slot.
    assert _tiers(result.record) == {"filler-0002": "auto", "filler-0001": "review"}
    assert _rules(result.record, "filler-0001")[-1] == "removal budget"
    assert audit_plan(result.plan, audio).ok


def test_ai_cut_needs_unanimous_approval(part):
    audio, build = part
    plan = build()
    disputed = run_autopilot(plan, audio, _config(mode="full"), [_suggestion(60.0, 65.0, consensus="disputed")])
    assert _tiers(disputed.record)["ai-0001"] == "review"
    assert _rules(disputed.record, "ai-0001") == ["consensus disputed is not unanimous approval"]
    assert disputed.record["decisions"][0]["confidence"] == 0.5

    incomplete = run_autopilot(plan, audio, _config(mode="full"), [_suggestion(60.0, 65.0, consensus="incomplete")])
    assert _tiers(incomplete.record)["ai-0001"] == "review"

    relaxed = run_autopilot(plan, audio, _config(mode="full", ai_require_unanimous=False),
                            [_suggestion(60.0, 65.0, consensus="incomplete")])
    assert _tiers(relaxed.record)["ai-0001"] == "auto"

    still_disputed = run_autopilot(plan, audio, _config(mode="full", ai_require_unanimous=False),
                                   [_suggestion(60.0, 65.0, consensus="disputed")])
    assert _tiers(still_disputed.record)["ai-0001"] == "review"


def test_ai_cut_longer_than_the_limit_goes_to_review(part):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="full", ai_max_cut_s=4.0), [_suggestion(60.0, 65.0)])
    assert _tiers(result.record)["ai-0001"] == "review"
    assert _rules(result.record, "ai-0001") == ["duration 5.00s > ai_max_cut_s 4.00s"]


def test_invalid_suggestions_are_never_added(part):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="full"), [
        _suggestion(60.0, 65.0, valid=False),
        _suggestion(-1.0, 5.0),
        _suggestion(95.0, 200.0),
        _suggestion(70.0, 70.0),
        _suggestion(True, 5.0),
        _suggestion(0.0, True),
        _suggestion(60.0, 65.0, valid="false"),
        _suggestion(60.0, 65.0, valid=1),
    ])
    assert result.record["decisions"] == []
    assert [item.id for item in result.plan.items] == ["keep-0001"]


def test_suggestion_matching_an_existing_cut_is_not_duplicated(part):
    audio, build = part
    plan = build(cuts=[(30.0, 35.0, False, "earlier ai cut")])
    result = run_autopilot(plan, audio, _config(mode="full"), [_suggestion(30.0005, 35.0)])
    assert [item.id for item in result.plan.items if item.kind == "cut"] == ["manual-0001"]
    assert _tiers(result.record) == {"manual-0001": "auto"}
    assert next(item for item in result.plan.items if item.id == "manual-0001").enabled


def test_new_ai_items_are_numbered_after_the_highest_existing_index(part):
    audio, build = part
    items = carve_for_cut([PlanItem(id="keep-0001", kind="keep", start=0.0, end=DURATION, reason="identity")], 10.0, 12.0)
    items.append(PlanItem(id="ai-0007", kind="cut", start=10.0, end=12.0, reason="stale", enabled=False))
    plan = EditPlan(
        schema=SCHEMA_ID,
        created="2026-09-10T00:00:00+00:00",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=DURATION, sr=16000, channels=1),
        profile=ProfileInfo(name="default", max_removed_fraction=0.25),
        items=sorted(items, key=lambda item: item.start),
    )
    result = run_autopilot(plan, audio, _config(mode="review"), [_suggestion(60.0, 65.0), _suggestion(80.0, 82.0)])
    assert [item.id for item in result.plan.items if item.kind == "cut"] == ["ai-0007", "ai-0008", "ai-0009"]
    # The stale disabled cut nobody suggested is left alone, with no decision.
    assert set(_tiers(result.record)) == {"ai-0008", "ai-0009"}


def test_running_twice_is_idempotent(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4), _repeat("repeat-0001", 30.0, 32.0, similarity=0.4)])
    suggestions = [_suggestion(60.0, 65.0)]
    first = run_autopilot(plan, audio, _config(mode="full"), suggestions)
    second = run_autopilot(first.plan, audio, _config(mode="full"), suggestions)
    assert [item.model_dump() for item in second.plan.items] == [item.model_dump() for item in first.plan.items]
    assert _tiers(second.record) == _tiers(first.record)


def test_audit_gate_raises_instead_of_returning_an_invalid_plan(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4)], sha256="0" * 64)
    with pytest.raises(AutopilotError) as excinfo:
        run_autopilot(plan, audio, _config(mode="full"), [])
    assert "source sha256 mismatch" in str(excinfo.value)


# --- record -----------------------------------------------------------------


def test_record_shape_and_ordering(part):
    audio, build = part
    plan = build([
        _filler("filler-0001", 10.0, 10.4, confidence=0.91),
        _filler("filler-0002", 20.0, 20.6, confidence=0.99),
        _repeat("repeat-0001", 30.0, 32.0, similarity=0.4),
        PlanItem(id="protect-0001", kind="protect", start=49.0, end=52.0, reason="keep this"),
        _filler("filler-0003", 50.0, 50.3, confidence=0.99),
    ])
    result = run_autopilot(plan, audio, _config(mode="assist"), [], created="2026-09-10T12:00:00+00:00")
    record = result.record
    assert record["schema"] == "podcast-autopilot.autopilot/v1"
    assert record["created"] == "2026-09-10T12:00:00+00:00"
    assert record["source_sha256"] == plan.source.sha256
    assert record["policy"] == {"mode": "assist", "filler_mode": "cut", "filler_min_probability": 0.85,
                                "repeat_min_similarity": 0.85, "ai_max_cut_s": 20.0,
                                "ai_require_unanimous": True, "join_guard": False}
    assert all(decision["mode"] == "cut" for decision in record["decisions"])
    assert [(d["item_id"], d["tier"]) for d in record["decisions"]] == [
        ("filler-0002", "auto"), ("filler-0001", "auto"), ("repeat-0001", "review"), ("filler-0003", "rejected"),
    ]
    assert record["summary"] == {"auto": 2, "review": 1, "rejected": 1, "seconds_auto": 1.0,
                                 "seconds_review": 2.0, "removed_fraction": 0.01, "limit_fraction": 0.25}
    assert record["decisions"][0]["reviews"] == [] and record["decisions"][0]["consensus"] is None
    json.dumps(record)  # the record is written to disk verbatim


def test_record_round_trips_through_disk(part, tmp_path):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="review"), [])
    assert read_record(tmp_path) is None
    write_record(tmp_path, result.record)
    assert read_record(tmp_path) == result.record


def test_archived_suggestions_are_read_for_the_current_fingerprint(part, tmp_path):
    audio, build = part
    plan = build()
    (tmp_path / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    path = suggestion_archive_path(tmp_path, "default", plan.source.sha256)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"ok": True, "suggestions": [_suggestion(60.0, 65.0)]}), encoding="utf-8")
    assert load_archived_suggestions(tmp_path, "default", plan.source.sha256)[0]["consensus"] == "approved"
    # A different profile fingerprints differently and must not see them.
    assert load_archived_suggestions(tmp_path, "spotify", plan.source.sha256) == []


# --- config -----------------------------------------------------------------


def _profile(tmp_path, block) -> Path:
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump({"name": "default", **block}, allow_unicode=True), encoding="utf-8")
    return path


def test_missing_block_means_conservative_defaults(tmp_path):
    config = load_config(_profile(tmp_path, {}))
    assert config.autopilot == AutopilotConfig()
    assert config.autopilot.mode == "review"


def test_profile_block_is_loaded(tmp_path):
    config = load_config(_profile(tmp_path, {"autopilot": {"mode": "full", "filler_min_probability": 0.7,
                                                           "repeat_min_similarity": 0.6, "ai_max_cut_s": 8.5,
                                                           "ai_require_unanimous": False}}))
    assert config.autopilot == AutopilotConfig(mode="full", filler_min_probability=0.7, repeat_min_similarity=0.6,
                                               ai_max_cut_s=8.5, ai_require_unanimous=False)


@pytest.mark.parametrize("block, message", [
    ({"mode": "aggressive"}, "autopilot.mode"),
    ({"filler_min_probability": 1.5}, "autopilot.filler_min_probability"),
    ({"repeat_min_similarity": -0.1}, "autopilot.repeat_min_similarity"),
    ({"filler_min_probability": "high"}, "autopilot.filler_min_probability"),
    ({"ai_max_cut_s": 0}, "autopilot.ai_max_cut_s"),
    ({"ai_max_cut_s": -3.0}, "autopilot.ai_max_cut_s"),
    ({"ai_max_cut_s": ".inf"}, "autopilot.ai_max_cut_s"),
])
def test_invalid_block_is_rejected(tmp_path, block, message):
    with pytest.raises(AutopilotConfigError) as excinfo:
        load_config(_profile(tmp_path, {"autopilot": block}))
    assert message in str(excinfo.value)


def test_non_mapping_block_is_rejected(tmp_path):
    path = tmp_path / "profile.yaml"
    path.write_text("name: default\nautopilot: full\n", encoding="utf-8")
    with pytest.raises(AutopilotConfigError):
        load_config(path)


# --- declined candidates ----------------------------------------------------


def test_declined_proposal_is_capped_at_review_however_confident(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4, confidence=0.99),
                  _filler("filler-0002", 20.0, 20.4, confidence=0.99)])
    result = run_autopilot(plan, audio, _config(mode="full"), [], declined={"filler-0001"})
    assert _tiers(result.record) == {"filler-0002": "auto", "filler-0001": "review"}
    assert _rules(result.record, "filler-0001") == ["declined by human"]
    assert next(item for item in result.plan.items if item.id == "filler-0001").enabled is False
    assert result.record["declined"] == ["filler-0001"]


def test_declined_ai_cut_never_auto_enables_in_full_mode(part):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="full"), [_suggestion(60.0, 65.0)],
                           declined={"ai-0001"})
    assert _tiers(result.record)["ai-0001"] == "review"
    assert not any(item.enabled and item.kind == "cut" for item in result.plan.items)


def test_declines_survive_a_rerun_and_still_block_the_proposal(part):
    audio, build = part
    plan = build([_filler("filler-0001", 10.0, 10.4, confidence=0.99)])
    first = run_autopilot(plan, audio, _config(mode="assist"), [], declined={"filler-0001"})
    # The next run reads the set back out of the record it just wrote.
    second = run_autopilot(first.plan, audio, _config(mode="assist"), [],
                           declined=set(record_declined(first.record)))
    assert second.record["declined"] == ["filler-0001"]
    assert _tiers(second.record)["filler-0001"] == "review"
    assert not any(item.enabled for item in second.plan.items if item.kind == "filler")


def test_mode_off_still_carries_the_declined_set(part):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="off"), [], declined={"filler-0001"})
    assert result.record["declined"] == ["filler-0001"]


def test_record_written_before_declines_reads_as_nothing_declined(part, tmp_path):
    audio, build = part
    result = run_autopilot(build(), audio, _config(mode="review"), [])
    legacy = {key: value for key, value in result.record.items() if key != "declined"}
    write_record(tmp_path, legacy)
    assert "declined" not in json.loads((tmp_path / "autopilot.json").read_text(encoding="utf-8"))
    assert read_record(tmp_path)["declined"] == []
    assert record_declined(legacy) == []


@pytest.mark.parametrize("key, valid", [
    ("filler-0001", True),
    ("ai:12.310-12.620", True),
    ("ai:0-5", True),
    ("ai:not-a-range", False),
    ("", False),
    ("../escape", False),
    ("has space", False),
    ("a" * 200, False),
    (17, False),
    (None, False),
])
def test_only_item_ids_and_range_keys_are_accepted_as_declines(key, valid):
    assert is_declined_key(key) is valid
    assert normalize_declined([key]) == ([key] if valid else [])


def test_declined_list_is_deduplicated_and_sorted():
    assert normalize_declined(["b", "a", "b", "bad key"]) == ["a", "b"]
    assert normalize_declined("filler-0001") == []


def test_range_key_matches_the_queues_millisecond_rounding():
    assert range_key(12.3105, 12.62) == "ai:12.310-12.620"


# --- boundaries -------------------------------------------------------------


def test_budget_demotes_the_candidate_that_exactly_reaches_the_limit(part):
    audio, build = part
    # 12.5 s + 12.5 s over 100 s is exactly 25%, and the audit's rule is
    # strict (`>= max_removed_fraction`), so the second one must not fit.
    plan = build([_filler("filler-0001", 10.0, 22.5, confidence=0.90),
                  _filler("filler-0002", 40.0, 52.5, confidence=0.95)])
    result = run_autopilot(plan, audio, _config(mode="assist"), [])
    assert _tiers(result.record) == {"filler-0002": "auto", "filler-0001": "review"}
    assert _rules(result.record, "filler-0001")[-1] == "removal budget"
    assert result.record["summary"]["removed_fraction"] == 0.125
    assert audit_plan(result.plan, audio).ok


@pytest.mark.parametrize("unanimous", [True, False])
@pytest.mark.parametrize("consensus", [None, "missing"])
def test_three_valid_approvals_cannot_replace_a_missing_consensus(part, unanimous, consensus):
    """The label is the reviewers' summary; without it there is no approved
    result to act on, however many individual votes came back."""
    audio, build = part
    suggestion = _suggestion(60.0, 65.0, consensus=consensus)
    if consensus == "missing":
        suggestion.pop("consensus")
    result = run_autopilot(build(), audio, _config(mode="full", ai_require_unanimous=unanimous), [suggestion])
    assert _tiers(result.record)["ai-0001"] == "review"
    assert _rules(result.record, "ai-0001") == ["consensus missing is not unanimous approval"]
    assert not any(item.enabled and item.kind == "cut" for item in result.plan.items)


@pytest.mark.parametrize("reason, confidence", [
    ("filler:um p=1", 1.0),
    ("filler:um p=0.9", 0.9),
    ("filler:um p=0,91", 0.0),
])
def test_whole_number_filler_probability_is_parsed(part, reason, confidence):
    audio, build = part
    plan = build([PlanItem(id="filler-0001", kind="filler", start=10.0, end=10.4, reason=reason)])
    result = run_autopilot(plan, audio, _config(mode="assist"), [])
    assert result.record["decisions"][0]["confidence"] == confidence


@pytest.mark.parametrize("reason, confidence", [("repeat:1", 1.0), ("repeat:0.40", 0.4), ("repeat", 0.0)])
def test_whole_number_repeat_similarity_is_parsed(part, reason, confidence):
    audio, build = part
    plan = build([PlanItem(id="repeat-0001", kind="repeat", start=30.0, end=32.0, reason=reason)])
    result = run_autopilot(plan, audio, _config(mode="assist"), [])
    assert result.record["decisions"][0]["confidence"] == confidence


# --- D1: the splice-quality guard -------------------------------------------
#
# An `auto` decision must also *sound* right. These fixtures carry real speech
# and real pauses (digital silence would make every join look identical), and
# pin an absolute `splice.silence_db` so the threshold does not depend on a
# loudnorm measurement of the fixture itself.

GUARD_RATE = 16000
GUARD_LEVELS = {"speech": 12000.0, "room": 60.0}


def _write_layout(path: Path, layout: list[tuple[str, float]]) -> float:
    """Write a mono WAV from `[(kind, end_time), ...]`; returns its duration."""
    import numpy as np

    total = layout[-1][1]
    times = np.arange(int(round(total * GUARD_RATE))) / GUARD_RATE
    carrier = np.sin(2 * np.pi * 220.0 * times)
    samples = np.zeros_like(times)
    start = 0.0
    for kind, end in layout:
        mask = (times >= start - 1e-12) & (times < end)
        samples[mask] = carrier[mask] * GUARD_LEVELS[kind]
        start = end
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(GUARD_RATE)
        handle.writeframes(samples.astype("<i2").tobytes())
    return total


@pytest.fixture
def spoken_part(tmp_path):
    """A 20 s part: pauses at 5.0-5.5 s and 9.0-9.5 s, speech everywhere else."""
    from podcast_autopilot.config import SpliceConfig

    audio = tmp_path / "spoken.clean.wav"
    duration = _write_layout(audio, [("speech", 5.0), ("room", 5.5), ("speech", 9.0),
                                     ("room", 9.5), ("speech", 20.0)])
    digest = sha256_of_file(audio)

    def build():
        return EditPlan(
            schema=SCHEMA_ID,
            created="2026-09-12T00:00:00+00:00",
            source=SourceInfo(path=str(audio), sha256=digest, duration=duration,
                              sr=GUARD_RATE, channels=1),
            profile=ProfileInfo(name="default", max_removed_fraction=0.25),
            items=[PlanItem(id="keep-0001", kind="keep", start=0.0, end=duration, reason="identity")],
        )

    def config(**policy):
        policy.setdefault("join_guard", True)
        cfg = _config(**policy)
        cfg.splice = SpliceConfig(silence_db=-45.0)
        return cfg

    return audio, build, config


def test_join_guard_demotes_a_cut_between_two_words_with_no_pause(spoken_part):
    audio, build, config = spoken_part
    result = run_autopilot(build(), audio, config(mode="full"), [_suggestion(10.0, 12.0)])
    assert _tiers(result.record)["ai-0001"] == "review"
    assert _rules(result.record, "ai-0001")[-1] == "join quality: speech runs up to both sides of the cut"
    assert not any(item.enabled and item.kind == "cut" for item in result.plan.items)


def test_join_guard_passes_the_same_cut_when_both_sides_have_a_pause(spoken_part):
    audio, build, config = spoken_part
    result = run_autopilot(build(), audio, config(mode="full"), [_suggestion(5.25, 9.25)])
    assert _tiers(result.record)["ai-0001"] == "auto"
    assert not any(rule.startswith("join quality:") for rule in _rules(result.record, "ai-0001"))
    assert any(item.enabled and item.kind == "cut" for item in result.plan.items)


def test_join_guard_off_enables_the_cut_it_would_have_demoted(spoken_part):
    audio, build, config = spoken_part
    result = run_autopilot(build(), audio, config(mode="full", join_guard=False), [_suggestion(10.0, 12.0)])
    assert _tiers(result.record)["ai-0001"] == "auto"
    assert result.record["policy"]["join_guard"] is False


def test_join_guard_is_skipped_when_the_splice_engine_is_off(spoken_part):
    from podcast_autopilot.config import SpliceConfig

    audio, build, config = spoken_part
    cfg = config(mode="full")
    cfg.splice = SpliceConfig(enabled=False, silence_db=-45.0)
    result = run_autopilot(build(), audio, cfg, [_suggestion(10.0, 12.0)])
    assert _tiers(result.record)["ai-0001"] == "auto"
    assert "join guard off" in _rules(result.record, "ai-0001")


def test_join_guard_analyses_the_whole_plan_once_per_run(spoken_part, monkeypatch):
    from podcast_autopilot import splice as splice_mod

    audio, build, config = spoken_part
    calls: list[list[str]] = []
    original = splice_mod.analyze_joins

    def counting(plan, *args, **kwargs):
        calls.append(sorted(item.id for item in plan.items if item.enabled and item.kind == "cut"))
        return original(plan, *args, **kwargs)

    monkeypatch.setattr(splice_mod, "analyze_joins", counting)
    result = run_autopilot(build(), audio, config(mode="full"),
                           [_suggestion(5.25, 9.25), _suggestion(10.0, 12.0), _suggestion(13.0, 14.0)])
    assert len(calls) == 1, calls
    # One analysis of every candidate enabled together, never one per candidate.
    assert calls[0] == ["ai-0001", "ai-0002", "ai-0003"]
    assert _tiers(result.record) == {"ai-0001": "auto", "ai-0002": "review", "ai-0003": "review"}


def test_join_guard_records_the_predicted_join_on_the_decision(spoken_part):
    audio, build, config = spoken_part
    result = run_autopilot(build(), audio, config(mode="full"), [_suggestion(5.25, 9.25)])
    join = next(d for d in result.record["decisions"] if d["item_id"] == "ai-0001")["join"]
    assert set(join) == {"refined", "gap_ms", "gap_source", "crossfade_ms", "predicted_flags"}
    assert join["refined"][0] <= 5.25 and join["refined"][1] >= 9.25
    assert join["gap_source"] in ("natural", "room_tone")
    assert isinstance(join["predicted_flags"], list)


def test_join_guard_never_touches_an_edit_a_human_enabled(spoken_part):
    audio, build, config = spoken_part
    plan = build()
    plan.items = sorted(
        [*carve_for_cut(plan.items, 10.0, 12.0),
         PlanItem(id="manual-0001", kind="cut", start=10.0, end=12.0, reason="human", enabled=True)],
        key=lambda item: item.start,
    )
    result = run_autopilot(plan, audio, config(mode="full"), [])
    assert _tiers(result.record)["manual-0001"] == "auto"
    assert next(item for item in result.plan.items if item.id == "manual-0001").enabled is True


def test_join_guard_demotes_when_the_analysis_cannot_run(spoken_part, monkeypatch):
    from podcast_autopilot import splice as splice_mod

    def explode(*args, **kwargs):
        raise OSError("decode failed")

    audio, build, config = spoken_part
    monkeypatch.setattr(splice_mod, "analyze_joins", explode)
    result = run_autopilot(build(), audio, config(mode="full"), [_suggestion(5.25, 9.25)])
    assert _tiers(result.record)["ai-0001"] == "review"
    assert _rules(result.record, "ai-0001")[-1] == "join quality: join analysis unavailable (OSError)"


@pytest.mark.parametrize("kind, rules, gap_source, gap_ms, expected", [
    ("cut", ["no silence within the window before the cut",
             "no silence within the window after the cut"], "natural", 20.0,
     "speech runs up to both sides of the cut"),
    ("cut", ["end extension limited by the next cut"], "natural", 20.0,
     "the refined span was clamped to a neighbouring cut"),
    ("cut", [], "none", 0.0, "no pause at the join"),
    ("filler", [], "none", 0.0, None),
    # Reachable: a filler whose leftover pause could not be trimmed back to the
    # target. Room tone is not -- `_gap_target_ms` clamps the target into
    # [gap_min_ms, gap_max_ms] before the room-tone branch sets `gap = target`,
    # so `gap_source == "room_tone"` can never exceed gap_max_ms. See
    # `test_a_filler_whose_pause_cannot_be_trimmed_is_demoted_end_to_end`.
    ("filler", [], "natural", 900.0, "the pause left at the join 900 ms exceeds gap_max_ms 400 ms"),
    ("filler", [], "room_tone", 400.0, None),
    ("filler-mute", [], "mute", 300.0, None),
    ("cut", ["start snapped -30 ms to silence"], "natural", 120.0, None),
])
def test_join_guard_reason_reads_only_pre_render_evidence(kind, rules, gap_source, gap_ms, expected):
    from podcast_autopilot.autopilot import join_guard_reason
    from podcast_autopilot.config import SpliceConfig
    from podcast_autopilot.splice import Join

    join = Join(cut_id="x", kind=kind, requested=(1.0, 2.0), refined=(1.0, 2.0),
                gap_ms=gap_ms, gap_source=gap_source, rules=list(rules))
    assert join_guard_reason(join, SpliceConfig()) == expected


@pytest.fixture
def filler_part(tmp_path):
    """A 20 s part with one 3 s pause (5.0-8.0 s) to put a filler word inside.

    Protected regions on both shoulders of the filler are what make the
    oversized gap reachable: the trim toward `gap_filler_ms` is an extension of
    the cut, so it obeys the same ceiling the snap does and takes nothing back.
    """
    from podcast_autopilot.config import SpliceConfig

    audio = tmp_path / "filler.clean.wav"
    duration = _write_layout(audio, [("speech", 5.0), ("room", 8.0), ("speech", 20.0)])
    digest = sha256_of_file(audio)

    def build(extra_items=()):
        items = [PlanItem(id="keep-0001", kind="keep", start=0.0, end=duration, reason="identity"),
                 _filler("filler-0001", 6.4, 6.7),
                 PlanItem(id="protect-0001", kind="protect", start=5.5, end=6.4, reason="protected"),
                 PlanItem(id="protect-0002", kind="protect", start=6.7, end=7.5, reason="protected"),
                 *extra_items]
        return EditPlan(
            schema=SCHEMA_ID,
            created="2026-09-12T00:00:00+00:00",
            source=SourceInfo(path=str(audio), sha256=digest, duration=duration,
                              sr=GUARD_RATE, channels=1),
            profile=ProfileInfo(name="default", max_removed_fraction=0.25),
            items=sorted(items, key=lambda item: item.start),
        )

    def config(**policy):
        policy.setdefault("join_guard", True)
        cfg = _config(**policy)
        cfg.splice = SpliceConfig(silence_db=-45.0)
        return cfg

    return audio, build, config


def test_analyze_joins_can_emit_the_oversized_filler_gap_the_guard_looks_for(filler_part):
    """中-2: the rule has to read a join the splice engine can actually produce."""
    from podcast_autopilot import splice as splice_mod
    from podcast_autopilot.autopilot import join_guard_reason

    audio, build, config = filler_part
    cfg = config(mode="full")
    plan = build()
    plan.items = [item.model_copy(update={"enabled": True}) if item.kind == "filler" else item
                  for item in plan.items]
    joins = splice_mod.analyze_joins(plan, audio, None, cfg)
    join = next(row for row in joins if row.cut_id == "filler-0001")
    splice_cfg = splice_mod.splice_config(cfg)
    # Not room tone: `_gap_target_ms` clamps the target into [gap_min_ms,
    # gap_max_ms] before `gap = target`, so that branch cannot exceed the cap.
    assert join.gap_source == "natural"
    assert join.gap_ms > splice_cfg.gap_max_ms
    assert join_guard_reason(join, splice_cfg) == (
        f"the pause left at the join {join.gap_ms:.0f} ms exceeds gap_max_ms 400 ms")


def test_a_filler_whose_pause_cannot_be_trimmed_is_demoted_end_to_end(filler_part):
    audio, build, config = filler_part
    result = run_autopilot(build(), audio, config(mode="full"), [])
    assert _tiers(result.record)["filler-0001"] == "review"
    assert _rules(result.record, "filler-0001")[-1].startswith(
        "join quality: the pause left at the join ")
    assert not any(item.enabled and item.kind == "filler" for item in result.plan.items)
