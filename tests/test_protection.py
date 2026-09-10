from types import SimpleNamespace

import pytest

from podcast_autopilot.apply import apply_plan
from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.plan import PlanItem, ProfileInfo, SourceInfo, make_identity_keep_plan, save_plan
from podcast_autopilot.protection import carry_protections


@pytest.fixture
def protected(tmp_path):
    audio = tmp_path / "source.wav"
    audio.write_bytes(b"stable source")
    source = SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=10, sr=48000, channels=2)
    plan = make_identity_keep_plan(source, ProfileInfo(name="test"), "2026-09-10")
    plan.items.append(PlanItem(id="protected", kind="protect", start=2, end=3))
    return audio, plan


@pytest.mark.parametrize("kind", ["cut", "filler", "repeat"])
def test_audit_rejects_protected_removal(protected, kind):
    audio, plan = protected
    plan.items.append(PlanItem(id="remove", kind=kind, start=2.5, end=2.8))
    result = audit_plan(plan, audio)
    assert not result.ok
    assert any("protected" in error for error in result.errors)


def test_touching_boundary_and_disabled_proposal_are_allowed(protected):
    audio, plan = protected
    plan.items.extend([
        PlanItem(id="disabled", kind="repeat", start=2.5, end=2.8, enabled=False),
        PlanItem(id="touching", kind="filler", start=3, end=3.1),
    ])
    assert audit_plan(plan, audio).ok


def test_padding_cannot_remove_protected_audio(protected, tmp_path):
    audio, plan = protected
    plan.items.append(PlanItem(id="filler", kind="filler", start=3.05, end=3.1))
    assert audit_plan(plan, audio).ok
    config = SimpleNamespace(filler_carve_padding_start_s=.1, filler_carve_padding_end_s=0)
    # Invalid WAV bytes deliberately ensure this fails before invoking FFmpeg.
    with pytest.raises(ValueError, match="configured cut padding"):
        apply_plan(plan, audio, tmp_path / "output", config)


def test_replanning_preserves_constraints_without_mutating_proposals(protected):
    _, previous = protected
    proposed = previous.model_copy(deep=True)
    proposed.items = [PlanItem(id="auto", kind="cut", start=2, end=4)]
    result = carry_protections(previous, proposed)
    assert next(item for item in result.items if item.id == "protected").enabled
    assert not next(item for item in result.items if item.id == "auto").enabled
    assert proposed.items[0].enabled


def test_changed_source_requires_disabling_protection(protected):
    _, previous = protected
    proposed = previous.model_copy(deep=True)
    proposed.source.sha256 = "new-source"
    proposed.items = []
    with pytest.raises(ValueError, match="Source audio changed"):
        carry_protections(previous, proposed)
    previous.items[-1].enabled = False
    assert carry_protections(previous, proposed) is proposed


def test_save_refuses_to_silently_discard_protection(protected, tmp_path):
    _, plan = protected
    path = tmp_path / "plan.json"
    save_plan(plan, path)
    original = path.read_bytes()
    proposed = plan.model_copy(update={"items": plan.items[:1]})
    with pytest.raises(ValueError, match="Refusing to discard"):
        save_plan(proposed, path)
    assert path.read_bytes() == original
    plan.items[-1].enabled = False
    save_plan(plan, path)
    save_plan(proposed, path)
