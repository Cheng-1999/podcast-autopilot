from __future__ import annotations

from podcast_autopilot.plan import PlanItem
from podcast_autopilot.redundancy import detect_repeats, merge_repeat_items, repeat_plan_items
from podcast_autopilot.transcribe import Segment


def _seg(id_: int, start: float, end: float, text: str) -> Segment:
    return Segment(id=id_, start=start, end=end, text=text)


def test_exact_repeat_close_together_flags_both_excludes_keeper():
    segments = [
        _seg(0, 0.0, 4.0, "今天天氣真的非常好適合出門散步"),
        _seg(1, 5.0, 9.0, "今天天氣真的非常好適合出門散步"),
    ]
    candidates = detect_repeats(segments, min_similarity=0.6, window_s=120.0, min_chars=6)
    assert len(candidates) == 1
    assert candidates[0]["start"] == 0.0
    assert candidates[0]["end"] == 4.0
    assert candidates[0]["similarity"] == 1.0


def test_paraphrase_below_similarity_not_flagged():
    # Shares several 4-gram shingles with its neighbor (~0.32 Jaccard) but
    # stays below min_similarity, unlike the verbatim-repeat case above.
    segments = [
        _seg(0, 0.0, 4.0, "今天天氣真的非常好適合出門散步"),
        _seg(1, 5.0, 9.0, "今天天氣真的非常差不適合出門玩耍"),
    ]
    candidates = detect_repeats(segments, min_similarity=0.6, window_s=120.0, min_chars=6)
    assert candidates == []


def test_short_emphasis_repeat_under_min_chars_not_flagged():
    segments = [
        _seg(0, 0.0, 1.0, "對對對"),
        _seg(1, 1.5, 2.5, "對對對"),
    ]
    candidates = detect_repeats(segments, min_similarity=0.6, window_s=120.0, min_chars=6)
    assert candidates == []


def test_identical_sentences_outside_window_not_flagged():
    segments = [
        _seg(0, 0.0, 4.0, "今天天氣真的非常好適合出門散步"),
        _seg(1, 600.0, 604.0, "今天天氣真的非常好適合出門散步"),
    ]
    candidates = detect_repeats(segments, min_similarity=0.6, window_s=120.0, min_chars=6)
    assert candidates == []


def test_three_way_retake_cluster_emits_all_but_last():
    text = "這是一段測試用的重複句子内容"
    segments = [
        _seg(0, 0.0, 4.0, text),
        _seg(1, 5.0, 9.0, text),
        _seg(2, 10.0, 14.0, text),
    ]
    candidates = detect_repeats(segments, min_similarity=0.6, window_s=120.0, min_chars=6)
    assert len(candidates) == 2
    assert [c["start"] for c in candidates] == [0.0, 5.0]


def test_merge_repeat_items_preserves_human_enabled_on_boundary_shift():
    existing = [
        PlanItem(id="a", kind="keep", start=0.0, end=20.0),
        PlanItem(
            id="repeat-0001",
            kind="repeat",
            start=1.0,
            end=4.0,
            reason="repeat:1.00",
            enabled=True,
        ),
    ]
    # Re-run shifts the candidate's boundaries by a few hundred ms.
    candidates = [
        {"start": 1.2, "end": 4.3, "text": "重複句子", "similarity": 0.95},
    ]
    merged = merge_repeat_items(existing, candidates)
    repeats = {it.id: it for it in merged if it.kind == "repeat"}
    assert set(repeats) == {"repeat-0001"}
    assert repeats["repeat-0001"].enabled is True
    assert repeats["repeat-0001"].start == 1.2 and repeats["repeat-0001"].end == 4.3
    assert repeats["repeat-0001"].reason == "repeat:0.95"
    assert [it.kind for it in merged if it.kind != "repeat"] == ["keep"]


def test_merge_repeat_items_drops_stale_disabled_and_adds_new():
    existing = [
        PlanItem(id="repeat-0001", kind="repeat", start=1.0, end=4.0, enabled=False),
        PlanItem(id="repeat-0002", kind="repeat", start=50.0, end=53.0, enabled=True),
    ]
    # 0001 no longer matches (gone), 0002 unmatched but enabled (kept), one new candidate.
    candidates = [
        {"start": 100.0, "end": 103.0, "text": "新的重複句子", "similarity": 0.8},
    ]
    merged = merge_repeat_items(existing, candidates)
    repeats = {it.id: it for it in merged if it.kind == "repeat"}
    assert set(repeats) == {"repeat-0002", "repeat-0003"}
    assert repeats["repeat-0002"].enabled is True
    assert repeats["repeat-0003"].enabled is False
    assert repeats["repeat-0003"].start == 100.0


def test_repeat_plan_items_are_disabled_proposals():
    candidates = [{"start": 1.0, "end": 4.0, "text": "重複句子", "similarity": 0.9}]
    items = repeat_plan_items(candidates)
    assert len(items) == 1
    item = items[0]
    assert item.kind == "repeat"
    assert item.id == "repeat-0001"
    assert item.enabled is False
    assert item.reason == "repeat:0.90"
