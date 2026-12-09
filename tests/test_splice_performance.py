"""D5: one decode per cluster of joins, with the per-join result unchanged.

The point of the clustering is entirely invisible in the output -- the joins it
produces must be the ones the per-join path produced -- so these tests compare
the two paths on the same plan and count the ffmpeg decodes each one costs.
"""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_autopilot import splice as splice_mod
from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.config import AppConfig, SpliceConfig
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, SourceInfo
from podcast_autopilot.splice import _cluster_intervals, analyze_joins

RATE = 8000


@pytest.fixture
def counted_decodes(monkeypatch):
    """Counts `decode_pcm_s16le_mono` calls made from the splice engine."""
    calls: list[tuple[float, float]] = []
    original = splice_mod.decode_pcm_s16le_mono

    def counting(path, config=None, *, start=None, duration=None, sample_rate=None):
        calls.append((start, duration))
        return original(path, config, start=start, duration=duration, sample_rate=sample_rate)

    monkeypatch.setattr(splice_mod, "decode_pcm_s16le_mono", counting)
    return calls


@pytest.fixture
def per_join_path(monkeypatch):
    """Switch clustering off: one decode per analysis window, as before D5."""
    monkeypatch.setattr(splice_mod, "_cluster_intervals",
                        lambda intervals, *args, **kwargs: sorted(intervals))


def _write_bursts(path: Path, duration: float, cuts: list[tuple[float, float]]) -> None:
    """A tone bed with a quiet 300 ms room-tone pocket around every cut."""
    # float32 and a per-pocket room carrier: a 60-minute bed in float64 plus a
    # second full-length array is most of a gigabyte for one test.
    total = int(round(duration * RATE))
    times = np.arange(total, dtype=np.float32) / RATE
    samples = np.sin(2 * np.pi * 220.0 * times, dtype=np.float32) * 9000.0
    for start, end in cuts:
        for edge in (start, end):
            low = max(0, int(round((edge - 0.15) * RATE)))
            high = min(total, int(round((edge + 0.15) * RATE)))
            samples[low:high] = np.sin(2 * np.pi * 100.0 * times[low:high]) * 45.0
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(samples.astype("<i2").tobytes())


def _plan(audio: Path, duration: float, cuts: list[tuple[float, float]]) -> EditPlan:
    items: list[PlanItem] = []
    cursor = 0.0
    for index, (start, end) in enumerate(cuts):
        items.append(PlanItem(id=f"keep-{index:04d}", kind="keep", start=cursor, end=start))
        items.append(PlanItem(id=f"cut-{index:04d}", kind="cut", start=start, end=end, enabled=True))
        cursor = end
    items.append(PlanItem(id="keep-last", kind="keep", start=cursor, end=duration))
    return EditPlan(
        schema="podcast-autopilot.edit-plan/v1",
        created="2026-09-12T00:00:00+00:00",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=duration,
                          sr=RATE, channels=1),
        profile=ProfileInfo(name="test", max_removed_fraction=0.25),
        items=items,
    )


def _config() -> AppConfig:
    return AppConfig(splice=SpliceConfig(silence_db=-45.0))


def test_clusters_merge_windows_that_overlap_or_lie_within_four_seconds():
    assert _cluster_intervals([(0.0, 4.0), (3.0, 7.0)]) == [(0.0, 7.0)]
    assert _cluster_intervals([(0.0, 4.0), (8.0, 12.0)]) == [(0.0, 12.0)]  # exactly 4 s apart
    assert _cluster_intervals([(0.0, 4.0), (8.01, 12.0)]) == [(0.0, 4.0), (8.01, 12.0)]
    # A run of touching windows stops growing at the memory ceiling.
    chain = [(float(i) * 2.0, float(i) * 2.0 + 2.0) for i in range(60)]
    clusters = _cluster_intervals(chain)
    assert len(clusters) > 1
    assert all(end - start <= splice_mod.MAX_CLUSTER_S for start, end in clusters)


