from __future__ import annotations

import json
from pathlib import Path

from podcast_autopilot.eval_benchmark import (
    DEFAULT_CORPUS,
    BenchmarkCase,
    GoldCut,
    GoldProtected,
    evaluate_plan,
    load_corpus,
    run_benchmark_suite,
)
from podcast_autopilot.plan import PlanItem


def test_benchmark_gold_identity_passes_with_perfect_score():
    case = DEFAULT_CORPUS[0]  # interview fillers
    items = [
        PlanItem(id=f"cut-{i}", kind=gc.kind, start=gc.start, end=gc.end, enabled=True, reason=gc.label)
        for i, gc in enumerate(case.gold_cuts)
    ]
    metrics = evaluate_plan(items, case)
    assert metrics.verdict == "PASS"
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
    assert metrics.f1 == 1.0
    assert metrics.temporal_iou == 1.0
    assert metrics.protected_violations == 0
    assert metrics.human_score == 100.0


def test_benchmark_over_cuts_penalizes_precision():
    case = DEFAULT_CORPUS[0]
    # Include gold cuts plus 2 extra bogus cuts
    items = [
        PlanItem(id=f"cut-{i}", kind=gc.kind, start=gc.start, end=gc.end, enabled=True, reason=gc.label)
        for i, gc in enumerate(case.gold_cuts)
    ] + [
        PlanItem(id="bogus-1", kind="cut", start=4.5, end=5.5, enabled=True, reason="over-cut"),
        PlanItem(id="bogus-2", kind="cut", start=8.5, end=9.5, enabled=True, reason="over-cut"),
    ]
    metrics = evaluate_plan(items, case)
    assert metrics.precision < 1.0
    assert metrics.false_positives == 2
    assert metrics.f1 < 1.0
    assert metrics.human_score < 100.0


def test_benchmark_under_cuts_penalizes_recall():
    case = DEFAULT_CORPUS[0]
    # Miss the last 2 gold cuts
    items = [
        PlanItem(id="cut-0", kind=case.gold_cuts[0].kind, start=case.gold_cuts[0].start, end=case.gold_cuts[0].end, enabled=True)
    ]
    metrics = evaluate_plan(items, case)
    assert metrics.recall < 0.5
    assert metrics.false_negatives == 2
    assert metrics.verdict == "FAIL"


def test_benchmark_protected_region_violation_fails():
    case = DEFAULT_CORPUS[0]  # has protected [0.0, 3.0]
    items = [
        PlanItem(id=f"cut-{i}", kind=gc.kind, start=gc.start, end=gc.end, enabled=True, reason=gc.label)
        for i, gc in enumerate(case.gold_cuts)
    ] + [
        # Violation: cut inside protected region [0.0, 3.0]
        PlanItem(id="bad-cut", kind="cut", start=1.0, end=2.0, enabled=True, reason="cutting name"),
    ]
    metrics = evaluate_plan(items, case)
    assert metrics.protected_violations >= 1
    assert metrics.verdict == "FAIL"
    assert metrics.human_score < 75.0


def test_benchmark_suite_runner_outputs_summary():
    suite_result = run_benchmark_suite()
    summary = suite_result["summary"]
    assert summary["total_cases"] == len(DEFAULT_CORPUS)
    assert summary["all_passed"] is True
    assert summary["average_human_score"] == 100.0
    assert summary["total_protected_violations"] == 0
    assert len(suite_result["cases"]) == len(DEFAULT_CORPUS)


def test_benchmark_corpus_custom_dir_load(tmp_path: Path):
    case_file = tmp_path / "custom_case.json"
    case_data = {
        "case_id": "custom_01",
        "title": "Custom Test",
        "description": "Custom description",
        "duration": 20.0,
        "gold_cuts": [{"start": 1.0, "end": 2.0, "kind": "filler", "label": "um"}],
        "gold_protected": [{"start": 5.0, "end": 8.0, "label": "sponsor"}],
    }
    case_file.write_text(json.dumps(case_data), encoding="utf-8")

    loaded = load_corpus(tmp_path)
    assert len(loaded) == 1
    assert loaded[0].case_id == "custom_01"
    assert len(loaded[0].gold_cuts) == 1
    assert loaded[0].gold_cuts[0].start == 1.0
    assert len(loaded[0].gold_protected) == 1
