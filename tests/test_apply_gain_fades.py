"""Clip gain and clip fades, end to end.

Two layers, because either alone gives a false signal: filtergraph assertions
catch a feature that is wired up but never reaches ffmpeg (the shape that let
clip gain ship dead for every plan with a cut), and real ffmpeg renders with
measured RMS catch a filtergraph that is well-formed but wrong.
"""
from __future__ import annotations

import array
import math
import wave
from pathlib import Path

import pytest

from podcast_autopilot import apply as apply_mod
from podcast_autopilot.apply import _carve_filler_cuts, apply_plan
from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.ffmpeg import generate_synthetic_audio
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, RenderSettings, SourceInfo


def _plan(audio_path: Path, duration: float, items: list[PlanItem], **render) -> EditPlan:
    return EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-10T00:00:00+00:00",
        source=SourceInfo(
            path=str(audio_path),
            sha256=sha256_of_file(audio_path),
            duration=duration,
            sr=44100,
            channels=1,
        ),
        profile=ProfileInfo(name="test"),
        items=items,
        render=RenderSettings(**render),
    )


def _filtergraph(monkeypatch, plan: EditPlan, audio_path: Path, out_dir: Path) -> str:
    captured: dict[str, str] = {}

    def fake_run_ffmpeg(args, config=None):
        captured["graph"] = args[args.index("-filter_complex") + 1]
        Path(args[-1]).write_bytes(b"stub")

    monkeypatch.setattr(apply_mod, "run_ffmpeg", fake_run_ffmpeg)
    apply_plan(plan, audio_path, out_dir)
    return captured["graph"]


def _samples(path: Path, start_s: float = 0.0, end_s: float | None = None) -> array.array:
    """Signed 16-bit PCM samples of [start_s, end_s) as native ints."""
    with wave.open(str(path), "rb") as handle:
        assert handle.getsampwidth() == 2, "these fixtures are 16-bit PCM"
        rate = handle.getframerate()
        channels = handle.getnchannels()
        total = handle.getnframes()
        first = min(total, int(start_s * rate))
        last = total if end_s is None else min(total, int(end_s * rate))
        handle.setpos(first)
        raw = handle.readframes(max(0, last - first))
    values = array.array("h")
    values.frombytes(raw)
    if channels > 1:
        values = array.array("h", values[::channels])
    return values


def _rms_dbfs(samples: array.array) -> float:
    if not samples:
        return -math.inf
    mean_square = sum(float(v) * v for v in samples) / len(samples)
    if mean_square <= 0:
        return -math.inf
    return 20.0 * math.log10(math.sqrt(mean_square) / 32768.0)


# --- H1: gain/fade survive the derived-keep synthesis on a plan with cuts ---


def test_cut_plan_derives_keeps_that_inherit_clip_gain_and_fades(tmp_path, monkeypatch):
    """The editor's normal plan is one identity keep plus N cuts. apply_plan
    rebuilds the keeps from the cut complement, and used to build them bare --
    silently dropping every gain_db/fade the user set."""
    audio_path = tmp_path / "cut_plan.wav"
    generate_synthetic_audio(audio_path, duration=10.0)

    plan = _plan(
        audio_path,
        10.0,
        [
            PlanItem(id="keep-all", kind="keep", start=0.0, end=10.0, gain_db=-6.0, fade_in_s=0.25, fade_out_s=0.25),
            PlanItem(id="cut-1", kind="cut", start=4.0, end=5.0, enabled=True),
        ],
        crossfade_curve="qsin",
    )

    graph = _filtergraph(monkeypatch, plan, audio_path, tmp_path / "out")

    # Both derived keeps carry the gain; the fades land once each, not twice.
    assert graph.count("volume=-6.00dB") == 2
    assert graph.count("afade=t=in") == 1
    assert graph.count("afade=t=out") == 1
    assert "afade=t=in:st=0:d=0.2500:curve=qsin" in graph
    # The fade-out belongs to the last derived keep (5.0-10.0, 5 s long).
    assert "afade=t=out:st=4.7500:d=0.2500:curve=qsin" in graph


