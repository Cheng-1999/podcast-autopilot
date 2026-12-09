"""Splice engine: boundary refinement, breath policy, gap, crossfade, measurement.

Fixtures are synthetic PCM built in-test: a 220 Hz carrier at speech level, the
same carrier 25 dB down for breaths, and a 100 Hz carrier far below the silence
threshold for room tone. The 100 Hz room carrier is deliberate -- its zero
crossings are 5 ms apart, so a boundary that claims to have snapped to one can
be checked against the samples instead of being taken on trust.
"""
from __future__ import annotations

import json
import math
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_autopilot import splice as splice_mod
from podcast_autopilot.apply import apply_plan_with_joins
from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.config import AppConfig, SpliceConfig
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, RenderSettings, SourceInfo, SpliceOverride
from podcast_autopilot.receipts import write_receipt
from podcast_autopilot.splice import Join, analyze_joins, measure_joins

RATE = 16000
LEVELS = {"speech": 12000.0, "breath": 700.0, "room": 60.0}


def build_wav(path: Path, layout: list[tuple[str, float]], rate: int = RATE) -> float:
    """Write a mono 16-bit WAV from `[(kind, end_time), ...]`; returns duration."""
    total = layout[-1][1]
    times = np.arange(int(round(total * rate))) / rate
    speech_carrier = np.sin(2 * np.pi * 220.0 * times)
    room_carrier = np.sin(2 * np.pi * 100.0 * times)
    samples = np.zeros_like(times)
    start = 0.0
    for kind, end in layout:
        mask = (times >= start - 1e-12) & (times < end)
        carrier = room_carrier if kind == "room" else speech_carrier
        samples[mask] = carrier[mask] * LEVELS[kind]
        start = end
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.astype("<i2").tobytes())
    return total


def make_plan(audio: Path, duration: float, items: list[PlanItem], *, max_removed: float = 0.25, **render) -> EditPlan:
    return EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-11T00:00:00+00:00",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=duration, sr=RATE, channels=1),
        profile=ProfileInfo(name="test", max_removed_fraction=max_removed),
        items=items,
        render=RenderSettings(**render),
    )


def config_with(**overrides) -> AppConfig:
    """An `AppConfig` whose splice policy uses an *absolute* silence threshold.

    The shipped default is relative (`"-30LU"`), which would make every test
    below depend on a loudnorm measurement of its own synthetic fixture. These
    fixtures are built at known levels (room tone ~-58 dBFS, breath ~-36 dBFS),
    so they pin -45 dBFS and test the refinement rules; the relative threshold
    has its own tests further down.
    """
    overrides.setdefault("silence_db", -45.0)
    return AppConfig(splice=SpliceConfig(**overrides))


def cut(start: float, end: float, item_id: str = "cut-1", **extra) -> PlanItem:
    return PlanItem(id=item_id, kind="cut", start=start, end=end, **extra)


def keep_and_cut(duration: float, start: float, end: float, **extra) -> list[PlanItem]:
    """The partition audit_plan requires: keep, cut, keep."""
    return [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=start),
        cut(start, end, **extra),
        PlanItem(id="keep-1", kind="keep", start=end, end=duration),
    ]


def read_samples(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float64), rate


# --- rules 1 and 2: word guard, snap to silence and to a zero crossing -------


def test_snap_moves_the_start_into_silence_and_lands_on_a_zero_crossing(tmp_path):
    audio = tmp_path / "snap.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 2.6), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.25, 2.35))
    # 57 ms deliberately lands off the room carrier's 5 ms zero-crossing grid,
    # and a 400 ms target leaves the remaining silence alone so this test only
    # measures rule 2.
    config = config_with(snap_window_ms=57, gap_target_ms=400, gap_max_ms=400)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.cut_id == "cut-1" and join.kind == "cut"
    # Rule 2: the start walks back into the silent run (window-limited), the
    # end walks forward, and both then land on the nearest zero crossing.
    assert join.refined[0] == pytest.approx(2.195, abs=1e-4)
    assert join.refined[1] == pytest.approx(2.405, abs=1e-4)
    assert any("snapped" in rule and "silence" in rule for rule in join.rules)
    assert sum("zero crossing" in rule for rule in join.rules) == 2

    samples, rate = read_samples(audio)
    for boundary in join.refined:
        index = int(round(boundary * rate))
        assert samples[index - 1] * samples[index] <= 0, f"{boundary} is not a zero crossing"