def test_clustered_analysis_matches_the_per_join_path(tmp_path, monkeypatch):
    audio = tmp_path / "bursts.wav"
    cuts = [(4.0 + index * 2.5, 4.2 + index * 2.5) for index in range(8)]
    _write_bursts(audio, 40.0, cuts)
    plan = _plan(audio, 40.0, cuts)

    clustered = [join.to_dict() for join in analyze_joins(plan, audio, None, _config())]
    monkeypatch.setattr(splice_mod, "_cluster_intervals",
                        lambda intervals, *args, **kwargs: sorted(intervals))
    per_join = [join.to_dict() for join in analyze_joins(plan, audio, None, _config())]

    assert clustered == per_join
    assert len(clustered) == len(cuts)


def test_two_hundred_cuts_cost_at_most_forty_decodes(tmp_path, counted_decodes):
    """200 cuts spread over a 60-minute part, in bursts a human would make."""
    duration = 3600.0
    cuts: list[tuple[float, float]] = []
    for burst in range(20):
        base = 30.0 + burst * 175.0
        cuts += [(base + index * 2.5, base + index * 2.5 + 0.2) for index in range(10)]
    audio = tmp_path / "long.wav"
    _write_bursts(audio, duration, cuts)
    plan = _plan(audio, duration, cuts)

    joins = analyze_joins(plan, audio, None, _config())

    assert len(joins) == 200
    assert len(counted_decodes) <= 40, len(counted_decodes)


def test_the_per_join_path_would_cost_one_decode_per_window(tmp_path, counted_decodes, per_join_path):
    """The same plan without clustering: the cost the clustering removes."""
    cuts = [(4.0 + index * 2.5, 4.2 + index * 2.5) for index in range(8)]
    audio = tmp_path / "bursts.wav"
    _write_bursts(audio, 40.0, cuts)
    analyze_joins(_plan(audio, 40.0, cuts), audio, None, _config())
    assert len(counted_decodes) == len(cuts)


# --- the sample rate a decoded window is positioned with (review 低-5) -------


def test_decode_honours_the_sample_rate_the_caller_will_assume(tmp_path: Path):
    audio = tmp_path / "tone.wav"
    _write_bursts(audio, 3.0, [(1.0, 1.2)])
    raw = splice_mod.decode_pcm_s16le_mono(audio, AppConfig(), start=0.0, duration=1.0,
                                           sample_rate=RATE * 2)
    # Without the rate the file's own 8 kHz comes back and every sample index
    # the caller computes as `round(t * 16000)` addresses the wrong moment.
    assert abs(len(raw) // 2 - RATE * 2) <= RATE // 10


def test_a_plan_whose_declared_rate_is_wrong_still_reads_the_right_audio(tmp_path: Path):
    """`_sample_rate` trusts `plan.source.sr` without probing (低-5).

    A re-encoded part or a hand-edited plan can therefore name a rate the file
    does not have; the decode now follows that rate, so `round(t * sr)` still
    addresses the sample it names and the joins are the file's own.
    """
    cuts = [(2.0, 2.5), (5.0, 5.6)]
    audio = tmp_path / "declared.wav"
    _write_bursts(audio, 9.0, cuts)
    truthful = _plan(audio, 9.0, cuts)
    misdeclared = truthful.model_copy(deep=True)
    misdeclared.source.sr = RATE * 2

    honest = [join.to_dict() for join in analyze_joins(truthful, audio, None, _config())]
    wrong_rate = [join.to_dict() for join in analyze_joins(misdeclared, audio, None, _config())]
    assert [value for row in wrong_rate for value in row["refined"]] == pytest.approx(
        [value for row in honest for value in row["refined"]], abs=0.03)
    assert [row["gap_source"] for row in wrong_rate] == [row["gap_source"] for row in honest]
