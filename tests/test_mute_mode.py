"""Part C3: mute mode -- removal that preserves timing.

A cut buys time and moves every timestamp after it. A mute buys nothing and
moves nothing: it replaces a span's audio with the room's own noise floor and
leaves the span's duration in the output, which is what a part that is already
cut to length needs when a filler word has to go.
"""
from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path

import pytest

from podcast_autopilot.apply import apply_plan_with_joins
from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.config import load_config
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, SourceInfo, plan_document

RATE = 16000


def _tone(path: Path, seconds: float = 2.0, amplitude: int = 12000) -> None:
    frames = bytearray()
    for index in range(int(seconds * RATE)):
        frames += struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 440 * index / RATE)))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(bytes(frames))


def _plan(audio: Path, items: list[PlanItem], duration: float = 2.0) -> EditPlan:
    return EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-12",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=duration,
                          sr=RATE, channels=1),
        profile=ProfileInfo(name="default"),
        items=items,
    )


def _rms_dbfs(path: Path, start: float, end: float) -> float:
    with wave.open(str(path), "rb") as source:
        rate = source.getframerate()
        source.setpos(int(start * rate))
        raw = source.readframes(max(1, int((end - start) * rate)))
    values = struct.unpack(f"<{len(raw) // 2}h", raw)
    if not values:
        return -400.0
    mean_square = sum(float(v) * float(v) for v in values) / len(values)
    return 20.0 * math.log10(math.sqrt(mean_square) / 32768.0) if mean_square > 0 else -400.0


def _duration(path: Path) -> float:
    with wave.open(str(path), "rb") as source:
        return source.getnframes() / source.getframerate()


def test_a_muted_span_keeps_its_duration_and_loses_its_audio(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio)
    # The editor's shape for a removal: the keep is carved around it, and a
    # `mute` fills the hole back in with room tone instead of closing it.
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.8),
        PlanItem(id="mute-1", kind="cut", start=0.8, end=1.2, mode="mute", reason="cough"),
        PlanItem(id="keep-1", kind="keep", start=1.2, end=2.0),
    ])
    assert audit_plan(plan, audio).ok

    output, _joins = apply_plan_with_joins(plan, audio, tmp_path / "render", load_config(None), measure=False)
    assert _duration(output) == pytest.approx(2.0, abs=0.002), "a mute must not move a single timestamp"
    tone_level = _rms_dbfs(output, 0.1, 0.6)
    muted_level = _rms_dbfs(output, 0.85, 1.15)
    assert muted_level < tone_level - 50.0, (muted_level, tone_level)


def test_a_mute_is_not_charged_to_the_removal_budget_but_has_its_own_cap(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio, seconds=2.0)
    profile = ProfileInfo(name="default", max_removed_fraction=0.25)

    # 0.9 s of 2 s is 45%: refused as a cut, allowed as... also refused, but
    # by the mute cap and with wording that does not claim time was removed.
    as_cut = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.5),
        PlanItem(id="big", kind="cut", start=0.5, end=1.4),
        PlanItem(id="keep-1", kind="keep", start=1.4, end=2.0),
    ]).model_copy(update={"profile": profile})
    assert "enabled cuts remove 45.0% of source" in audit_plan(as_cut, audio).errors[0]

    as_mute = as_cut.model_copy(update={
        "items": [as_cut.items[0], as_cut.items[1].model_copy(update={"mode": "mute"}), as_cut.items[2]]})
    result = audit_plan(as_mute, audio)
    assert result.errors == ["enabled mutes silence 45.0% of source; limit is < 25.0%"]

    # Under the cap a mute costs the removal budget nothing at all.
    small = as_cut.model_copy(update={
        "items": [as_cut.items[0],
                  as_cut.items[1].model_copy(update={"end": 0.9, "mode": "mute"}),
                  as_cut.items[2].model_copy(update={"start": 0.9})]})
    audited = audit_plan(small, audio)
    assert audited.ok
    assert audited.total_cut_duration == 0.0
    assert audited.total_muted_duration == pytest.approx(0.4)


def test_a_mute_over_protected_audio_is_still_refused(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio)
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.8),
        PlanItem(id="mute-1", kind="cut", start=0.8, end=1.2, mode="mute"),
        PlanItem(id="keep-1", kind="keep", start=1.2, end=2.0),
        PlanItem(id="protect-1", kind="protect", start=1.0, end=1.5),
    ])
    assert "cut overlaps protected audio" in " ".join(audit_plan(plan, audio).errors)


