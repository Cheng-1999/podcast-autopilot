from __future__ import annotations

from pathlib import Path

from podcast_autopilot.apply import FILLER_CROSSFADE_SECONDS, _carve_filler_cuts
from podcast_autopilot.plan import PlanItem


def test_disabled_filler_leaves_keep_segment_untouched():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    filler = [PlanItem(id="f1", kind="filler", start=4.0, end=4.2, enabled=False)]
    segments = _carve_filler_cuts(keep, filler)
    assert len(segments) == 1
    assert segments[0].start == 0.0 and segments[0].end == 10.0


def test_enabled_filler_splits_keep_segment_and_marks_fade_boundary():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    filler = [PlanItem(id="f1", kind="filler", start=4.0, end=4.2, enabled=True)]
    segments = _carve_filler_cuts(keep, filler)
    assert len(segments) == 2
    assert (segments[0].start, segments[0].end) == (0.0, 4.0)
    assert (segments[1].start, segments[1].end) == (4.2, 10.0)
    assert segments[0].fade_before is False
    assert segments[1].fade_before is True
    assert FILLER_CROSSFADE_SECONDS == 0.015


def test_multiple_enabled_fillers_in_one_keep_item():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    filler = [
        PlanItem(id="f1", kind="filler", start=2.0, end=2.2, enabled=True),
        PlanItem(id="f2", kind="filler", start=6.0, end=6.3, enabled=True),
    ]
    segments = _carve_filler_cuts(keep, filler)
    assert [(s.start, s.end) for s in segments] == [(0.0, 2.0), (2.2, 6.0), (6.3, 10.0)]
    assert [s.fade_before for s in segments] == [False, True, True]


def test_carve_filler_cuts_with_padding():
    keep = [PlanItem(id="a", kind="keep", start=1.0, end=9.0)]
    filler = [PlanItem(id="f1", kind="filler", start=4.0, end=4.2, enabled=True)]
    # With padding: start 4.0 - 0.2 = 3.8, end 4.2 + 0.1 = 4.3
    segments = _carve_filler_cuts(keep, filler, padding_start_s=0.2, padding_end_s=0.1)
    assert len(segments) == 2
    assert (segments[0].start, round(segments[0].end, 3)) == (1.0, 3.8)
    assert (round(segments[1].start, 3), segments[1].end) == (4.3, 9.0)

    # Padding clamped to cursor and keep.end: cut covers [1.0, 9.0] entirely, leaving 0 segments
    filler_edge = [PlanItem(id="f_edge", kind="filler", start=1.1, end=8.9, enabled=True)]
    segments_clamped = _carve_filler_cuts(keep, filler_edge, padding_start_s=0.5, padding_end_s=0.5)
    assert len(segments_clamped) == 0


def test_carve_filler_cuts_padding_at_keep_start_boundary_still_carves():
    # Regression for T-0023-P2 review finding: keep [0, 10], filler [0.1, 0.3],
    # padding_start_s=0.2 pushes the *padded* start to -0.1. Containment must
    # still be judged on the original [0.1, 0.3] bounds (inside keep), and the
    # cut extent clamped to the keep start -- not dropped entirely.
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    filler = [PlanItem(id="f1", kind="filler", start=0.1, end=0.3, enabled=True)]
    segments = _carve_filler_cuts(keep, filler, padding_start_s=0.2, padding_end_s=0.0)
    assert len(segments) == 1
    assert (segments[0].start, segments[0].end) == (0.3, 10.0)


def test_carve_filler_cuts_padding_at_keep_end_boundary_still_carves():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    filler = [PlanItem(id="f1", kind="filler", start=9.7, end=9.9, enabled=True)]
    segments = _carve_filler_cuts(keep, filler, padding_start_s=0.0, padding_end_s=0.2)
    assert len(segments) == 1
    assert (segments[0].start, segments[0].end) == (0.0, 9.7)


def test_carve_filler_cuts_padding_does_not_apply_to_unpadded_repeat_items():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    repeat = [PlanItem(id="repeat-0001", kind="repeat", start=0.1, end=0.3, enabled=True)]
    segments = _carve_filler_cuts(keep, [], padding_start_s=0.2, padding_end_s=0.2, unpadded_items=repeat)
    assert len(segments) == 2
    assert (segments[0].start, segments[0].end) == (0.0, 0.1)
    assert (segments[1].start, segments[1].end) == (0.3, 10.0)