def test_gain_and_fades_on_a_cut_item_are_not_rendered(tmp_path, monkeypatch):
    """Documented in apply_plan's docstring: a cut span is removed, so there is
    no audio left for its gain/fade to act on. Silently ignored, not an error."""
    audio_path = tmp_path / "cut_gain.wav"
    generate_synthetic_audio(audio_path, duration=6.0)

    plan = _plan(
        audio_path,
        6.0,
        [
            PlanItem(id="keep-all", kind="keep", start=0.0, end=6.0),
            PlanItem(id="cut-1", kind="cut", start=2.0, end=3.0, enabled=True, gain_db=9.0, fade_in_s=0.3),
        ],
    )

    graph = _filtergraph(monkeypatch, plan, audio_path, tmp_path / "out")

    assert "volume=" not in graph
    assert "afade=" not in graph


def test_derived_keep_inherits_from_the_keep_that_covers_it(tmp_path, monkeypatch):
    """Two distinct keeps, one cut inside each: every derived span must take
    its gain from the keep it actually came from, not from the first one."""
    audio_path = tmp_path / "two_keeps.wav"
    generate_synthetic_audio(audio_path, duration=12.0)

    plan = _plan(
        audio_path,
        12.0,
        [
            PlanItem(id="keep-a", kind="keep", start=0.0, end=5.0, gain_db=-4.0),
            PlanItem(id="cut-a", kind="cut", start=2.0, end=2.5, enabled=True),
            PlanItem(id="cut-gap", kind="cut", start=5.0, end=6.0, enabled=True),
            PlanItem(id="keep-b", kind="keep", start=6.0, end=12.0, gain_db=8.0),
            PlanItem(id="cut-b", kind="cut", start=9.0, end=9.5, enabled=True),
        ],
    )

    graph = _filtergraph(monkeypatch, plan, audio_path, tmp_path / "out")

    assert graph.count("volume=-4.00dB") == 2
    assert graph.count("volume=8.00dB") == 2


# --- H2: carving must not multiply one clip's fades across its fragments ---


def test_carving_applies_fade_in_to_first_and_fade_out_to_last_fragment_only():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0, gain_db=-6.0, fade_in_s=0.5, fade_out_s=0.5)]
    fillers = [
        PlanItem(id="f1", kind="filler", start=3.0, end=3.5, enabled=True),
        PlanItem(id="f2", kind="filler", start=6.0, end=6.5, enabled=True),
    ]

    segments = _carve_filler_cuts(keep, fillers)

    assert len(segments) == 3
    # Gain is per-sample and does belong on every fragment.
    assert [seg.gain_db for seg in segments] == [-6.0, -6.0, -6.0]
    assert [seg.fade_in_s for seg in segments] == [0.5, None, None]
    assert [seg.fade_out_s for seg in segments] == [None, None, 0.5]


def test_carving_keeps_each_keeps_fades_separate():
    keeps = [
        PlanItem(id="a", kind="keep", start=0.0, end=5.0, fade_in_s=0.2, fade_out_s=0.2),
        PlanItem(id="b", kind="keep", start=6.0, end=10.0, fade_in_s=0.4, fade_out_s=0.4),
    ]
    fillers = [PlanItem(id="f1", kind="filler", start=2.0, end=2.5, enabled=True)]

    segments = _carve_filler_cuts(keeps, fillers)

    assert len(segments) == 3
    assert [seg.fade_in_s for seg in segments] == [0.2, None, 0.4]
    assert [seg.fade_out_s for seg in segments] == [None, 0.2, 0.4]


# --- Real ffmpeg renders: the numbers actually change in the audio ---