def test_the_word_guard_stops_the_start_at_the_previous_word_end(tmp_path):
    audio = tmp_path / "guard.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 2.9), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.60, 2.80))
    # Wide enough that only the word guard can stop the boundary.
    config = config_with(snap_window_ms=400, gap_target_ms=60, gap_min_ms=60, gap_max_ms=400)
    transcript = {"segments": [{"words": [
        {"word": "hello", "start": 1.0, "end": 2.30, "probability": 0.9},
        {"word": "world", "start": 2.95, "end": 3.5, "probability": 0.9},
    ]}]}

    guarded = analyze_joins(plan, audio, transcript, config)[0]
    unguarded = analyze_joins(plan, audio, None, config)[0]

    assert unguarded.refined[0] < 2.30, "without a transcript the detector reaches the silence start"
    assert guarded.refined[0] >= 2.30, "refinement must never move a boundary into a kept word"
    assert guarded.refined[1] <= 2.95
    assert any("previous word" in rule for rule in guarded.rules)


def test_a_cut_with_no_silence_or_speech_structure_is_left_exactly_as_approved(tmp_path):
    audio = tmp_path / "flat.wav"
    duration = build_wav(audio, [("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 4.0, 5.0))

    join = analyze_joins(plan, audio, None, config_with())[0]

    assert join.refined == (4.0, 5.0)
    assert join.gap_source == "none" and join.gap_ms == 0.0
    assert any("no silence within the window" in rule for rule in join.rules)


# --- rule 3: breath ---------------------------------------------------------


def _breath_fixture(tmp_path: Path):
    audio = tmp_path / "breath.wav"
    duration = build_wav(audio, [
        ("speech", 2.0), ("breath", 2.15), ("room", 2.40),
        ("speech", 3.0),
        ("room", 3.20), ("breath", 3.35), ("speech", 10.0),
    ])
    return audio, duration


@pytest.mark.parametrize("mode, expected_start, expected_end, label", [
    ("keep_one", 2.0, 3.2, "kept_right"),
    ("keep_left", 2.15, 3.35, "kept_left"),
    ("keep_right", 2.0, 3.2, "kept_right"),
])
def test_breath_policy_removes_exactly_one_breath(tmp_path, mode, expected_start, expected_end, label):
    audio, duration = _breath_fixture(tmp_path)
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.40, 3.00))
    config = config_with(breath=mode, snap_window_ms=500, gap_target_ms=200)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.refined[0] == pytest.approx(expected_start, abs=0.012)
    assert join.refined[1] == pytest.approx(expected_end, abs=0.012)
    assert join.breath == label


def test_breath_ignore_leaves_both_breaths_in_place(tmp_path):
    audio, duration = _breath_fixture(tmp_path)
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.40, 3.00))

    join = analyze_joins(plan, audio, None, config_with(breath="ignore", snap_window_ms=500))[0]

    assert join.breath == "ignored"
    assert join.refined[0] == pytest.approx(2.15, abs=0.012)
    assert join.refined[1] == pytest.approx(3.20, abs=0.012)


# --- rule 4: gap ------------------------------------------------------------


def test_excess_natural_silence_is_trimmed_to_the_gap_target(tmp_path):
    audio = tmp_path / "gap.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.40, 2.60))
    config = config_with(snap_window_ms=60, gap_target_ms=200)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.gap_source == "natural"
    assert join.gap_ms == pytest.approx(200.0, abs=12.0)
    assert join.refined[0] == pytest.approx(2.0, abs=0.012)
    assert join.refined[1] == pytest.approx(2.80, abs=0.012)
    assert any("gap trimmed" in rule for rule in join.rules)


def test_a_short_pause_is_padded_with_room_tone_from_the_quietest_window(tmp_path):
    audio = tmp_path / "tone.wav"
    duration = build_wav(audio, [
        ("speech", 1.0), ("room", 1.6), ("speech", 2.0), ("room", 2.05), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.05, 4.0))

    join = analyze_joins(plan, audio, None, config_with(gap_target_ms=200))[0]

    assert join.gap_source == "room_tone"
    assert join.gap_ms == pytest.approx(200.0, abs=1.0)
    assert join.room_tone_start is not None and 0.99 <= join.room_tone_start <= 1.3
    assert any("room tone inserted" in rule for rule in join.rules)


def test_room_tone_off_keeps_the_short_gap_and_flags_it(tmp_path):
    audio = tmp_path / "tone-off.wav"
    duration = build_wav(audio, [
        ("speech", 1.0), ("room", 1.6), ("speech", 2.0), ("room", 2.05), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.05, 4.0))

    join = analyze_joins(plan, audio, None, config_with(room_tone="off"))[0]

    assert join.gap_source in ("natural", "none")
    assert "gap_too_short" in join.flags
    assert splice_mod.listen_joins([join]) == [join]