def test_apply_plan_carves_enabled_filler_with_padding_at_keep_boundary(tmp_path):
    from podcast_autopilot.apply import apply_plan
    from podcast_autopilot.audit import sha256_of_file
    from podcast_autopilot.config import AppConfig
    from podcast_autopilot.ffmpeg import generate_synthetic_audio
    from podcast_autopilot.plan import EditPlan, ProfileInfo, RenderSettings, SourceInfo

    audio_path = tmp_path / "test_padding_boundary.wav"
    generate_synthetic_audio(audio_path, duration=6.0)

    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-07T00:00:00+00:00",
        source=SourceInfo(path=str(audio_path), sha256=sha256_of_file(audio_path), duration=6.0, sr=44100, channels=1),
        profile=ProfileInfo(name="test"),
        items=[
            PlanItem(id="a", kind="keep", start=0.0, end=6.0),
            # Filler sits right at the keep start; padding_start would push
            # the padded start negative if baked in before containment.
            PlanItem(id="filler-0001", kind="filler", start=0.05, end=0.3, enabled=True),
        ],
        render=RenderSettings(),
    )

    config = AppConfig(filler_carve_padding_start_s=0.2, filler_carve_padding_end_s=0.0)
    out_dir = tmp_path / "out"
    out_file = apply_plan(plan, audio_path, out_dir, config=config)
    assert out_file.is_file()

    from podcast_autopilot.probe import probe_audio

    info = probe_audio(out_file, config)
    # 6.0s source minus the ~0.25s filler cut (clamped to keep start); if the
    # filler were silently dropped (the bug), duration would stay near 6.0s.
    assert info["duration"] < 5.9


def test_enabled_repeat_item_is_carved_like_a_filler():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    repeat = [PlanItem(id="repeat-0001", kind="repeat", start=4.0, end=4.2, enabled=True)]
    segments = _carve_filler_cuts(keep, repeat)
    assert len(segments) == 2
    assert (segments[0].start, segments[0].end) == (0.0, 4.0)
    assert (segments[1].start, segments[1].end) == (4.2, 10.0)


def test_disabled_repeat_leaves_keep_segment_untouched():
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    repeat = [PlanItem(id="repeat-0001", kind="repeat", start=4.0, end=4.2, enabled=False)]
    segments = _carve_filler_cuts(keep, repeat)
    assert len(segments) == 1
    assert segments[0].start == 0.0 and segments[0].end == 10.0


def test_apply_plan_carves_an_enabled_repeat_item(tmp_path):
    from podcast_autopilot.apply import apply_plan
    from podcast_autopilot.audit import sha256_of_file
    from podcast_autopilot.ffmpeg import generate_synthetic_audio
    from podcast_autopilot.plan import EditPlan, ProfileInfo, RenderSettings, SourceInfo

    audio_path = tmp_path / "test_repeat.wav"
    generate_synthetic_audio(audio_path, duration=6.0)

    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-07T00:00:00+00:00",
        source=SourceInfo(path=str(audio_path), sha256=sha256_of_file(audio_path), duration=6.0, sr=44100, channels=1),
        profile=ProfileInfo(name="test"),
        items=[
            PlanItem(id="a", kind="keep", start=0.0, end=6.0),
            PlanItem(id="repeat-0001", kind="repeat", start=2.0, end=2.5, enabled=True),
        ],
        render=RenderSettings(),
    )

    out_dir = tmp_path / "out"
    out_file = apply_plan(plan, audio_path, out_dir)
    assert out_file.is_file()

    from podcast_autopilot.probe import probe_audio
    from podcast_autopilot.config import AppConfig

    info = probe_audio(out_file, AppConfig())
    # 6.0s source minus the 0.5s enabled repeat cut, allowing for crossfade overlap.
    assert info["duration"] < 5.8


def test_carve_filler_cuts_mixed_repeat_and_padded_filler_retracts_shared_span():
    # Regression for T-0023-P2-F2 review finding: keep [0,10], enabled repeat
    # [2,2.1] (unpadded), filler [2.15,2.3] with start padding 0.2. Sorting by
    # each item's raw (unpadded) start processes the repeat first and locks in
    # a [0,2) segment before the filler's *padded* start (2.15-0.2=1.95) is
    # considered, silently retaining the [1.95,2) span that should be cut.
    keep = [PlanItem(id="a", kind="keep", start=0.0, end=10.0)]
    repeat = [PlanItem(id="repeat-0001", kind="repeat", start=2.0, end=2.1, enabled=True)]
    filler = [PlanItem(id="filler-0001", kind="filler", start=2.15, end=2.3, enabled=True)]
    segments = _carve_filler_cuts(
        keep, filler, padding_start_s=0.2, padding_end_s=0.0, unpadded_items=repeat
    )
    assert len(segments) == 2
    assert (segments[0].start, round(segments[0].end, 3)) == (0.0, 1.95)
    assert (round(segments[1].start, 3), segments[1].end) == (2.3, 10.0)


