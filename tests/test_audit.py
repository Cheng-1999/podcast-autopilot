from __future__ import annotations

from pathlib import Path

import pytest

from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, SourceInfo


@pytest.fixture
def audio_file(tmp_path: Path) -> Path:
    path = tmp_path / "source.bin"
    path.write_bytes(b"not really audio, just needs stable bytes for a hash" * 100)
    return path


def _make_plan(source: SourceInfo, items: list[PlanItem]) -> EditPlan:
    return EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-05T00:00:00+00:00",
        source=source,
        profile=ProfileInfo(name="test"),
        items=items,
    )


def test_valid_plan_passes(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=5.0),
        PlanItem(id="b", kind="keep", start=5.0, end=10.0),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert result.ok, result.errors
    assert result.total_keep_duration == pytest.approx(10.0)


def test_rejects_overlap(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=6.0),
        PlanItem(id="b", kind="keep", start=5.0, end=10.0),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("overlap" in e for e in result.errors)


def test_rejects_out_of_range(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [PlanItem(id="a", kind="keep", start=0.0, end=15.0)]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("out of bounds" in e for e in result.errors)


def test_rejects_hash_mismatch(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256="0" * 64, duration=10.0, sr=44100, channels=1)
    items = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("sha256 mismatch" in e for e in result.errors)


def test_rejects_unknown_kind(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [PlanItem(id="a", kind="teleport", start=0.0, end=10.0)]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("unknown kind" in e for e in result.errors)


def test_rejects_unsorted_items_even_when_disabled(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="b", kind="keep", start=5.0, end=10.0, enabled=False),
        PlanItem(id="a", kind="keep", start=0.0, end=5.0),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("not sorted" in e for e in result.errors)


def test_rejects_overlap_with_disabled_item(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=6.0),
        PlanItem(id="b", kind="cut", start=5.0, end=10.0, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("overlap" in e for e in result.errors)


def test_rejects_non_finite_start_or_end(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [PlanItem(id="a", kind="keep", start=float("nan"), end=float("inf"))]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("finite" in e for e in result.errors)


def test_disabled_items_excluded_from_coverage(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=5.0),
        PlanItem(id="b", kind="keep", start=5.0, end=10.0, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert result.ok, result.errors
    assert result.total_keep_duration == pytest.approx(5.0)
    assert result.coverage_ratio == pytest.approx(0.5)


def test_enabled_filler_counts_toward_removal_limit(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="filler-0001", kind="filler", start=1.0, end=4.0, enabled=True),
    ]
    plan = _make_plan(source, items)
    plan.profile.max_removed_fraction = 0.25
    result = audit_plan(plan, audio_file)
    assert not result.ok
    assert any("remove" in e for e in result.errors)

    # Same plan with the proposal left disabled removes nothing.
    items[1].enabled = False
    result = audit_plan(plan, audio_file)
    assert result.ok, result.errors
    assert result.total_cut_duration == pytest.approx(0.0)
    assert result.total_keep_duration == pytest.approx(10.0)


def test_enabled_filler_is_reported_as_cut_duration(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="filler-0001", kind="filler", start=1.0, end=1.5, enabled=True),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert result.ok, result.errors
    assert result.total_cut_duration == pytest.approx(0.5)
    assert result.total_keep_duration == pytest.approx(9.5)


def test_repeat_item_inside_keep_span_passes(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="repeat-0001", kind="repeat", start=1.0, end=2.0, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert result.ok, result.errors


def test_repeat_item_outside_keep_span_fails_with_clear_message(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="cut-0001", kind="cut", start=4.0, end=5.0, enabled=False),
        PlanItem(id="repeat-0001", kind="repeat", start=4.5, end=5.5, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("repeat item repeat-0001" in e and "not inside any keep span" in e for e in result.errors)


def test_rejects_overlapping_repeat_items(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="repeat-0001", kind="repeat", start=1.0, end=4.0, enabled=False),
        PlanItem(id="repeat-0002", kind="repeat", start=3.0, end=5.0, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("repeat items repeat-0001 and repeat-0002 overlap" in e for e in result.errors)


def test_enabled_repeat_pushes_total_cut_same_as_equivalent_filler(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    repeat_items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="repeat-0001", kind="repeat", start=1.0, end=2.0, enabled=True),
    ]
    filler_items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="filler-0001", kind="filler", start=1.0, end=2.0, enabled=True),
    ]
    repeat_result = audit_plan(_make_plan(source, repeat_items), audio_file)
    filler_result = audit_plan(_make_plan(source, filler_items), audio_file)
    assert repeat_result.ok, repeat_result.errors
    assert filler_result.ok, filler_result.errors
    assert repeat_result.total_cut_duration == pytest.approx(filler_result.total_cut_duration)
    assert repeat_result.total_keep_duration == pytest.approx(filler_result.total_keep_duration)
    assert repeat_result.coverage_ratio == pytest.approx(filler_result.coverage_ratio)

    over_limit_repeat_items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="repeat-0001", kind="repeat", start=1.0, end=4.0, enabled=True),
    ]
    over_limit_filler_items = [
        PlanItem(id="a", kind="keep", start=0.0, end=10.0),
        PlanItem(id="filler-0001", kind="filler", start=1.0, end=4.0, enabled=True),
    ]
    repeat_plan = _make_plan(source, over_limit_repeat_items)
    repeat_plan.profile.max_removed_fraction = 0.25
    filler_plan = _make_plan(source, over_limit_filler_items)
    filler_plan.profile.max_removed_fraction = 0.25
    repeat_over_limit = audit_plan(repeat_plan, audio_file)
    filler_over_limit = audit_plan(filler_plan, audio_file)
    assert not repeat_over_limit.ok
    assert not filler_over_limit.ok
    assert any("remove" in e for e in repeat_over_limit.errors)
    assert any("remove" in e for e in filler_over_limit.errors)


def test_filler_in_cut_only_plan_must_sit_in_the_cut_complement(audio_file: Path):
    # Pause plans store only "cut" items; apply.py renders the complement, so
    # audit accepts fillers inside the complement and rejects ones overlapping a cut.
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="cut-0001", kind="cut", start=4.0, end=5.0),
        PlanItem(id="filler-0001", kind="filler", start=1.0, end=1.2, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert result.ok, result.errors

    items = [
        PlanItem(id="cut-0001", kind="cut", start=4.0, end=5.0, enabled=False),
        PlanItem(id="filler-0001", kind="filler", start=4.5, end=5.5, enabled=False),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("filler item filler-0001" in e for e in result.errors)


def test_rejects_fades_longer_than_the_item_they_sit_on(audio_file: Path):
    """A 5 s fade-in on a 0.4 s clip renders as afade=t=in:d=5 plus
    afade=t=out:st=0:d=5 -- the clip comes out near-silent rather than merely
    softened, and nothing downstream notices."""
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [
        PlanItem(id="short-clip", kind="keep", start=0.0, end=0.4, fade_in_s=5.0),
        PlanItem(id="rest", kind="keep", start=0.4, end=10.0),
    ]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("short-clip" in error and "exceeds the item's duration" in error for error in result.errors)


def test_rejects_fade_in_plus_fade_out_exceeding_item_duration(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [PlanItem(id="a", kind="keep", start=0.0, end=10.0, fade_in_s=6.0, fade_out_s=6.0)]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert not result.ok
    assert any("fade_in_s + fade_out_s" in error for error in result.errors)


def test_accepts_fades_that_exactly_fill_the_item(audio_file: Path):
    """The bound is inclusive: back-to-back fades covering the whole clip are a
    legitimate (if extreme) shape, so only a genuine overrun is an error."""
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    items = [PlanItem(id="a", kind="keep", start=0.0, end=10.0, fade_in_s=5.0, fade_out_s=5.0)]
    result = audit_plan(_make_plan(source, items), audio_file)
    assert result.ok, result.errors


@pytest.mark.parametrize("digest", ["not-hex", "", "0" * 63, "0" * 65, "A" * 64, "0" * 63 + "g"])
def test_rejects_a_source_sha256_that_is_not_a_lowercase_hex_digest(audio_file: Path, digest: str):
    """The only integrity check in the system: a caller passing a digest the
    file cannot have must raise, not silently turn the check into a no-op."""
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    plan = _make_plan(source, [PlanItem(id="a", kind="keep", start=0.0, end=10.0)])
    with pytest.raises(ValueError, match="64-character lowercase hex digest"):
        audit_plan(plan, audio_file, source_sha256=digest)


def test_source_sha256_cannot_be_passed_positionally(audio_file: Path):
    source = SourceInfo(path=str(audio_file), sha256=sha256_of_file(audio_file), duration=10.0, sr=44100, channels=1)
    plan = _make_plan(source, [PlanItem(id="a", kind="keep", start=0.0, end=10.0)])
    with pytest.raises(TypeError):
        audit_plan(plan, audio_file, sha256_of_file(audio_file))  # type: ignore[misc]
    assert audit_plan(plan, audio_file, source_sha256=sha256_of_file(audio_file)).ok