def test_room_tone_window_finds_the_quietest_three_hundred_milliseconds(tmp_path):
    audio = tmp_path / "room.wav"
    build_wav(audio, [("speech", 1.0), ("room", 1.8), ("speech", 4.0)])

    start, length = splice_mod.room_tone_window(audio, AppConfig(), sample_rate=RATE)

    assert length == pytest.approx(0.3)
    assert 0.99 <= start <= 1.5


# --- rule 5: crossfade ------------------------------------------------------


def test_crossfade_is_short_and_triangular_when_both_sides_stay_silent(tmp_path):
    audio = tmp_path / "silent-join.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 2.6), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.25, 2.35))
    config = config_with(snap_window_ms=30, gap_target_ms=400, gap_max_ms=400)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.crossfade_ms == config.splice.crossfade_silence_ms
    assert join.curve == "tri"


def test_crossfade_is_equal_power_when_speech_reaches_the_boundary(tmp_path):
    audio = tmp_path / "speech-join.wav"
    duration = build_wav(audio, [("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 4.0, 5.0))

    join = analyze_joins(plan, audio, None, config_with())[0]

    assert join.crossfade_ms == 25.0
    assert join.curve == "qsin"


def test_a_zero_crossfade_plan_keeps_its_butt_join(tmp_path):
    audio = tmp_path / "butt.wav"
    duration = build_wav(audio, [("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 4.0, 5.0), crossfade_ms=0)

    join = analyze_joins(plan, audio, None, config_with())[0]

    assert join.crossfade_ms == 0.0


def test_per_item_overrides_win_over_the_profile(tmp_path):
    audio = tmp_path / "override.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    items = keep_and_cut(duration, 2.40, 2.60)
    items[1] = items[1].model_copy(update={"splice": SpliceOverride(snap=False, crossfade_ms=7)})
    plan = make_plan(audio, duration, items)

    join = analyze_joins(plan, audio, None, config_with())[0]

    assert join.refined == (2.40, 2.60), "snap: false must render exactly what the human approved"
    assert join.crossfade_ms == 7.0
    assert any("snapping disabled" in rule for rule in join.rules)


# --- rule 6: protected regions and the removal budget -----------------------


def test_a_protected_region_blocks_the_extension(tmp_path):
    audio = tmp_path / "protect.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    items = keep_and_cut(duration, 2.60, 2.80)
    items.append(PlanItem(id="protect-1", kind="protect", start=1.9, end=2.20))
    plan = make_plan(audio, duration, items)
    config = config_with(snap_window_ms=400)

    assert audit_plan(plan, audio).ok
    join = analyze_joins(plan, audio, None, config)[0]

    assert join.refined[0] >= 2.20
    assert any("protected region" in rule for rule in join.rules)


def test_the_removal_budget_caps_the_extension(tmp_path):
    audio = tmp_path / "budget.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.40, 2.85), max_removed=0.05)
    config = config_with(snap_window_ms=400)

    assert audit_plan(plan, audio).ok
    join = analyze_joins(plan, audio, None, config)[0]

    extension = (2.40 - join.refined[0]) + (join.refined[1] - 2.85)
    assert extension <= 0.05 + 1e-6
    assert (join.refined[1] - join.refined[0]) / duration < plan.profile.max_removed_fraction
    assert any("removal budget" in rule for rule in join.rules)


# --- rule 7: determinism ----------------------------------------------------


def test_the_same_inputs_produce_identical_joins(tmp_path):
    audio = tmp_path / "deterministic.wav"
    duration = build_wav(audio, [
        ("speech", 2.0), ("breath", 2.15), ("room", 2.4), ("speech", 4.0), ("room", 4.5), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=2.4),
        cut(2.4, 3.0, "cut-a"),
        PlanItem(id="keep-1", kind="keep", start=3.0, end=4.2),
        cut(4.2, 4.8, "cut-b"),
        PlanItem(id="keep-2", kind="keep", start=4.8, end=duration),
    ])
    config = config_with()

    first = [join.to_dict() for join in analyze_joins(plan, audio, None, config)]
    second = [join.to_dict() for join in analyze_joins(plan, audio, None, config)]

    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert splice_mod.splice_config_hash(config.splice) == splice_mod.splice_config_hash(config.splice)
    assert splice_mod.splice_config_hash(config.splice) != splice_mod.splice_config_hash(SpliceConfig(gap_target_ms=150))


def test_splice_disabled_analyses_nothing(tmp_path):
    audio = tmp_path / "off.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.4, 2.6))

    assert analyze_joins(plan, audio, None, config_with(enabled=False)) == []
    assert analyze_joins(plan, audio, None, None) == []


# --- rule 8: measurement ----------------------------------------------------


def _tone(path: Path, blocks: list[tuple[float, float]], rate: int = RATE) -> None:
    """`[(amplitude, end_time), ...]` as one continuous 220 Hz carrier."""
    total = blocks[-1][1]
    times = np.arange(int(round(total * rate))) / rate
    amplitude = np.zeros_like(times)
    start = 0.0
    for level, end in blocks:
        amplitude[(times >= start - 1e-12) & (times < end)] = level
        start = end
    samples = np.sin(2 * np.pi * 220.0 * times) * amplitude
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.astype("<i2").tobytes())


def test_measure_joins_flags_a_twenty_decibel_step(tmp_path):
    rendered = tmp_path / "step.wav"
    _tone(rendered, [(12000.0, 1.0), (1200.0, 2.0)])
    join = Join(cut_id="cut-1", kind="cut", requested=(1.0, 1.5), refined=(1.0, 1.5), output_time=1.0)

    measure_joins(rendered, [join], config_with())

    assert "level_jump" in join.flags
    assert join.score is not None and join.score < 0.6
    assert splice_mod.listen_joins([join]) == [join]


def test_measure_joins_flags_a_click(tmp_path):
    rendered = tmp_path / "click.wav"
    _tone(rendered, [(1200.0, 2.0)])
    with wave.open(str(rendered), "rb") as handle:
        rate = handle.getframerate()
        samples = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2").astype(np.int32)
    samples[int(rate * 1.0)] = 30000
    with wave.open(str(rendered), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.astype("<i2").tobytes())
    join = Join(cut_id="cut-1", kind="cut", requested=(1.0, 1.5), refined=(1.0, 1.5), output_time=1.0)

    measure_joins(rendered, [join], config_with())

    assert "click" in join.flags
    assert join.score is not None and join.score < 0.6


def test_a_clean_silent_join_scores_well(tmp_path):
    rendered = tmp_path / "clean.wav"
    _tone(rendered, [(12000.0, 1.0), (30.0, 1.4), (12000.0, 2.4)])
    join = Join(cut_id="cut-1", kind="cut", requested=(1.0, 1.5), refined=(1.0, 1.5),
                gap_ms=200.0, gap_source="natural", crossfade_ms=5.0, output_time=1.05)

    measure_joins(rendered, [join], config_with())

    assert join.flags == []
    assert join.score == 1.0


# --- render integration -----------------------------------------------------


def test_two_cut_plan_renders_the_predicted_duration_and_a_receipt_with_scores(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    duration = build_wav(audio, [
        ("speech", 2.0), ("room", 2.8), ("speech", 5.0), ("room", 5.8), ("speech", 12.0),
    ])
    plan = make_plan(audio, duration, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=3.0),
        cut(3.0, 4.0, "cut-a"),
        PlanItem(id="keep-1", kind="keep", start=4.0, end=6.0),
        cut(6.0, 7.0, "cut-b"),
        PlanItem(id="keep-2", kind="keep", start=7.0, end=duration),
    ])
    config = config_with(snap_window_ms=60, gap_target_ms=200)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({"schema": "podcast-autopilot.edit-plan/v1"}), encoding="utf-8")

    rendered, joins = apply_plan_with_joins(plan, audio, tmp_path / "out", config)

    assert len(joins) == 2
    assert all(join.output_time is not None for join in joins)
    assert all(join.score is not None for join in joins)

    expected = duration
    for join in joins:
        expected -= join.refined[1] - join.refined[0]
        base = join.crossfade_ms / 1000.0
        if join.gap_source == "room_tone":
            gap = join.gap_ms / 1000.0
            expected += gap - min(base, gap / 2) - min(base, gap / 2)
        else:
            expected -= base
    with wave.open(str(rendered), "rb") as handle:
        actual = handle.getnframes() / handle.getframerate()
    assert actual == pytest.approx(expected, abs=0.002)

    receipt_path = write_receipt(plan, audio, plan_path, rendered, tmp_path, config, joins=joins)
    receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    assert [entry["cut_id"] for entry in receipt["joins"]] == ["cut-a", "cut-b"]
    assert all(isinstance(entry["score"], float) for entry in receipt["joins"])
    assert receipt["splice"]["enabled"] is True
    assert receipt["splice"]["config_hash"] == splice_mod.splice_config_hash(config.splice)
    assert math.isfinite(receipt["joins"][0]["gap_ms"])


def test_a_config_without_a_splice_block_renders_exactly_the_approved_span(tmp_path):
    from types import SimpleNamespace

    audio = tmp_path / "legacy.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.4, 2.6), crossfade_ms=0)

    rendered, joins = apply_plan_with_joins(
        plan, audio, tmp_path / "out", SimpleNamespace(ffmpeg_path=None, filler_carve_padding_start_s=0.0, filler_carve_padding_end_s=0.0)
    )

    assert joins == []
    with wave.open(str(rendered), "rb") as handle:
        actual = handle.getnframes() / handle.getframerate()
    assert actual == pytest.approx(duration - 0.2, abs=0.002)


# --- regressions: room tone length, preview == export, colliding refinements -


def test_room_tone_longer_than_three_hundred_ms_is_quiet_for_its_whole_length(tmp_path):
    """F1: the gap is copied as one atrim of `gap_ms`, not of ROOM_TONE_S.

    A 400 ms gap taken from a window that was only measured quiet for its first
    300 ms splices real speech into every padded join, and `measure_joins`
    never looks inside the tone, so the join still scores 1.0.
    """
    audio = tmp_path / "long-gap.wav"
    # 350 ms of room at 1.0 is the *first* quietest 300 ms in the window and
    # would be chosen by a fixed-length measurement; only the 600 ms run at
    # 5.0 can actually supply a 400 ms gap.
    duration = build_wav(audio, [
        ("speech", 1.0), ("room", 1.35), ("speech", 2.0), ("room", 2.02),
        ("speech", 5.0), ("room", 5.6), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.02, 4.0))
    config = config_with(gap_target_ms=400, gap_max_ms=400)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.gap_source == "room_tone"
    assert 5.0 - 1e-6 <= join.room_tone_start <= 5.2 + 1e-6
    assert join.gap_ms == pytest.approx(400.0, abs=1.0)
    assert join.room_tone_start is not None
    gap_s = join.gap_ms / 1000.0
    assert join.room_tone_start + gap_s <= duration
    samples, rate = read_samples(audio)
    block = samples[int(join.room_tone_start * rate):int((join.room_tone_start + gap_s) * rate)]
    assert block.size > 0
    # Nothing above the room carrier: no breath, and certainly no speech.
    assert float(np.max(np.abs(block))) <= LEVELS["room"] * 1.05


def test_a_room_window_shorter_than_the_gap_is_not_used_as_room_tone(tmp_path):
    """F1: 350 ms of room cannot supply a 400 ms gap -- refuse, never overrun."""
    audio = tmp_path / "short-room.wav"
    duration = build_wav(audio, [
        ("speech", 1.0), ("room", 1.35), ("speech", 2.0), ("room", 2.02), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.02, 4.0))
    config = config_with(gap_target_ms=400, gap_max_ms=400)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.gap_source == "none"
    assert join.gap_ms == 0.0
    assert join.room_tone_start is None
    assert any("no room tone found" in rule for rule in join.rules)


def _two_cut_budget_plan(tmp_path) -> tuple[Path, EditPlan]:
    audio = tmp_path / "budget.wav"
    duration = build_wav(audio, [
        ("speech", 2.3), ("room", 2.9), ("speech", 5.3), ("room", 5.9), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=2.4),
        cut(2.4, 2.8, "cut-a"),
        PlanItem(id="keep-1", kind="keep", start=2.8, end=5.4),
        cut(5.4, 5.8, "cut-b"),
        PlanItem(id="keep-2", kind="keep", start=5.8, end=duration),
    ], max_removed=0.09)
    return audio, plan


def test_only_ids_refines_exactly_as_the_full_plan_does(tmp_path):
    """F2: the audition must equal the export.

    `cut-a` spends nearly all of the removal budget, so `cut-b` can barely
    move; analysing `cut-b` alone used to hand it the whole budget and
    advertise an extension the export would never make.
    """
    audio, plan = _two_cut_budget_plan(tmp_path)
    config = config_with(snap_window_ms=400, gap_target_ms=200)

    full = analyze_joins(plan, audio, None, config)
    only_b = analyze_joins(plan, audio, None, config, only_ids={"cut-b"})

    assert [join.cut_id for join in full] == ["cut-a", "cut-b"]
    assert [join.cut_id for join in only_b] == ["cut-b"]
    assert only_b[0].to_dict() == full[1].to_dict()
    # The budget really is the thing under test: cut-b is left at its approved
    # span because cut-a got there first.
    assert full[1].refined[0] == pytest.approx(5.4, abs=2e-3)
    assert full[0].refined[0] < 2.4 - 1e-3


def test_only_ids_sees_the_same_room_tone_as_the_full_plan(tmp_path):
    """F2: the shared room-tone window is scanned from every join's audio."""
    audio = tmp_path / "tone-shared.wav"
    duration = build_wav(audio, [
        ("speech", 1.0), ("room", 1.6), ("speech", 6.0), ("room", 6.05), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=1.2),
        cut(1.2, 1.4, "cut-a"),
        PlanItem(id="keep-1", kind="keep", start=1.4, end=6.05),
        cut(6.05, 8.0, "cut-b"),
        PlanItem(id="keep-2", kind="keep", start=8.0, end=duration),
    ])
    config = config_with(gap_target_ms=200)

    full = analyze_joins(plan, audio, None, config)
    only_b = analyze_joins(plan, audio, None, config, only_ids={"cut-b"})

    assert full[1].gap_source == "room_tone"
    assert only_b[0].room_tone_start == full[1].room_tone_start