def test_apply_plan_no_enabled_keeps_fallback_renders_full_audio(tmp_path):
    from podcast_autopilot.apply import apply_plan
    from podcast_autopilot.audit import sha256_of_file
    from podcast_autopilot.ffmpeg import generate_synthetic_audio
    from podcast_autopilot.plan import EditPlan, ProfileInfo, RenderSettings, SourceInfo

    audio_path = tmp_path / "test_fallback.wav"
    generate_synthetic_audio(audio_path, duration=2.0)

    # Plan with cuts all disabled and no explicit keep items
    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-07T00:00:00+00:00",
        source=SourceInfo(
            path=str(audio_path),
            sha256=sha256_of_file(audio_path),
            duration=2.0,
            sr=44100,
            channels=1,
        ),
        profile=ProfileInfo(name="test"),
        items=[
            PlanItem(id="cut-0001", kind="cut", start=0.5, end=1.0, enabled=False),
        ],
        render=RenderSettings(),
    )

    out_dir = tmp_path / "out"
    out_file = apply_plan(plan, audio_path, out_dir)
    assert out_file.is_file()


def test_apply_plan_renders_gain_and_crossfade_curve(tmp_path: Path, monkeypatch):
    """The filtergraph, not just "a file came out": deleting the gain/fade block
    in _build_filter_complex or hard-coding the curve still produces a valid
    non-empty WAV, so file existence proves nothing about this feature."""
    from podcast_autopilot import apply as apply_mod
    from podcast_autopilot.apply import apply_plan
    from podcast_autopilot.audit import sha256_of_file
    from podcast_autopilot.ffmpeg import generate_synthetic_audio
    from podcast_autopilot.plan import EditPlan, ProfileInfo, RenderSettings, SourceInfo

    audio_path = tmp_path / "test_gain.wav"
    generate_synthetic_audio(audio_path, duration=4.0)

    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-10T00:00:00+00:00",
        source=SourceInfo(
            path=str(audio_path),
            sha256=sha256_of_file(audio_path),
            duration=4.0,
            sr=44100,
            channels=1,
        ),
        profile=ProfileInfo(name="test"),
        items=[
            # Deliberately not adjacent: touching keeps are merged into one
            # contiguous segment (restoring an edit must not add a splice),
            # which would leave no acrossfade to assert the curve on.
            PlanItem(id="keep-1", kind="keep", start=0.0, end=1.8, gain_db=-3.0, fade_in_s=0.1),
            PlanItem(id="keep-2", kind="keep", start=2.0, end=4.0, gain_db=2.0, fade_out_s=0.1),
        ],
        render=RenderSettings(crossfade_ms=25, crossfade_curve="qsin"),
    )

    graph = _captured_filtergraph(monkeypatch, apply_mod, apply_plan, plan, audio_path, tmp_path / "out")

    assert graph.count("volume=") == 2
    assert "volume=-3.00dB" in graph
    assert "volume=2.00dB" in graph
    assert graph.count("afade=t=in") == 1
    assert "afade=t=in:st=0:d=0.1000:curve=qsin" in graph
    assert graph.count("afade=t=out") == 1
    # seg1 spans 2.0-4.0, so its 0.1 s fade-out starts 0.1 s before its own end.
    assert "afade=t=out:st=1.9000:d=0.1000:curve=qsin" in graph
    assert graph.count("acrossfade") == 1
    assert "c1=qsin:c2=qsin" in graph


def _captured_filtergraph(monkeypatch, apply_mod, apply_plan, plan, audio_path, out_dir) -> str:
    captured: dict[str, str] = {}

    def fake_run_ffmpeg(args, config=None):
        captured["graph"] = args[args.index("-filter_complex") + 1]
        Path(args[-1]).write_bytes(b"stub")

    monkeypatch.setattr(apply_mod, "run_ffmpeg", fake_run_ffmpeg)
    apply_plan(plan, audio_path, out_dir)
    return captured["graph"]

