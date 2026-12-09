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


def test_benchmark_suite_skips_cases_that_ship_no_candidate_plan():
    """DEFAULT_CORPUS is an answer key, nothing more. Scoring it against itself
    made every metric 1.0 and all_passed true on any machine, broken planner
    included -- so a case with no candidate is now skipped, not invented."""
    suite_result = run_benchmark_suite()
    summary = suite_result["summary"]
    assert summary["total_cases"] == len(DEFAULT_CORPUS)
    assert summary["scored_cases"] == 0
    assert summary["skipped_cases"] == len(DEFAULT_CORPUS)
    assert summary["skipped"] == [case.case_id for case in DEFAULT_CORPUS]
    assert summary["all_passed"] is False
    assert suite_result["cases"] == []


def test_benchmark_suite_scores_an_injected_candidate_and_can_fail(tmp_path: Path):
    """A candidate that misses every gold cut must FAIL. If this ever passes,
    the runner has gone back to grading the answer key against itself."""
    case = DEFAULT_CORPUS[0]
    wrong = [PlanItem(id="wrong-0", kind="cut", start=13.5, end=14.5, enabled=True, reason="not a gold cut")]

    suite_result = run_benchmark_suite(candidate_items_by_case={c.case_id: wrong for c in DEFAULT_CORPUS})
    summary = suite_result["summary"]

    assert summary["scored_cases"] == len(DEFAULT_CORPUS)
    assert summary["skipped_cases"] == 0
    assert summary["all_passed"] is False
    assert summary["passed_cases"] < summary["scored_cases"]
    first = next(c for c in suite_result["cases"] if c["case_id"] == case.case_id)
    assert first["verdict"] == "FAIL"
    assert first["recall"] == 0.0


def test_benchmark_suite_passes_only_on_a_correct_candidate(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    case = DEFAULT_CORPUS[0]
    payload = case.to_dict()
    payload["candidate_cuts"] = [
        {"start": gc.start, "end": gc.end, "kind": gc.kind, "label": gc.label} for gc in case.gold_cuts
    ]
    (corpus / "case.json").write_text(json.dumps(payload), encoding="utf-8")

    suite_result = run_benchmark_suite(corpus)
    summary = suite_result["summary"]

    assert summary["scored_cases"] == 1
    assert summary["skipped_cases"] == 0
    assert summary["all_passed"] is True
    assert summary["average_human_score"] == 100.0
    assert summary["total_protected_violations"] == 0


def test_benchmark_suite_mixed_corpus_is_not_all_passed(tmp_path: Path):
    """One skipped case is enough to withhold the green light: a partially
    graded run must not read as a clean sweep."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    scored = DEFAULT_CORPUS[0].to_dict()
    scored["candidate_cuts"] = [
        {"start": gc.start, "end": gc.end, "kind": gc.kind, "label": gc.label} for gc in DEFAULT_CORPUS[0].gold_cuts
    ]
    (corpus / "a_scored.json").write_text(json.dumps(scored), encoding="utf-8")
    (corpus / "b_bare.json").write_text(json.dumps(DEFAULT_CORPUS[2].to_dict()), encoding="utf-8")

    summary = run_benchmark_suite(corpus)["summary"]

    assert summary["scored_cases"] == 1
    assert summary["passed_cases"] == 1
    assert summary["skipped"] == [DEFAULT_CORPUS[2].case_id]
    assert summary["all_passed"] is False


def test_benchmark_case_loads_a_candidate_plan_json_relative_to_the_corpus(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    case = DEFAULT_CORPUS[0]
    (corpus / "run-01.plan.json").write_text(
        json.dumps({"items": [
            {"id": f"cut-{i}", "kind": gc.kind, "start": gc.start, "end": gc.end, "enabled": True}
            for i, gc in enumerate(case.gold_cuts)
        ]}),
        encoding="utf-8",
    )
    payload = case.to_dict()
    payload["candidate_plan"] = "run-01.plan.json"
    (corpus / "case.json").write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_corpus(corpus)
    assert len(loaded) == 1
    assert loaded[0].candidate_plan == "run-01.plan.json"
    items = loaded[0].candidate_items()
    assert items is not None and len(items) == len(case.gold_cuts)

    summary = run_benchmark_suite(corpus)["summary"]
    assert summary["scored_cases"] == 1
    assert summary["all_passed"] is True


def test_benchmark_case_without_candidate_reports_none():
    assert DEFAULT_CORPUS[0].candidate_items() is None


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