def test_neighbouring_refinements_never_erase_the_keep_between_them(tmp_path):
    """F3: join N's end must not reach past join N+1's start.

    The 10 ms keep between the two approved spans used to be consumed by both
    refinements, dropped by `refine_segments`, and `cut-a` then had no boundary
    left in the output: `output_time` None, `score` null, invisible to listen.
    """
    audio = tmp_path / "collide.wav"
    duration = build_wav(audio, [
        ("speech", 2.0), ("room", 2.30), ("speech", 3.0), ("room", 3.04), ("speech", 10.0),
    ])
    plan = make_plan(audio, duration, [
        PlanItem(id="keep-0", kind="keep", start=0.0, end=2.10),
        cut(2.10, 3.02, "cut-a"),
        PlanItem(id="keep-1", kind="keep", start=3.02, end=3.03),
        cut(3.03, 4.00, "cut-b"),
        PlanItem(id="keep-2", kind="keep", start=4.00, end=duration),
    ])
    config = config_with(snap_window_ms=60, gap_target_ms=200)

    joins = analyze_joins(plan, audio, None, config)

    assert [join.cut_id for join in joins] == ["cut-a", "cut-b"]
    # Neither refinement may shrink the approved span ...
    assert joins[0].refined[1] >= 3.02 - 1e-9 and joins[1].refined[0] <= 3.03 + 1e-9
    # ... and they may not meet: a strictly positive keep fragment survives.
    assert joins[1].refined[0] - joins[0].refined[1] > 0.0

    rendered, rendered_joins = apply_plan_with_joins(plan, audio, tmp_path / "out", config)
    assert all(join.output_time is not None for join in rendered_joins)
    assert all(join.score is not None for join in rendered_joins)
    assert Path(rendered).is_file()


