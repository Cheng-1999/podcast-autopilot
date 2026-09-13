"""Part E2: one recording published as several episodes.

The edit is made and rendered once -- `apply` still writes one
`<part>.edited.wav` per part. Splits are boundaries in *source* time that
assemble turns into episode ranges by way of the receipt's segment map, so the
edited render is byte-identical with and without them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from podcast_autopilot import run as run_mod
from podcast_autopilot.apply import apply_plan_with_joins, output_time_for_source
from podcast_autopilot.assemble import ChapterEntry, EpisodeManifest
from podcast_autopilot.audit import MIN_SPLIT_GAP_S, audit_plan, sha256_of_file, split_errors
from podcast_autopilot.config import AppConfig, load_config
from podcast_autopilot.ffmpeg import run_ffmpeg
from podcast_autopilot.plan import (
    SCHEMA_ID,
    EditPlan,
    PlanItem,
    ProfileInfo,
    SourceInfo,
    SplitPoint,
    load_plan,
    plan_document,
    save_plan,
)
from podcast_autopilot.probe import probe_audio_format

DURATION = 120.0


def _plan(tmp_path: Path, items: list[PlanItem], splits: list[SplitPoint] | None = None,
          duration: float = DURATION) -> EditPlan:
    audio = tmp_path / "source.bin"
    if not audio.is_file():
        audio.write_bytes(b"stable bytes for a hash" * 500)
    return EditPlan(
        schema=SCHEMA_ID,
        created="2026-09-13T00:00:00+00:00",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=duration, sr=44100, channels=1),
        profile=ProfileInfo(name="test", max_removed_fraction=0.9),
        items=items,
        splits=splits or [],
    )


def _identity(duration: float = DURATION) -> list[PlanItem]:
    return [PlanItem(id="keep-0001", kind="keep", start=0.0, end=duration, reason="identity")]


# --- schema and round trip ---------------------------------------------------


def test_an_older_plan_without_splits_loads_with_an_empty_list_and_round_trips(tmp_path: Path):
    path = tmp_path / "plan.json"
    save_plan(_plan(tmp_path, _identity()), path)
    document = json.loads(path.read_text(encoding="utf-8"))
    # Never written when empty: the digest of every plan on disk is the editor
    # revision, the apply cache key and the export freshness check.
    assert "splits" not in document
    assert load_plan(path).splits == []

    original = path.read_bytes()
    save_plan(load_plan(path), path)
    assert path.read_bytes() == original


def test_a_plan_round_trips_its_splits(tmp_path: Path):
    path = tmp_path / "plan.json"
    plan = _plan(tmp_path, _identity(), [
        SplitPoint(id="split-0001", at=40.0, title="EP10 券商與投行", episode=10),
        SplitPoint(id="split-0002", at=80.0, title="EP11"),
    ])
    save_plan(plan, path)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["splits"][0] == {"id": "split-0001", "at": 40.0, "title": "EP10 券商與投行", "episode": 10}
    # A split without an explicit number does not write a null one.
    assert document["splits"][1] == {"id": "split-0002", "at": 80.0, "title": "EP11"}
    assert [split.at for split in load_plan(path).splits] == [40.0, 80.0]
    assert plan_document(load_plan(path)) == document


# --- validation --------------------------------------------------------------


def test_splits_must_be_strictly_increasing(tmp_path: Path):
    plan = _plan(tmp_path, _identity(), [
        SplitPoint(id="split-0001", at=80.0),
        SplitPoint(id="split-0002", at=40.0),
    ])
    errors = split_errors(plan)
    assert any("split-0002" in error and "not after the previous split" in error for error in errors)


def test_splits_closer_than_the_minimum_gap_are_refused(tmp_path: Path):
    plan = _plan(tmp_path, _identity(), [
        SplitPoint(id="split-0001", at=40.0),
        SplitPoint(id="split-0002", at=40.0 + MIN_SPLIT_GAP_S - 1.0),
    ])
    assert any("split-0002" in error and "at least" in error for error in split_errors(plan))
    ok = _plan(tmp_path, _identity(), [
        SplitPoint(id="split-0001", at=40.0),
        SplitPoint(id="split-0002", at=40.0 + MIN_SPLIT_GAP_S),
    ])
    assert split_errors(ok) == []


@pytest.mark.parametrize("at", [0.0, -1.0, DURATION, DURATION + 5.0])
def test_a_split_outside_the_recording_is_refused(tmp_path: Path, at: float):
    plan = _plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=at)])
    assert any("split-0001" in error and "outside the recording" in error for error in split_errors(plan))


def test_a_split_inside_an_enabled_cut_names_the_item(tmp_path: Path):
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=40.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=40.0, end=45.0, reason="tangent"),
        PlanItem(id="keep-0002", kind="keep", start=45.0, end=DURATION, reason="identity"),
    ]
    plan = _plan(tmp_path, items, [SplitPoint(id="split-0001", at=42.0)])
    assert any("split-0001" in error and "removed item cut-0001" in error for error in split_errors(plan))


def test_a_split_inside_a_mute_names_the_item(tmp_path: Path):
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=DURATION, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=40.0, end=45.0, reason="noise", mode="mute"),
    ]
    plan = _plan(tmp_path, items, [SplitPoint(id="split-0001", at=42.0)])
    assert any("split-0001" in error and "muted item cut-0001" in error for error in split_errors(plan))


def test_a_split_inside_a_protected_region_names_the_region(tmp_path: Path):
    items = [
        *_identity(),
        PlanItem(id="protect-0001", kind="protect", start=40.0, end=50.0, reason="sponsor read"),
    ]
    plan = _plan(tmp_path, items, [SplitPoint(id="split-0001", at=45.0)])
    assert any("split-0001" in error and "protected region protect-0001" in error for error in split_errors(plan))


def test_a_disabled_cut_does_not_block_a_split(tmp_path: Path):
    items = [
        *_identity(),
        PlanItem(id="cut-0001", kind="cut", start=40.0, end=45.0, reason="tangent", enabled=False),
    ]
    assert split_errors(_plan(tmp_path, items, [SplitPoint(id="split-0001", at=42.0)])) == []


def test_the_audit_is_the_gate_for_splits(tmp_path: Path):
    plan = _plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=DURATION + 1)])
    result = audit_plan(plan, Path(plan.source.path))
    assert not result.ok
    assert any("split-0001" in error for error in result.errors)


# --- the receipt's segment map -----------------------------------------------


def _tone(path: Path, duration: float, config: AppConfig, freq: int = 440) -> None:
    run_ffmpeg([
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={duration}",
        "-ac", "1", "-c:a", "pcm_f32le", str(path),
    ], config)


@pytest.fixture
def two_cut_render(tmp_path: Path):
    """A 30 s source rendered with two cuts, plus its segment map."""
    config = load_config(None)
    audio = tmp_path / "part.wav"
    _tone(audio, 30.0, config)
    source_duration = probe_audio_format(audio, config)["duration"]
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=5.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=5.0, end=8.0, reason="tangent"),
        PlanItem(id="keep-0002", kind="keep", start=8.0, end=20.0, reason="identity"),
        PlanItem(id="cut-0002", kind="cut", start=20.0, end=22.0, reason="tangent"),
        PlanItem(id="keep-0003", kind="keep", start=22.0, end=source_duration, reason="identity"),
    ]
    plan = EditPlan(
        schema=SCHEMA_ID,
        created="2026-09-13T00:00:00+00:00",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio),
                          duration=source_duration, sr=44100, channels=1),
        profile=ProfileInfo(name="test", max_removed_fraction=0.9),
        items=items,
    )
    rows: list[dict] = []
    rendered, _joins = apply_plan_with_joins(plan, audio, tmp_path / "render", config,
                                             measure=False, on_segments=rows.extend)
    return plan, audio, rendered, rows, config


def test_the_segment_map_matches_the_rendered_file(two_cut_render):
    _plan_obj, _audio, rendered, rows, config = two_cut_render
    assert [(row["source_start"], row["source_end"]) for row in rows] == [
        (0.0, 5.0), (8.0, 20.0), (22.0, 30.0),
    ]
    # Output offsets run forward and meet at each join; a segment starts
    # exactly one crossfade before the previous one ends, because the two
    # overlap for that long in the filtergraph.
    assert rows[0]["output_start"] == 0.0
    for previous, current in zip(rows, rows[1:]):
        overlap = previous["output_end"] - current["output_start"]
        assert 0.0 <= overlap <= 0.05
        assert current["output_start"] > previous["output_start"]
    # Exact intermediate offsets, not just "monotonic and close": charging a
    # join's overlap to the *previous* segment instead of the following one
    # would shift every intermediate output_start and still satisfy the loop
    # above, silently biasing `output_time_for_source` by up to a crossfade.
    assert rows[1]["output_start"] == pytest.approx(4.975, abs=1e-6)
    assert rows[2]["output_start"] == pytest.approx(16.95, abs=1e-6)
    # Each segment is exactly as long in the output as it is in the source: the
    # join costs time by pulling the next segment's *start* back, never by
    # shortening the segment already written.
    for row in rows:
        assert row["output_end"] - row["output_start"] == pytest.approx(
            row["source_end"] - row["source_start"], abs=1e-6)
    actual = probe_audio_format(rendered, config)["duration"]
    assert rows[-1]["output_end"] == pytest.approx(actual, abs=0.01)
    # A crossfade at each of the two joins shortens the output by that much.
    assert rows[-1]["output_end"] < 25.0


def test_a_split_inside_a_kept_span_maps_straight_through(two_cut_render):
    _plan_obj, _audio, _rendered, rows, _config = two_cut_render
    # 10 s of source is 2 s into the second kept span.
    expected = rows[1]["output_start"] + 2.0
    assert output_time_for_source(rows, 10.0) == pytest.approx(expected, abs=1e-6)


def test_a_split_inside_a_removed_span_snaps_to_the_next_kept_sample(two_cut_render):
    _plan_obj, _audio, _rendered, rows, _config = two_cut_render
    # 6.5 s of source was cut; the episode starts at the first surviving sample.
    assert output_time_for_source(rows, 6.5) == pytest.approx(rows[1]["output_start"], abs=1e-6)
    assert output_time_for_source(rows, 21.0) == pytest.approx(rows[2]["output_start"], abs=1e-6)


def test_source_times_outside_the_render_clamp_to_its_ends(two_cut_render):
    _plan_obj, _audio, _rendered, rows, _config = two_cut_render
    assert output_time_for_source(rows, -5.0) == 0.0
    assert output_time_for_source(rows, 1_000.0) == pytest.approx(rows[-1]["output_end"])
    assert output_time_for_source([], 5.0) == 0.0


def test_the_receipt_carries_the_segment_map(tmp_path: Path, two_cut_render):
    plan, audio, _rendered, rows, config = two_cut_render
    part_dir = tmp_path / "part"
    part_dir.mkdir()
    clean = part_dir / "part.clean.wav"
    clean.write_bytes(audio.read_bytes())
    plan.source.path = str(clean)
    plan.source.sha256 = sha256_of_file(clean)
    plan_path = part_dir / "plan.json"
    save_plan(plan, plan_path)

    run_mod.render_part_export(part_dir, plan, clean, config, plan_path=plan_path)
    receipt = json.loads((part_dir / "receipt.json").read_text(encoding="utf-8"))
    assert [(row["source_start"], row["source_end"]) for row in receipt["segments"]] == [
        (0.0, 5.0), (8.0, 20.0), (22.0, 30.0),
    ]
    assert run_mod.receipt_segments(part_dir / "receipt.json") == receipt["segments"]


def test_a_receipt_without_a_segment_map_reads_as_empty(tmp_path: Path):
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps({"schema": "x"}), encoding="utf-8")
    assert run_mod.receipt_segments(receipt) == []
    assert run_mod.receipt_segments(tmp_path / "missing.json") == []


# --- episode arithmetic ------------------------------------------------------


def _manifest(**overrides) -> EpisodeManifest:
    data = {"title": "Season opener", "episode": 9, "parts": ["part1.wav"]}
    data.update(overrides)
    return EpisodeManifest.model_validate(data)


def _part(stem: str, duration: float, splits: list[SplitPoint] | None = None) -> run_mod.PartSplits:
    """A part whose edited timeline is the source timeline (no cuts)."""
    segments = [{"source_start": 0.0, "source_end": duration, "output_start": 0.0, "output_end": duration}]
    return run_mod.PartSplits(stem=stem, edited_wav=Path(f"{stem}.edited.wav"), segments=segments,
                              splits=sorted(splits or [], key=lambda split: split.at),
                              edited_duration=duration)


def test_no_splits_is_one_episode_covering_everything():
    ranges = run_mod.episode_ranges(_manifest(), [_part("part1", 600.0)])
    assert len(ranges) == 1
    assert (ranges[0].episode, ranges[0].title) == (9, "Season opener")
    assert (ranges[0].programme_start, ranges[0].programme_end) == (0.0, 600.0)
    assert [(piece.output_start, piece.output_end) for piece in ranges[0].pieces] == [(0.0, 600.0)]


def test_one_split_makes_two_episodes_numbered_from_the_manifest():
    part = _part("part1", 600.0, [SplitPoint(id="split-0001", at=250.0, title="Second half", episode=10)])
    ranges = run_mod.episode_ranges(_manifest(), [part])
    assert [(r.episode, r.title, r.programme_start, r.programme_end) for r in ranges] == [
        (9, "Season opener", 0.0, 250.0),
        (10, "Second half", 250.0, 600.0),
    ]


def test_a_split_without_a_number_takes_the_next_one():
    part = _part("part1", 600.0, [
        SplitPoint(id="split-0001", at=200.0, title="Two"),
        SplitPoint(id="split-0002", at=400.0, title="Three"),
    ])
    assert [r.episode for r in run_mod.episode_ranges(_manifest(), [part])] == [9, 10, 11]


def test_a_split_without_a_title_inherits_the_manifest_title():
    part = _part("part1", 600.0, [SplitPoint(id="split-0001", at=200.0)])
    assert [r.title for r in run_mod.episode_ranges(_manifest(), [part])] == ["Season opener", "Season opener"]


def test_a_split_in_the_second_part_starts_an_episode_after_the_first_parts_content():
    parts = [
        _part("part1", 300.0),
        _part("part2", 400.0, [SplitPoint(id="split-0001", at=100.0, title="Later", episode=10)]),
    ]
    ranges = run_mod.episode_ranges(_manifest(parts=["part1.wav", "part2.wav"]), parts)
    assert [(r.episode, r.programme_start, r.programme_end) for r in ranges] == [
        (9, 0.0, 400.0),
        (10, 400.0, 700.0),
    ]
    # Episode 9 spans the whole of part 1 and the head of part 2.
    assert [(piece.part_index, piece.output_start, piece.output_end) for piece in ranges[0].pieces] == [
        (0, 0.0, 300.0), (1, 0.0, 100.0),
    ]
    assert [(piece.part_index, piece.output_start, piece.output_end) for piece in ranges[1].pieces] == [
        (1, 100.0, 400.0),
    ]


def test_a_split_in_each_part_is_applied_in_part_order():
    parts = [
        _part("part1", 300.0, [SplitPoint(id="split-0001", at=100.0, title="B")]),
        _part("part2", 300.0, [SplitPoint(id="split-0001", at=100.0, title="D")]),
    ]
    ranges = run_mod.episode_ranges(_manifest(parts=["part1.wav", "part2.wav"]), parts)
    assert [(r.episode, r.programme_start, r.programme_end) for r in ranges] == [
        (9, 0.0, 100.0), (10, 100.0, 400.0), (11, 400.0, 600.0),
    ]


def test_a_split_is_mapped_through_the_segment_map_not_taken_literally():
    # 200 s of source was removed before the split, so the boundary lands
    # 200 s earlier in the edited timeline.
    segments = [
        {"source_start": 0.0, "source_end": 100.0, "output_start": 0.0, "output_end": 100.0},
        {"source_start": 300.0, "source_end": 600.0, "output_start": 100.0, "output_end": 400.0},
    ]
    part = run_mod.PartSplits(stem="part1", edited_wav=Path("part1.edited.wav"), segments=segments,
                              splits=[SplitPoint(id="split-0001", at=350.0, episode=10)],
                              edited_duration=400.0)
    ranges = run_mod.episode_ranges(_manifest(), [part])
    assert ranges[0].programme_end == pytest.approx(150.0)
    assert ranges[1].programme_start == pytest.approx(150.0)


# --- chapters ----------------------------------------------------------------


def test_chapters_are_rebased_onto_each_episodes_own_timeline():
    chapters = [
        ChapterEntry(start="0:00", title="Intro"),
        ChapterEntry(start="2:00", title="Middle"),
        ChapterEntry(start="5:00", title="After the split"),
        ChapterEntry(start="8:00", title="Late"),
    ]
    first = run_mod.rebase_chapters(chapters, 0.0, 300.0)
    assert [(c.start, c.title) for c in first] == [("0.000", "Intro"), ("120.000", "Middle")]
    second = run_mod.rebase_chapters(chapters, 300.0, 600.0)
    # A chapter at exactly the split point starts the new episode.
    assert [(c.start, c.title) for c in second] == [("0.000", "After the split"), ("180.000", "Late")]


def test_a_chapter_straddling_a_split_belongs_to_the_later_episode():
    chapters = [ChapterEntry(start="100", title="Straddles")]
    assert run_mod.rebase_chapters(chapters, 0.0, 100.0) == []
    assert [c.start for c in run_mod.rebase_chapters(chapters, 100.0, 200.0)] == ["0.000"]


# --- the cache key -----------------------------------------------------------


def test_the_assemble_cache_key_changes_when_a_split_moves(tmp_path: Path):
    manifest_path = tmp_path / "episode.yaml"
    manifest_path.write_text(yaml.safe_dump({"title": "T", "episode": 1, "parts": ["p.wav"]}), encoding="utf-8")
    edited = tmp_path / "p.edited.wav"
    edited.write_bytes(b"edited audio bytes")

    none = [_part("p", 600.0)]
    one = [_part("p", 600.0, [SplitPoint(id="split-0001", at=200.0)])]
    moved = [_part("p", 600.0, [SplitPoint(id="split-0001", at=300.0)])]

    key_none = run_mod._assemble_cache_key(manifest_path, [edited], none)
    key_one = run_mod._assemble_cache_key(manifest_path, [edited], one)
    key_moved = run_mod._assemble_cache_key(manifest_path, [edited], moved)
    assert key_none != key_one != key_moved and key_none != key_moved
    # A project with no splits keys exactly as it did before Part E2.
    assert key_none == run_mod._hash_files(manifest_path, edited)


# --- rendering ---------------------------------------------------------------


@pytest.mark.parametrize("chapters", [False, True])
def test_two_episodes_are_assembled_from_a_split_recording(tmp_path: Path, chapters: bool):
    config = load_config(None)
    edited = tmp_path / "part1.edited.wav"
    _tone(edited, 90.0, config)
    manifest = _manifest(
        parts=[str(edited)],
        chapters=[{"start": "0:05", "title": "Opening"}, {"start": "0:45", "title": "After"}] if chapters else [],
    )
    part = run_mod.PartSplits(
        stem="part1", edited_wav=edited,
        segments=[{"source_start": 0.0, "source_end": 90.0, "output_start": 0.0, "output_end": 90.0}],
        splits=[SplitPoint(id="split-0001", at=40.0, title="Part two", episode=10)],
        edited_duration=90.0,
    )
    out_dir = tmp_path / "out"
    episodes = run_mod.render_episode_splits(manifest, tmp_path, out_dir, [part], config)

    assert [episode["episode"] for episode in episodes] == [9, 10]
    assert [episode["title"] for episode in episodes] == ["Season opener", "Part two"]
    for episode, expected in zip(episodes, (40.0, 50.0)):
        mp3 = Path(episode["output"])
        assert mp3 == out_dir / f"ep{episode['episode']:02d}" / f"ep{episode['episode']:02d}.mp3"
        assert mp3.is_file()
        assert Path(episode["receipt"]).is_file()
        # The episode MP3 is the edited-time range it was cut from.
        assert episode["duration"] == pytest.approx(expected, abs=0.05)
        assert episode["edited_duration"] == pytest.approx(expected, abs=1e-6)

    if chapters:
        first = json.loads(Path(episodes[0]["chapters_json"]).read_text(encoding="utf-8"))
        assert [entry["title"] for entry in first] == ["Opening"]
        assert first[0]["start"] == pytest.approx(5.0, abs=0.001)
        second = json.loads(Path(episodes[1]["chapters_json"]).read_text(encoding="utf-8"))
        assert [entry["title"] for entry in second] == ["After"]
        # 0:45 is 5 s after the 40 s split.
        assert second[0]["start"] == pytest.approx(5.0, abs=0.001)


def test_each_episode_is_tagged_with_its_own_number_and_title(tmp_path: Path):
    config = load_config(None)
    edited = tmp_path / "part1.edited.wav"
    _tone(edited, 90.0, config)
    manifest = _manifest(parts=[str(edited)])
    part = run_mod.PartSplits(
        stem="part1", edited_wav=edited,
        segments=[{"source_start": 0.0, "source_end": 90.0, "output_start": 0.0, "output_end": 90.0}],
        splits=[SplitPoint(id="split-0001", at=40.0, title="Part two", episode=10)],
        edited_duration=90.0,
    )
    episodes = run_mod.render_episode_splits(manifest, tmp_path, tmp_path / "out", [part], config)
    tags = probe_audio_format(Path(episodes[1]["output"]), config)
    second = json.loads(Path(episodes[1]["receipt"]).read_text(encoding="utf-8"))
    assert second["output"]["path"].endswith("ep10.mp3")
    assert tags["duration"] == pytest.approx(50.0, abs=0.05)


def test_a_two_part_recording_splits_across_the_part_boundary(tmp_path: Path):
    config = load_config(None)
    first = tmp_path / "part1.edited.wav"
    second = tmp_path / "part2.edited.wav"
    _tone(first, 60.0, config, freq=440)
    _tone(second, 60.0, config, freq=660)
    manifest = _manifest(parts=[str(first), str(second)])
    parts = [
        run_mod.PartSplits(stem="part1", edited_wav=first,
                           segments=[{"source_start": 0.0, "source_end": 60.0,
                                      "output_start": 0.0, "output_end": 60.0}],
                           splits=[], edited_duration=60.0),
        run_mod.PartSplits(stem="part2", edited_wav=second,
                           segments=[{"source_start": 0.0, "source_end": 60.0,
                                      "output_start": 0.0, "output_end": 60.0}],
                           splits=[SplitPoint(id="split-0001", at=30.0, title="Two", episode=10)],
                           edited_duration=60.0),
    ]
    episodes = run_mod.render_episode_splits(manifest, tmp_path, tmp_path / "out", parts, config)
    assert [episode["episode"] for episode in episodes] == [9, 10]
    # Episode 9 is part 1 plus the head of part 2, joined with a room-tone gap.
    assert episodes[0]["duration"] == pytest.approx(90.0 + run_mod.assemble_mod.ROOM_TONE_GAP_S, abs=0.05)
    assert episodes[1]["duration"] == pytest.approx(30.0, abs=0.05)


def test_the_edited_render_is_byte_identical_with_and_without_splits(tmp_path: Path):
    """Splitting is an assemble-time operation: `apply` never reads a split."""
    config = load_config(None)
    audio = tmp_path / "part.wav"
    _tone(audio, 20.0, config)
    duration = probe_audio_format(audio, config)["duration"]
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=8.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=8.0, end=10.0, reason="tangent"),
        PlanItem(id="keep-0002", kind="keep", start=10.0, end=duration, reason="identity"),
    ]
    source = SourceInfo(path=str(audio), sha256=sha256_of_file(audio),
                        duration=duration, sr=44100, channels=1)
    profile = ProfileInfo(name="test", max_removed_fraction=0.9)
    plain = EditPlan(schema=SCHEMA_ID, created="2026-09-13T00:00:00+00:00",
                     source=source, profile=profile, items=items)
    split = plain.model_copy(update={"splits": [SplitPoint(id="split-0001", at=12.0, episode=2)]})

    without, _ = apply_plan_with_joins(plain, audio, tmp_path / "a", config, measure=False)
    with_splits, _ = apply_plan_with_joins(split, audio, tmp_path / "b", config, measure=False)
    assert without.read_bytes() == with_splits.read_bytes()


def test_an_episode_with_no_audio_is_a_run_error(tmp_path: Path):
    config = load_config(None)
    edited = tmp_path / "part1.edited.wav"
    edited.write_bytes(b"never rendered")
    part = run_mod.PartSplits(stem="part1", edited_wav=edited, segments=[], splits=[], edited_duration=0.0)
    with pytest.raises(run_mod.RunError, match="has no audio"):
        run_mod.render_episode_splits(_manifest(parts=[str(edited)]), tmp_path, tmp_path / "out", [part], config)


def test_read_part_splits_reads_the_plan_and_the_receipt(tmp_path: Path):
    part_dir = tmp_path / "part"
    part_dir.mkdir()
    edited = part_dir / "voice.edited.wav"
    edited.write_bytes(b"pretend audio")
    plan = _plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=40.0, title="Two", episode=2)])
    save_plan(plan, part_dir / "plan.json")
    (part_dir / "receipt.json").write_text(json.dumps({"segments": [
        {"source_start": 0.0, "source_end": 60.0, "output_start": 0.0, "output_end": 55.0},
    ]}), encoding="utf-8")

    info = run_mod.read_part_splits(part_dir, edited)
    assert info.edited_duration == 55.0
    assert [split.id for split in info.splits] == ["split-0001"]

    # No plan and no receipt: nothing to split, and no crash.
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty = run_mod.read_part_splits(empty_dir, empty_dir / "missing.edited.wav")
    assert empty.splits == [] and empty.edited_duration == 0.0


def test_the_run_report_lists_every_episode(tmp_path: Path):
    report = run_mod.RunReport(
        episode_yaml=tmp_path / "demo.yaml", profile="default", profile_config_path=None,
        episode_root=tmp_path / "out" / "demo",
    )
    report.assemble_stage = run_mod.StageOutcome("assemble", "ran", 1.0)
    report.episodes = [
        {"episode": 9, "title": "Season opener", "output": tmp_path / "ep09.mp3", "duration": 1800.0},
        {"episode": 10, "title": "券商與投行", "output": tmp_path / "ep10.mp3", "duration": 1500.0},
    ]
    report.assemble_result = {"output": tmp_path / "ep09.mp3", "receipt": tmp_path / "r.json",
                              "duration": 1800.0, "loudness": {"input_i": -16.0, "input_tp": -1.5},
                              "episodes": report.episodes}
    text = run_mod.write_run_report(report, tmp_path / "RUN_REPORT.md").read_text(encoding="utf-8")
    assert "### Episodes (2)" in text
    assert "| 9 | Season opener | 1800.0s |" in text
    assert "券商與投行" in text


def test_the_segment_map_survives_a_mute(tmp_path: Path):
    """A mute keeps its duration, so its span is still in the map, in place."""
    config = load_config(None)
    audio = tmp_path / "part.wav"
    _tone(audio, 20.0, config)
    duration = probe_audio_format(audio, config)["duration"]
    # The shape the editor produces: the enclosing keep is carved around the
    # muted span, so the partition stays non-overlapping.
    items = [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=5.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=5.0, end=7.0, reason="noise", mode="mute"),
        PlanItem(id="keep-0002", kind="keep", start=7.0, end=duration, reason="identity"),
    ]
    plan = EditPlan(
        schema=SCHEMA_ID, created="2026-09-13T00:00:00+00:00",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio),
                          duration=duration, sr=44100, channels=1),
        profile=ProfileInfo(name="test", max_removed_fraction=0.9), items=items,
    )
    assert audit_plan(plan, audio).ok
    rows: list[dict] = []
    apply_plan_with_joins(plan, audio, tmp_path / "render", config, measure=False, on_segments=rows.extend)
    assert rows[-1]["output_end"] == pytest.approx(duration, abs=0.01)
    # 10 s of source is still 10 s into the output.
    assert output_time_for_source(rows, 10.0) == pytest.approx(10.0, abs=0.01)


# --- episode numbers may not collide (adversarial review #2) -------------------


def test_a_split_may_not_claim_the_manifests_own_episode_number(tmp_path: Path):
    plan = _plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=60.0, episode=9)])
    errors = split_errors(plan, episode=9)
    assert any("split-0001" in error and "already taken by the manifest" in error for error in errors)
    # ... and the same plan is fine against a manifest numbered differently.
    assert split_errors(plan, episode=8) == []


def test_two_splits_may_not_claim_the_same_episode_number(tmp_path: Path):
    plan = _plan(tmp_path, _identity(), [
        SplitPoint(id="split-0001", at=40.0, episode=10),
        SplitPoint(id="split-0002", at=80.0, episode=10),
    ])
    assert any("split-0002" in error and "ep10" in error for error in split_errors(plan))


def test_an_auto_numbered_split_that_lands_on_a_taken_number_is_refused(tmp_path: Path):
    # split-0001 takes 10 explicitly; split-0002 is auto ("one more") = 11,
    # which split-0003 also claims outright.
    plan = _plan(tmp_path, _identity(), [
        SplitPoint(id="split-0001", at=30.0, episode=10),
        SplitPoint(id="split-0002", at=60.0),
        SplitPoint(id="split-0003", at=90.0, episode=11),
    ])
    assert any("split-0003" in error and "ep11" in error for error in split_errors(plan, episode=9))


def test_the_audit_is_the_gate_for_colliding_episode_numbers(tmp_path: Path):
    plan = _plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=60.0, episode=9)])
    result = audit_plan(plan, Path(plan.source.path), episode=9)
    assert not result.ok
    assert any("split-0001" in error for error in result.errors)
    assert audit_plan(plan, Path(plan.source.path)).ok  # no manifest number, no way to know


def test_two_ranges_claiming_one_number_are_refused_before_any_ffmpeg(tmp_path: Path):
    part = _part("part1", 600.0, [SplitPoint(id="split-0001", at=200.0, title="Clash", episode=9)])
    ranges = run_mod.episode_ranges(_manifest(), [part])
    assert [r.episode for r in ranges] == [9, 9]
    errors = run_mod.episode_number_errors(ranges)
    assert len(errors) == 1 and "ep09" in errors[0]

    config = load_config(None)
    edited = tmp_path / "part1.edited.wav"
    _tone(edited, 4.0, config)
    clash = run_mod.PartSplits(
        stem="part1", edited_wav=edited,
        segments=[{"source_start": 0.0, "source_end": 600.0, "output_start": 0.0, "output_end": 600.0}],
        splits=[SplitPoint(id="split-0001", at=200.0, title="Clash", episode=9)], edited_duration=600.0)
    with pytest.raises(run_mod.RunError, match="claimed twice"):
        run_mod.render_episode_splits(_manifest(parts=[str(edited)]), tmp_path, tmp_path / "out", [clash], config)


# --- chapters are selected on the export's timeline, not the programme's ------


def test_chapter_bounds_account_for_the_intro_and_the_inter_part_gaps():
    parts = [
        _part("part1", 300.0),
        _part("part2", 400.0, [SplitPoint(id="split-0001", at=100.0, title="Later", episode=10)]),
    ]
    ranges = run_mod.episode_ranges(_manifest(parts=["part1.wav", "part2.wav"]), parts, lead_in=12.0)
    # Episode 1 keeps the original times (same intro, same start); episode 2
    # begins 12 s (intro) + 0.5 s (the room-tone gap between the two parts)
    # later on the chapter timeline than its raw programme offset of 400 s.
    assert (ranges[0].chapter_start, ranges[0].chapter_lead_in) == (0.0, 0.0)
    assert ranges[0].chapter_end == pytest.approx(412.5)
    assert ranges[1].chapter_start == pytest.approx(412.5)
    assert ranges[1].chapter_lead_in == pytest.approx(12.0)
    assert ranges[1].chapter_end == float("inf")


def test_a_chapter_inside_the_intro_window_stays_in_the_earlier_episode():
    """The bug this pins: with a 10 s intro and a split at 40 s, a chapter at
    0:45 is 35 s of programme -- five seconds *before* the split -- and used to
    be handed to the next episode and dropped inside its intro."""
    part = _part("part1", 90.0, [SplitPoint(id="split-0001", at=40.0, title="Two", episode=10)])
    ranges = run_mod.episode_ranges(_manifest(), [part], lead_in=10.0)
    chapters = [ChapterEntry(start="0:05", title="In the intro"),
                ChapterEntry(start="0:45", title="Just before the split"),
                ChapterEntry(start="0:55", title="Just after the split")]
    first = run_mod.rebase_chapters(chapters, ranges[0].chapter_start, ranges[0].chapter_end,
                                    ranges[0].chapter_lead_in)
    assert [(c.start, c.title) for c in first] == [("5.000", "In the intro"),
                                                   ("45.000", "Just before the split")]
    second = run_mod.rebase_chapters(chapters, ranges[1].chapter_start, ranges[1].chapter_end,
                                     ranges[1].chapter_lead_in)
    # 5 s of programme after the boundary, and after episode 2's own 10 s intro.
    assert [(c.start, c.title) for c in second] == [("15.000", "Just after the split")]


def test_a_split_render_with_an_intro_files_each_chapter_in_the_right_episode(tmp_path: Path):
    config = load_config(None)
    edited = tmp_path / "part1.edited.wav"
    intro = tmp_path / "intro.wav"
    _tone(edited, 90.0, config)
    _tone(intro, 10.0, config, freq=330)
    manifest = _manifest(parts=[str(edited)], intro=str(intro), chapters=[
        {"start": "0:45", "title": "Just before the split"},
        {"start": "0:55", "title": "Just after the split"},
    ])
    assert run_mod.manifest_lead_in(manifest, tmp_path, config) == pytest.approx(10.0, abs=0.05)
    part = run_mod.PartSplits(
        stem="part1", edited_wav=edited,
        segments=[{"source_start": 0.0, "source_end": 90.0, "output_start": 0.0, "output_end": 90.0}],
        splits=[SplitPoint(id="split-0001", at=40.0, title="Part two", episode=10)],
        edited_duration=90.0,
    )
    episodes = run_mod.render_episode_splits(manifest, tmp_path, tmp_path / "out", [part], config)
    assert [episode["episode"] for episode in episodes] == [9, 10]
    # Every episode carries the intro, so each is 10 s longer than its programme.
    assert episodes[0]["duration"] == pytest.approx(50.0, abs=0.05)
    assert episodes[1]["duration"] == pytest.approx(60.0, abs=0.05)
    first = json.loads(Path(episodes[0]["chapters_json"]).read_text(encoding="utf-8"))
    assert [(entry["title"], round(entry["start"], 3)) for entry in first] == [("Just before the split", 45.0)]
    second = json.loads(Path(episodes[1]["chapters_json"]).read_text(encoding="utf-8"))
    assert [(entry["title"], round(entry["start"], 3)) for entry in second] == [("Just after the split", 15.0)]


# --- degraded inputs (adversarial review #4, #9) ------------------------------


def test_moving_a_split_does_not_invalidate_the_apply_render(tmp_path: Path):
    """Splits live in plan.json but `apply` never reads them, so hashing the
    file re-rendered the whole part for a boundary move that cannot change a
    single byte of the output."""
    clean = tmp_path / "voice.clean.wav"
    clean.write_bytes(b"cleaned audio bytes")
    plan_path = tmp_path / "plan.json"

    save_plan(_plan(tmp_path, _identity()), plan_path)
    legacy = run_mod._apply_cache_key(plan_path, clean)
    assert legacy == run_mod._hash_files(plan_path, clean), "a splitless plan keys as it always did"

    save_plan(_plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=40.0)]), plan_path)
    one = run_mod._apply_cache_key(plan_path, clean)
    save_plan(_plan(tmp_path, _identity(), [SplitPoint(id="split-0001", at=70.0, title="Moved")]), plan_path)
    moved = run_mod._apply_cache_key(plan_path, clean)
    assert one == moved

    # An actual edit still invalidates it.
    save_plan(_plan(tmp_path, [
        PlanItem(id="keep-0001", kind="keep", start=0.0, end=50.0, reason="identity"),
        PlanItem(id="cut-0001", kind="cut", start=50.0, end=55.0, reason="manual"),
        PlanItem(id="keep-0002", kind="keep", start=55.0, end=DURATION, reason="identity"),
    ], [SplitPoint(id="split-0001", at=70.0, title="Moved")]), plan_path)
    assert run_mod._apply_cache_key(plan_path, clean) != moved


def test_a_split_on_a_part_with_no_segment_map_is_refused_not_guessed(tmp_path: Path):
    """A receipt predating Part E2 has no source->edited map. Taking `at`
    literally is wrong by the whole removed duration, so the render refuses."""
    part = run_mod.PartSplits(stem="part1", edited_wav=tmp_path / "part1.edited.wav", segments=[],
                              splits=[SplitPoint(id="split-0001", at=200.0, episode=10)],
                              edited_duration=400.0)
    errors = run_mod.missing_segment_map_errors([part])
    assert len(errors) == 1 and "part1" in errors[0] and "segment map" in errors[0]
    # Listing endpoints still answer: the part reads as one unsplit episode.
    assert [r.episode for r in run_mod.episode_ranges(_manifest(), [part])] == [9]
    with pytest.raises(run_mod.RunError, match="segment map"):
        run_mod.render_episode_splits(_manifest(), tmp_path, tmp_path / "out", [part], load_config(None))
