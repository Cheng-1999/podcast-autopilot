"""Part E1: a new removal absorbs the enabled cuts it covers.

On a real part nearly every 30 s span already contains a pause cut, so the old
"refuse anything that overlaps an existing cut" rule made a larger removal
impossible to draw without first restoring every small cut inside it. These
tests pin the shared rule -- `plan.absorb_for_cut`, which both the manual-cut
endpoint and the editor's own `draft.absorbCut` implement -- and the refusals
that survive it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.plan import (
    MIN_CUT_REMNANT_S,
    SCHEMA_ID,
    EditPlan,
    PlanItem,
    ProfileInfo,
    SourceInfo,
    absorb_for_cut,
    carve_for_cut,
)
from podcast_autopilot.server.routes import _carve_manual_cut

DURATION = 120.0


def _source(tmp_path: Path) -> SourceInfo:
    audio = tmp_path / "source.bin"
    audio.write_bytes(b"stable bytes for a hash" * 500)
    return SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=DURATION, sr=44100, channels=1)


def _plan(tmp_path: Path, items: list[PlanItem]) -> EditPlan:
    return EditPlan(
        schema=SCHEMA_ID,
        created="2026-09-13T00:00:00+00:00",
        source=_source(tmp_path),
        profile=ProfileInfo(name="test", max_removed_fraction=0.9),
        items=items,
    )


def _pause_plan() -> list[PlanItem]:
    """A keep spanning the part with three small pause cuts carved out of it."""
    return [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=10.4, reason="pause"),
        PlanItem(id="keep-0002", kind="keep", start=10.4, end=20.0, reason="identity"),
        PlanItem(id="cut-0002", kind="cut", start=20.0, end=20.6, reason="pause"),
        PlanItem(id="keep-0003", kind="keep", start=20.6, end=40.0, reason="identity"),
        PlanItem(id="cut-0003", kind="cut", start=40.0, end=40.5, reason="pause"),
        PlanItem(id="keep-0004", kind="keep", start=40.5, end=DURATION, reason="identity"),
    ]


def test_absorb_swallows_every_enabled_cut_fully_inside_the_range():
    result = absorb_for_cut(_pause_plan(), 5.0, 30.0)
    assert result.absorbed == ["cut-0001", "cut-0002"]
    assert result.trimmed == []
    assert result.refused is None
    assert [item.id for item in result.items if item.kind == "cut"] == ["cut-0003"]
    # The keeps either side of the new removal survive, carved at its edges.
    assert [(item.id, item.start, item.end) for item in result.items if item.kind == "keep"] == [
        ("keep-0001-a", 0.0, 5.0),
        ("keep-0003-b", 30.0, 40.0),
        ("keep-0004", 40.5, DURATION),
    ]


def test_absorb_trims_a_cut_the_new_removal_only_half_covers():
    result = absorb_for_cut(_pause_plan(), 10.2, 15.0)
    assert result.absorbed == []
    assert result.trimmed == ["cut-0001"]
    trimmed = next(item for item in result.items if item.id == "cut-0001")
    assert (trimmed.start, trimmed.end) == (10.0, 10.2)


def test_absorb_splits_a_cut_the_new_removal_sits_inside():
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=20.0, reason="pause"),
        PlanItem(id="keep-0002", kind="keep", start=20.0, end=DURATION, reason="identity"),
    ]
    result = absorb_for_cut(items, 12.0, 15.0)
    assert result.trimmed == ["cut-0001"]
    pieces = [(item.id, item.start, item.end) for item in result.items if item.kind == "cut"]
    assert pieces == [("cut-0001", 10.0, 12.0), ("cut-0001-b", 15.0, 20.0)]


def test_a_remnant_shorter_than_ten_milliseconds_is_absorbed_instead_of_trimmed():
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=10.4, reason="pause"),
        PlanItem(id="keep-0002", kind="keep", start=10.4, end=DURATION, reason="identity"),
    ]
    # 5 ms of cut-0001 would be left in front of the new removal.
    assert 0.005 < MIN_CUT_REMNANT_S
    absorbed = absorb_for_cut(items, 10.005, 30.0)
    assert absorbed.absorbed == ["cut-0001"]
    assert [item.id for item in absorbed.items if item.kind == "cut"] == []

    # 20 ms survives, so that one is trimmed rather than swallowed.
    trimmed = absorb_for_cut(items, 10.020, 30.0)
    assert trimmed.trimmed == ["cut-0001"] and trimmed.absorbed == []
    assert next(item for item in trimmed.items if item.id == "cut-0001").end == pytest.approx(10.020)


def test_a_fade_in_the_way_is_still_refused_and_nothing_is_absorbed():
    items = [
        *_pause_plan()[:3],
        PlanItem(id="fade-0001", kind="fade", start=20.0, end=21.0, reason="fade"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0)
    assert result.refused == "overlap"
    assert result.absorbed == [] and result.trimmed == []
    # cut-0001 is left exactly where it was: the refusal changes nothing.
    assert any(item.id == "cut-0001" for item in result.items)


def test_a_protected_region_in_the_way_is_still_refused(tmp_path: Path):
    items = [
        *_pause_plan(),
        PlanItem(id="protect-0001", kind="protect", start=25.0, end=26.0, reason="sponsor read"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0)
    assert result.refused == "protected"
    assert result.absorbed == []
    assert "protect-0001" in result.rules[0]

    # And the audit -- not the carve -- is what actually rejects the plan.
    plan = _plan(tmp_path, sorted([*result.items,
                                   PlanItem(id="manual-0001", kind="cut", start=5.0, end=30.0)],
                                  key=lambda item: item.start))
    audit = audit_plan(plan, Path(plan.source.path))
    assert not audit.ok
    assert any("protected" in error for error in audit.errors)


def test_a_disabled_protect_region_does_not_block_absorption():
    items = [
        *_pause_plan(),
        PlanItem(id="protect-0001", kind="protect", start=25.0, end=26.0, reason="old", enabled=False),
    ]
    result = absorb_for_cut(items, 5.0, 30.0)
    assert result.refused is None
    assert result.absorbed == ["cut-0001", "cut-0002"]


def test_a_mute_never_absorbs_and_is_refused_over_an_enabled_cut():
    result = absorb_for_cut(_pause_plan(), 5.0, 30.0, mode="mute")
    assert result.refused == "overlap"
    assert result.absorbed == [] and result.trimmed == []
    assert [item.id for item in result.items if item.kind == "cut"] == ["cut-0001", "cut-0002", "cut-0003"]


def test_a_mute_that_meets_no_enabled_cut_still_carves_its_keep():
    result = absorb_for_cut(_pause_plan(), 2.0, 4.0, mode="mute")
    assert result.refused is None
    assert [(item.id, item.start, item.end) for item in result.items if item.kind == "keep"][:2] == [
        ("keep-0001-a", 0.0, 2.0),
        ("keep-0001-b", 4.0, 10.0),
    ]


def test_disabled_cuts_inside_the_range_are_absorbed_too():
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=10.4, reason="pause", enabled=False),
        PlanItem(id="keep-0002", kind="keep", start=10.4, end=DURATION, reason="identity"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0)
    assert result.absorbed == ["cut-0001"]
    assert not any(item.kind == "cut" for item in result.items)


def test_a_proposal_with_no_audio_left_is_dropped_with_a_rule():
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=DURATION, reason="identity"),
        PlanItem(id="filler-0001", kind="filler", start=6.0, end=6.3, reason="um"),
        PlanItem(id="repeat-0001", kind="repeat", start=28.0, end=31.0, reason="repeat"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0)
    assert result.dropped_proposals == ["filler-0001"]
    assert any("filler-0001" in rule for rule in result.rules)
    # The repeat only half-overlaps, so its surviving piece is re-parented into
    # the keep span the carve left behind.
    surviving = [(item.id, item.start, item.end) for item in result.items if item.kind == "repeat"]
    assert surviving == [("repeat-0001-b", 30.0, 31.0)]


def test_absorbing_cut_passes_the_audit_it_is_gated_by(tmp_path: Path):
    result = absorb_for_cut(_pause_plan(), 5.0, 30.0)
    plan = _plan(tmp_path, sorted([*result.items,
                                   PlanItem(id="manual-0001", kind="cut", start=5.0, end=30.0,
                                            reason=f"manual (absorbs: {', '.join(result.absorbed)})")],
                                  key=lambda item: item.start))
    audit = audit_plan(plan, Path(plan.source.path))
    assert audit.ok, audit.errors


def test_carve_for_cut_is_absorb_for_cut_without_the_report():
    items = _pause_plan()
    assert carve_for_cut(items, 5.0, 30.0) == absorb_for_cut(items, 5.0, 30.0).items


def test_the_ai_candidate_carve_never_absorbs_an_existing_cut():
    """Part E1 decision (docs/API.md): absorption is a human action at the
    manual-cut endpoint. The AI-suggestion validator uses the non-absorbing
    carve, so an enabled cut in the way survives into the candidate plan and
    the audit refuses it -- the same answer `autopilot._fold_suggestions` gives.
    """
    items = _pause_plan()
    covered = [item.id for item in items if item.kind == "cut" and 5.0 <= item.start and item.end <= 30.0]
    assert covered, "the fixture must contain at least one cut inside [5, 30)"
    assert absorb_for_cut(items, 5.0, 30.0).absorbed == covered
    survivors = {item.id for item in _carve_manual_cut(items, 5.0, 30.0)}
    assert set(covered) <= survivors


# --- remnant ids and the duplicate-id gate (adversarial review #1) -------------


def test_splitting_the_same_cut_twice_never_hands_out_the_same_remnant_id():
    """A removal *inside* an older cut leaves two remnants: the head keeps the
    id, the tail needs a new one. Doing it twice used to emit `<id>-b` again,
    and a plan with two items sharing an id can never be saved from the editor
    (`Edit identifiers must be unique.`) until a human hand-edits plan.json.
    """
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=40.0, reason="pause"),
        PlanItem(id="keep-0002", kind="keep", start=40.0, end=DURATION, reason="identity"),
    ]
    once = absorb_for_cut(items, 30.0, 32.0).items
    assert [item.id for item in once if item.kind == "cut"] == ["cut-0001", "cut-0001-b"]
    twice = absorb_for_cut(once, 15.0, 17.0).items
    ids = [item.id for item in twice]
    assert len(ids) == len(set(ids)), ids
    assert [item.id for item in twice if item.kind == "cut"] == ["cut-0001", "cut-0001-b2", "cut-0001-b"]


def test_a_plan_with_two_items_sharing_an_id_fails_the_audit(tmp_path: Path):
    """The fail-closed half of the fix: even if some other path produced a
    duplicate, the gate refuses to let it reach plan.json."""
    plan = _plan(tmp_path, [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=11.0, reason="pause"),
        PlanItem(id="keep-0002", kind="keep", start=11.0, end=20.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=20.0, end=21.0, reason="pause"),
        PlanItem(id="keep-0003", kind="keep", start=21.0, end=DURATION, reason="identity"),
    ])
    result = audit_plan(plan, Path(plan.source.path))
    assert not result.ok
    assert any("duplicate item id" in error for error in result.errors)


# --- a mute absorbs nothing at all (adversarial review #6) ---------------------


def test_a_mute_does_not_absorb_a_disabled_cut_either():
    """PART-E-SPEC: "a `mute` new item never absorbs anything". The refusal used
    to be gated on *enabled* cuts only, so a mute drawn over a disabled cut
    deleted it -- and a mute removes no audio, so the restorable cut was lost
    for nothing."""
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=10.4, reason="pause", enabled=False),
        PlanItem(id="keep-0002", kind="keep", start=10.4, end=DURATION, reason="identity"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0, mode="mute")
    assert result.refused == "overlap"
    assert result.absorbed == []
    assert "cut-0001" in [item.id for item in result.items]


def test_a_mute_over_a_disabled_cut_is_refused_by_the_audit(tmp_path: Path):
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=10.4, reason="pause", enabled=False),
        PlanItem(id="keep-0002", kind="keep", start=10.4, end=DURATION, reason="identity"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0, mode="mute")
    plan = _plan(tmp_path, sorted([*result.items,
                                   PlanItem(id="manual-0001", kind="cut", start=5.0, end=30.0,
                                            reason="manual", mode="mute")],
                                  key=lambda item: item.start))
    audit = audit_plan(plan, Path(plan.source.path))
    assert not audit.ok
    assert any("overlap" in error and "cut-0001" in error for error in audit.errors)


def test_a_cut_still_absorbs_a_disabled_cut_it_covers():
    """Only the mute changed: a real `cut` supersedes disabled cuts as before,
    because their audio is removed either way."""
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=10.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=10.0, end=10.4, reason="pause", enabled=False),
        PlanItem(id="keep-0002", kind="keep", start=10.4, end=DURATION, reason="identity"),
    ]
    result = absorb_for_cut(items, 5.0, 30.0)
    assert result.refused is None
    assert "cut-0001" not in [item.id for item in result.items]


# --- AI candidates and the autopilot fold agree (adversarial review #7) --------


def test_an_ai_candidate_over_an_existing_cut_is_invalid_like_the_fold_says(tmp_path: Path):
    """`_audit_candidates` (the Review queue's "valid" flag) and
    `autopilot._merge_ai_suggestions` must answer the same way about the same
    suggestion, or the queue offers a cut the autopilot then silently drops.
    Absorption is a human decision and stays at the manual-cut endpoint."""
    from podcast_autopilot.autopilot import _merge_ai_suggestions
    from podcast_autopilot.server.routes import _audit_candidates

    plan = _plan(tmp_path, _pause_plan())
    candidate = {"start": 5.0, "end": 30.0, "reason": "tangent"}
    validated = _audit_candidates(plan, Path(plan.source.path), [dict(candidate)])
    assert validated[0]["valid"] is False
    assert any("overlaps an existing cut" in error for error in validated[0]["errors"])

    # The fold only looks at suggestions the archive marked valid, which is
    # exactly why the two must agree: marked valid here, it is dropped there.
    _items, _reviewed, rejected = _merge_ai_suggestions(
        plan.items, [{**candidate, "valid": True}], DURATION, [])
    assert [row["rules"] for row in rejected] == [["overlaps an existing cut or fade"]]


def test_an_ai_candidate_clear_of_every_cut_is_still_valid(tmp_path: Path):
    from podcast_autopilot.server.routes import _audit_candidates

    plan = _plan(tmp_path, _pause_plan())
    validated = _audit_candidates(plan, Path(plan.source.path), [{"start": 50.0, "end": 60.0, "reason": "tangent"}])
    assert validated[0]["valid"] is True and validated[0]["errors"] == []