def test_a_gap_override_past_the_ceiling_reports_the_clamped_value(tmp_path):
    """F5: the rule line may not claim a target the policy immediately clamped."""
    audio = tmp_path / "clamped.wav"
    duration = build_wav(audio, [
        ("speech", 1.0), ("room", 1.6), ("speech", 2.0), ("room", 2.05), ("speech", 10.0),
    ])
    items = keep_and_cut(duration, 2.05, 4.0)
    items[1] = items[1].model_copy(update={"splice": SpliceOverride(gap_ms=1000)})
    plan = make_plan(audio, duration, items)

    join = analyze_joins(plan, audio, None, config_with())[0]

    assert join.gap_ms <= 400.0 + 1e-6
    assert any("clamped to 400 ms" in rule for rule in join.rules)
    assert not any(rule.endswith("overridden to 1000 ms") for rule in join.rules)


def test_room_tone_off_flags_any_gap_left_short_of_target(tmp_path):
    """F6: rule 4 flags a short gap, not only one below `gap_min_ms`."""
    audio = tmp_path / "short-gap.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 2.16), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.16, 4.0))
    config = config_with(room_tone="off", snap_window_ms=60, gap_target_ms=200, gap_min_ms=60)

    join = analyze_joins(plan, audio, None, config)[0]

    assert join.gap_source == "natural"
    assert 60.0 <= join.gap_ms < 200.0, "the gap is short of target but above gap_min_ms"
    assert "gap_too_short" in join.flags