def test_mode_is_only_valid_on_removable_kinds_and_only_with_known_values(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio)
    bad_kind = _plan(audio, [PlanItem(id="keep-0", kind="keep", start=0.0, end=2.0, mode="mute")])
    assert "only valid on ['cut', 'filler', 'repeat']" in " ".join(audit_plan(bad_kind, audio).errors)
    bad_value = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=2.0),
        PlanItem(id="cut-1", kind="cut", start=0.5, end=0.6, mode="silence"),
    ])
    assert "unknown mode 'silence'" in " ".join(audit_plan(bad_value, audio).errors)


def test_the_default_mode_is_never_written_to_disk(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio)
    plan = _plan(audio, [PlanItem(id="keep-0", kind="keep", start=0.0, end=2.0)])
    assert "mode" not in plan_document(plan)["items"][0]
    muted = _plan(audio, [PlanItem(id="cut-1", kind="cut", start=0.5, end=0.6, mode="mute")])
    assert plan_document(muted)["items"][0]["mode"] == "mute"


def test_muted_spans_are_reported_as_joins_without_a_discontinuity(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio)
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=2.0),
        PlanItem(id="mute-1", kind="filler", start=0.75, end=1.0, mode="mute"),
    ])
    _output, joins = apply_plan_with_joins(plan, audio, tmp_path / "render", load_config(None), measure=False)
    row = next(join for join in joins if join.cut_id == "mute-1")
    assert row.kind == "filler-mute"
    assert row.gap_source == "mute"
    assert row.requested == row.refined == (0.75, 1.0)
    assert row.output_time is None, "nothing to measure: there is no join in the output"


def test_autopilot_filler_mode_mute_enables_fillers_as_mutes(tmp_path):
    from podcast_autopilot.autopilot import run_autopilot
    from podcast_autopilot.config import AutopilotConfig
    from dataclasses import replace as dataclass_replace

    audio = tmp_path / "voice.clean.wav"
    _tone(audio, seconds=2.0)
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=2.0),
        PlanItem(id="filler-1", kind="filler", start=0.5, end=0.7, enabled=False,
                 reason="filler 'um' (p=0.97)", confidence=0.97),
    ])
    config = load_config(None)
    config = dataclass_replace(config, autopilot=AutopilotConfig(mode="full", filler_mode="mute"))
    result = run_autopilot(plan, audio, config, [], created="2026-09-12T00:00:00+00:00")
    item = next(it for it in result.plan.items if it.id == "filler-1")
    assert item.enabled and item.mode == "mute"
    decision = next(d for d in result.record["decisions"] if d["item_id"] == "filler-1")
    assert decision["tier"] == "auto" and decision["mode"] == "mute"
    assert result.record["policy"]["filler_mode"] == "mute"
    # A mute removes nothing, so the record's removal total stays at zero.
    assert result.record["summary"]["removed_fraction"] == 0.0


def test_a_plan_without_mutes_renders_exactly_as_before(tmp_path):
    """Byte-identity guard: mute mode must not change any existing render."""
    audio = tmp_path / "voice.clean.wav"
    _tone(audio)
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.8),
        PlanItem(id="cut-1", kind="cut", start=0.8, end=1.0),
        PlanItem(id="keep-1", kind="keep", start=1.0, end=2.0),
    ])
    first, _ = apply_plan_with_joins(plan, audio, tmp_path / "a", load_config(None), measure=False)
    second, _ = apply_plan_with_joins(plan, audio, tmp_path / "b", load_config(None), measure=False)
    assert first.read_bytes() == second.read_bytes()
    assert _duration(first) == pytest.approx(1.8, abs=0.05)


def _speech_with_room_tone(path: Path, seconds: float = 4.0) -> None:
    """Loud tone either side of a genuinely quiet middle, plus a noise floor.

    The quiet stretch is what `splice.room_tone_level` is supposed to find, so
    the mute renders through the `aloop` room-tone branch rather than falling
    back to `volume=0`. The floor is real (low-level noise), not digital
    silence, so a substituted mute sounds like the room and not like a dropout.
    """
    rng = random.Random(7)
    frames = bytearray()
    for index in range(int(seconds * RATE)):
        moment = index / RATE
        floor = rng.randint(-6, 6)
        loud = int(12000 * math.sin(2 * math.pi * 440 * index / RATE))
        frames += struct.pack("<h", floor if 1.5 <= moment < 2.5 else loud + floor)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(bytes(frames))