@pytest.mark.parametrize("gain_db", [-6.0, -12.0])
def test_clip_gain_lowers_measured_rms_by_the_requested_amount(tmp_path, gain_db):
    audio_path = tmp_path / "gain_source.wav"
    generate_synthetic_audio(audio_path, duration=3.0)

    plan = _plan(audio_path, 3.0, [PlanItem(id="keep-all", kind="keep", start=0.0, end=3.0, gain_db=gain_db)])
    out_file = apply_plan(plan, audio_path, tmp_path / "out")

    # Compare the same interior window on both sides so the crossfade-free
    # edges and any encoder priming cannot skew the ratio.
    before = _rms_dbfs(_samples(audio_path, 0.5, 2.5))
    after = _rms_dbfs(_samples(out_file, 0.5, 2.5))
    assert after == pytest.approx(before + gain_db, abs=0.5)


def test_clip_fade_in_silences_the_clip_start_and_not_its_body(tmp_path):
    audio_path = tmp_path / "fade_source.wav"
    generate_synthetic_audio(audio_path, duration=3.0)

    plan = _plan(audio_path, 3.0, [PlanItem(id="keep-all", kind="keep", start=0.0, end=3.0, fade_in_s=0.5)])
    out_file = apply_plan(plan, audio_path, tmp_path / "out")

    head = _rms_dbfs(_samples(out_file, 0.0, 0.05))
    body = _rms_dbfs(_samples(out_file, 0.4, 0.5))
    settled = _rms_dbfs(_samples(out_file, 1.0, 2.0))

    # A linear 0.5 s ramp is at ~5% amplitude across the first 50 ms (~-26 dB
    # of attenuation) and ~90% by 400-500 ms, so the gap is large and the
    # threshold does not need to track the exact curve shape.
    assert head < body - 15.0
    assert settled == pytest.approx(_rms_dbfs(_samples(audio_path, 1.0, 2.0)), abs=0.5)


def test_clip_fade_out_silences_the_clip_end(tmp_path):
    audio_path = tmp_path / "fade_out_source.wav"
    generate_synthetic_audio(audio_path, duration=3.0)

    plan = _plan(audio_path, 3.0, [PlanItem(id="keep-all", kind="keep", start=0.0, end=3.0, fade_out_s=0.5)])
    out_file = apply_plan(plan, audio_path, tmp_path / "out")

    tail = _rms_dbfs(_samples(out_file, 2.95, 3.0))
    body = _rms_dbfs(_samples(out_file, 1.0, 2.0))
    assert tail < body - 15.0


def test_editor_shape_plan_actually_renders_quieter_audio(tmp_path):
    """The H1 repro, rendered for real: identity keep(0, duration) + one cut,
    which is the shape every editor save produces. Before the derived keeps
    inherited gain, this output was bit-identical to no-gain."""
    audio_path = tmp_path / "editor_shape.wav"
    generate_synthetic_audio(audio_path, duration=8.0)

    plan = _plan(
        audio_path,
        8.0,
        [
            PlanItem(id="keep-all", kind="keep", start=0.0, end=8.0, gain_db=-6.0),
            PlanItem(id="cut-1", kind="cut", start=4.0, end=5.0, enabled=True),
        ],
    )
    out_file = apply_plan(plan, audio_path, tmp_path / "out")

    before = _rms_dbfs(_samples(audio_path, 0.5, 3.5))
    after = _rms_dbfs(_samples(out_file, 0.5, 3.5))
    assert after == pytest.approx(before - 6.0, abs=0.5)


def test_unknown_crossfade_curve_is_refused_at_the_render_boundary():
    """The curve is interpolated straight into -filter_complex. audit_plan
    rejects an unknown one, but apply_plan is also reachable from paths that
    never audited, so a hand-edited plan.json must not become a filtergraph."""
    segments = [apply_mod._RenderSegment(0.0, 1.0), apply_mod._RenderSegment(1.0, 2.0)]
    with pytest.raises(ValueError, match="unknown crossfade curve"):
        apply_mod._build_filter_complex(segments, 0.02, curve="tri[x];amovie=/etc/passwd")
    with pytest.raises(ValueError, match="unknown crossfade curve"):
        apply_mod._build_filter_complex(segments, 0.02, curve="")
    graph, _label = apply_mod._build_filter_complex(segments, 0.02, curve="qsin")
    assert "c1=qsin" in graph