def test_a_real_app_config_renders_a_shorter_file_than_no_splice_block(tmp_path):
    """The documented behaviour change, pinned as a duration.

    Every pre-splice `apply_plan` test dodges this: they pass `config=None`, a
    `SimpleNamespace`, a zero crossfade, or audio with no silence at all. This
    one renders the same plan both ways over audio that does have a pause.
    """
    from types import SimpleNamespace

    audio = tmp_path / "both-ways.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.40, 2.60))
    config = config_with(snap_window_ms=60, gap_target_ms=200)

    spliced, joins = apply_plan_with_joins(plan, audio, tmp_path / "spliced", config, measure=False)
    legacy, no_joins = apply_plan_with_joins(
        plan, audio, tmp_path / "legacy",
        SimpleNamespace(ffmpeg_path=None, filler_carve_padding_start_s=0.0, filler_carve_padding_end_s=0.0),
        measure=False,
    )

    assert no_joins == []
    assert len(joins) == 1 and joins[0].crossfade_ms == 25.0 and joins[0].curve == "qsin"
    with wave.open(str(legacy), "rb") as handle:
        legacy_s = handle.getnframes() / handle.getframerate()
    with wave.open(str(spliced), "rb") as handle:
        spliced_s = handle.getnframes() / handle.getframerate()

    # No splice block: the approved 200 ms, minus the plan's 20 ms crossfade.
    assert legacy_s == pytest.approx(duration - 0.2 - 0.02, abs=0.005)
    # With one: the boundaries walk out to the edges of the pause, the excess
    # pause is trimmed to the 200 ms target, and the join crossfade becomes
    # crossfade_speech_ms.
    assert spliced_s == pytest.approx(duration - 0.8 - 0.025, abs=0.02)