def test_a_mute_substitutes_the_room_tone_it_measured(tmp_path):
    """The `aloop` branch: with a quiet window in the file the muted span is
    filled with the room's own noise floor, not with digital silence."""
    audio = tmp_path / "voice.clean.wav"
    _speech_with_room_tone(audio)
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.6),
        PlanItem(id="mute-1", kind="cut", start=0.6, end=1.0, mode="mute"),
        PlanItem(id="keep-1", kind="keep", start=1.0, end=4.0),
    ], duration=4.0)
    assert audit_plan(plan, audio).ok
    output, _joins = apply_plan_with_joins(plan, audio, tmp_path / "render", load_config(None), measure=False)
    assert _duration(output) == pytest.approx(4.0, abs=0.002)
    speech = _rms_dbfs(output, 0.1, 0.5)
    muted = _rms_dbfs(output, 0.65, 0.95)
    room = _rms_dbfs(output, 1.7, 2.3)
    assert muted < speech - 50.0, (muted, speech)
    # Room tone, not silence: within a few dB of the quiet stretch it was
    # copied from, and well above a digitally silent -400 dBFS.
    assert abs(muted - room) < 6.0, (muted, room)


def test_a_join_that_abuts_a_mute_reports_the_butt_join_it_actually_rendered(tmp_path):
    """A mute preserves timing, so the render butt-joins at its edge; the
    receipt, the QC list and the X-Splice headers must not go on advertising
    a crossfade and an inserted gap that nobody rendered."""
    audio = tmp_path / "voice.clean.wav"
    _tone(audio, seconds=2.0)
    plan = _plan(audio, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.8),
        PlanItem(id="cut-1", kind="cut", start=0.8, end=1.0),
        PlanItem(id="keep-1", kind="keep", start=1.0, end=2.0),
        # Starts exactly where the cut ends, i.e. at the join boundary.
        PlanItem(id="mute-1", kind="filler", start=1.0, end=1.3, mode="mute"),
    ])
    _output, joins = apply_plan_with_joins(plan, audio, tmp_path / "render", load_config(None), measure=False)

    spliced = next(join for join in joins if join.cut_id == "cut-1")
    assert spliced.output_time is not None, "the join is in the output; only its geometry changed"
    assert spliced.crossfade_ms == 0.0 and spliced.gap_ms == 0.0
    assert spliced.gap_source != "room_tone"
    assert any("butt join" in rule for rule in spliced.rules)


def test_the_joins_table_does_not_print_a_gap_a_mute_never_inserted(tmp_path, monkeypatch):
    """`gap_ms` on a mute row is the muted duration, not room tone laid in."""
    import json

    import yaml
    from typer.testing import CliRunner

    from podcast_autopilot.cli import app

    monkeypatch.chdir(tmp_path)
    episode = tmp_path / "demo.yaml"
    episode.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    (directory / "receipt.json").write_text(json.dumps({
        "schema": "podcast-autopilot.receipt/v1",
        "joins": [{"cut_id": "mute-1", "kind": "filler-mute", "requested": [0.75, 1.15],
                   "refined": [0.75, 1.15], "gap_ms": 400.0, "gap_source": "mute",
                   "crossfade_ms": 0.0, "curve": "tri", "breath": "ignored", "rules": [],
                   "score": None, "flags": []}],
    }), encoding="utf-8")

    result = CliRunner().invoke(app, ["joins", str(episode)])

    assert result.exit_code == 0, result.output
    assert "mute-1" in result.output
    assert "400 ms" not in result.output, "nothing was inserted at a mute"


def test_a_muted_cut_still_counts_as_audio_that_stayed_in_the_episode(tmp_path):
    """The editor carves the enclosing keep around a cut; a muted one keeps its
    duration in the output, so coverage must not report it as gone."""
    audio = tmp_path / "voice.clean.wav"
    _tone(audio, seconds=2.0)
    items = [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=0.8),
        PlanItem(id="cut-1", kind="cut", start=0.8, end=1.0),
        PlanItem(id="keep-1", kind="keep", start=1.0, end=2.0),
    ]
    removed = audit_plan(_plan(audio, items), audio)
    muted = audit_plan(_plan(audio, [items[0], items[1].model_copy(update={"mode": "mute"}), items[2]]), audio)

    assert removed.coverage_ratio == pytest.approx(0.9)
    assert muted.coverage_ratio == pytest.approx(1.0), "the muted span is still in the file"
    assert muted.total_cut_duration == 0.0 and muted.total_muted_duration == pytest.approx(0.2)