# --- the silence threshold: relative to programme loudness -------------------


def build_cleaned_wav(path: Path, layout: list[tuple[str, float]], rate: int = RATE) -> float:
    """A *cleaned* part: speech near -16 LUFS over a -40 dBFS room floor.

    `build_wav` above writes pauses at -58 dBFS, which no real recording has
    after denoise + loudnorm: the floor a cleaned podcast part actually carries
    sits around -40 dBFS, above the old fixed -45 dBFS threshold and therefore
    invisible to it. `"room"` blocks here are that floor, at a 100 Hz carrier so
    the zero-crossing search still has something to land on.
    """
    levels = {"speech": 8000.0, "room": 463.0}  # ~-15.3 dBFS RMS and ~-40 dBFS RMS
    total = layout[-1][1]
    times = np.arange(int(round(total * rate))) / rate
    samples = np.zeros_like(times)
    start = 0.0
    for kind, end in layout:
        mask = (times >= start - 1e-12) & (times < end)
        carrier = np.sin(2 * np.pi * (100.0 if kind == "room" else 220.0) * times)
        samples[mask] = carrier[mask] * levels[kind]
        start = end
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.astype("<i2").tobytes())
    return total


@pytest.mark.parametrize("value, lufs, expected", [
    ("-20LU", -16.5, -36.5),      # the default, on a cleaned part
    ("-20LU", -35.0, -55.0),      # the same policy on a raw take
    ("0LU", -16.0, -16.0),
    ("-45dB", -16.0, -45.0),      # absolute, loudness ignored
    ("-45", -16.0, -45.0),
    (-45.0, -16.0, -45.0),
    (-45, None, -45.0),           # absolute needs no measurement at all
])
def test_the_silence_threshold_resolves_relative_and_absolute_forms(value, lufs, expected):
    threshold, note = splice_mod.resolve_silence_db(value, lufs)
    assert threshold == pytest.approx(expected)
    assert note is None


@pytest.mark.parametrize("lufs", [None, float("nan"), float("-inf")])
def test_an_unmeasurable_loudness_falls_back_to_the_absolute_threshold(lufs):
    threshold, note = splice_mod.resolve_silence_db("-20LU", lufs)
    assert threshold == splice_mod.ABSOLUTE_SILENCE_FALLBACK_DB == -45.0
    assert note and "fell back to -45 dBFS" in note


def test_a_fallback_threshold_is_recorded_on_every_join(tmp_path, monkeypatch):
    audio = tmp_path / "unmeasurable.wav"
    duration = build_wav(audio, [("speech", 2.0), ("room", 3.0), ("speech", 10.0)])
    plan = make_plan(audio, duration, keep_and_cut(duration, 2.40, 2.60))
    monkeypatch.setattr(splice_mod, "integrated_loudness", lambda *a, **k: None)

    join = analyze_joins(plan, audio, None, AppConfig(splice=SpliceConfig(silence_db="-20LU")))[0]

    assert any("fell back to -45 dBFS" in rule for rule in join.rules)


@pytest.mark.parametrize("value", ["abc", "-45LUFS", "", "20LU", "5", None, [1], "--3dB"])
def test_a_malformed_or_positive_silence_threshold_is_refused(value):
    from podcast_autopilot.config import SpliceConfigError, _load_splice_config

    with pytest.raises(SpliceConfigError, match="silence_db"):
        _load_splice_config({"silence_db": value})


def test_a_valid_silence_threshold_keeps_its_form(tmp_path):
    from podcast_autopilot.config import _load_splice_config

    assert _load_splice_config({"silence_db": "-20 LU"}).silence_db == "-20LU"
    assert _load_splice_config({"silence_db": "-45dB"}).silence_db == -45.0
    assert _load_splice_config({"silence_db": -45}).silence_db == -45.0
    assert _load_splice_config({}).silence_db == SpliceConfig().silence_db


def test_the_default_relative_threshold_finds_a_pause_a_fixed_forty_five_cannot(tmp_path):
    """The EP5 defect, reduced: a -40 dBFS room floor is silence or it is not.

    At a fixed -45 dBFS no frame of the pause is below the threshold, the whole
    run classifies as content, and the join reports "no silence within the
    window" on both sides -- the cut stays exactly as approved. The default
    `-20LU` tracks the programme instead and finds the same pause.
    """
    audio = tmp_path / "cleaned.wav"
    duration = build_cleaned_wav(audio, [
        ("speech", 4.0), ("room", 6.0), ("speech", 12.0),
    ])
    plan = make_plan(audio, duration, keep_and_cut(duration, 4.80, 5.20))

    lufs = splice_mod.integrated_loudness(audio, AppConfig())
    assert lufs is not None and -20.0 < lufs < -12.0, "the fixture must be a cleaned-part loudness"
    relative, _ = splice_mod.silence_threshold(SpliceConfig(), audio, AppConfig())
    assert -45.0 < relative < -36.0, "the default must land between the room floor and -45 dBFS"

    fixed = analyze_joins(plan, audio, None, config_with(silence_db=-45.0, snap_window_ms=200))[0]
    followed = analyze_joins(plan, audio, None, config_with(silence_db="-20LU", snap_window_ms=200))[0]

    assert fixed.refined == (4.80, 5.20)
    assert sum("no silence within the window" in rule for rule in fixed.rules) == 2
    assert followed.refined[0] < 4.80 and followed.refined[1] > 5.20
    assert not any("no silence within the window" in rule for rule in followed.rules)
    assert followed.gap_source != "none"


def test_the_tighten_conversion_uses_the_same_resolved_threshold(tmp_path):
    """`tighten` marks on the same cleaned audio: candidates, not 60 drops.

    The editorial path detects silence with ffmpeg rather than 10 ms RMS frames,
    so this runs the real detector at the real resolved threshold -- the bug was
    that the two halves of the system disagreed about what silence is.
    """
    from dataclasses import replace as dataclass_replace

    from podcast_autopilot import ai_editorial as editorial
    from podcast_autopilot import pauses as pauses_mod

    audio = tmp_path / "tighten.wav"
    build_cleaned_wav(audio, [("speech", 4.0), ("room", 6.0), ("speech", 12.0)])
    marks = editorial.parse_editorial(
        {"marks": [{"kind": "tighten", "start": 3.0, "end": 7.0, "reason": "slow", "target_ms": 500}]},
        12.0,
    ).marks

    def convert(silence_db_setting):
        config = AppConfig(splice=SpliceConfig(silence_db=silence_db_setting))
        threshold, _ = splice_mod.silence_threshold(config.splice, audio, config)
        tuned = dataclass_replace(config, pauses=dataclass_replace(
            config.pauses, noise=f"{threshold:g}dB", min_duration=0.5 + editorial.MIN_TIGHTEN_CUT_S))
        silences = pauses_mod.detect_silences(audio, tuned)
        return threshold, editorial.convert_marks(marks, silences, silence_db=threshold)

    fixed_db, fixed = convert(-45.0)
    relative_db, followed = convert(SpliceConfig().silence_db)

    assert fixed.candidates == []
    # The drop names the pause the detector measured, not just the threshold
    # it looked at (C2): at -45 dBFS the room tone reads as content, so the
    # longest silent run inside the span is zero.
    assert fixed.dropped[0]["reason"] == "longest pause 0.00 s < target 0.50 s (silence below -45.0 dBFS)"
    [candidate] = followed.candidates
    assert relative_db > fixed_db
    # The 2 s pause keeps 500 ms centred in it and the rest becomes the cut.
    assert candidate["end"] - candidate["start"] == pytest.approx(1.5, abs=0.15)
    assert candidate["mark_kind"] == "tighten" and followed.dropped == []
