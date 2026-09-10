"""Evaluation benchmark engine comparing autonomous edits against human ground truth."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .plan import PlanItem


@dataclass
class GoldCut:
    start: float
    end: float
    kind: str = "cut"
    label: str = ""


@dataclass
class GoldProtected:
    start: float
    end: float
    label: str = ""


@dataclass
class BenchmarkCase:
    case_id: str
    title: str
    description: str
    duration: float
    gold_cuts: list[GoldCut] = field(default_factory=list)
    gold_protected: list[GoldProtected] = field(default_factory=list)
    # The plan under test. Either inline (`candidate_cuts`) or a plan.json
    # written by a real run (`candidate_plan`, resolved against `base_dir`).
    # Both stay None for a case that ships only an answer key; such a case is
    # reported as skipped rather than scored -- see run_benchmark_suite.
    candidate_cuts: Optional[list[GoldCut]] = None
    candidate_plan: Optional[str] = None
    base_dir: Optional[Path] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: Optional[Path] = None) -> BenchmarkCase:
        raw_candidates = data.get("candidate_cuts")
        return cls(
            candidate_cuts=None if raw_candidates is None else [
                GoldCut(
                    start=float(cc["start"]),
                    end=float(cc["end"]),
                    kind=cc.get("kind", "cut"),
                    label=cc.get("label", ""),
                )
                for cc in raw_candidates
            ],
            candidate_plan=data.get("candidate_plan"),
            base_dir=Path(base_dir) if base_dir is not None else None,
            case_id=data["case_id"],
            title=data.get("title", data.get("sample_id", data["case_id"])),
            description=data.get("description", ""),
            duration=float(data["duration"]),
            gold_cuts=[
                GoldCut(
                    start=float(gc["start"]),
                    end=float(gc["end"]),
                    kind=gc.get("kind", "cut"),
                    label=gc.get("label", ""),
                )
                for gc in data.get("gold_cuts", [])
            ],
            gold_protected=[
                GoldProtected(
                    start=float(gp["start"]),
                    end=float(gp["end"]),
                    label=gp.get("label", ""),
                )
                for gp in data.get("gold_protected", [])
            ],
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "case_id": self.case_id,
            "title": self.title,
            "description": self.description,
            "duration": self.duration,
            "gold_cuts": [asdict(gc) for gc in self.gold_cuts],
            "gold_protected": [asdict(gp) for gp in self.gold_protected],
        }
        if self.candidate_cuts is not None:
            payload["candidate_cuts"] = [asdict(cc) for cc in self.candidate_cuts]
        if self.candidate_plan:
            payload["candidate_plan"] = self.candidate_plan
        return payload

    def candidate_items(self) -> Optional[list[PlanItem]]:
        """The plan being graded for this case, or None when the case ships none.

        Never derived from `gold_cuts`: scoring the answer key against itself
        yields precision = recall = 1.0 for any planner, working or broken.
        """
        if self.candidate_cuts is not None:
            return [
                PlanItem(id=f"candidate-{idx}", kind=cc.kind, start=cc.start, end=cc.end, enabled=True, reason=cc.label)
                for idx, cc in enumerate(self.candidate_cuts)
            ]
        if self.candidate_plan:
            path = Path(self.candidate_plan)
            if not path.is_absolute():
                path = (self.base_dir or Path.cwd()) / path
            # Deliberately unguarded: a corpus that names a plan the runner
            # cannot read is a broken corpus, and swallowing that would put us
            # right back to reporting green for a benchmark that never ran.
            data = json.loads(path.read_text(encoding="utf-8"))
            return [PlanItem.model_validate(item) for item in data.get("items", [])]
        return None


@dataclass
class BenchmarkMetrics:
    case_id: str
    title: str
    total_duration_s: float
    gold_cuts_count: int
    proposed_cuts_count: int
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    f1: float
    temporal_iou: float
    protected_violations: int
    human_score: float
    verdict: str  # "PASS" | "FAIL"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _intervals_overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    inter = min(a_end, b_end) - max(a_start, b_start)
    return max(0.0, inter)


def _union_duration(intervals: list[tuple[float, float]]) -> float:
    if not intervals:
        return 0.0
    sorted_spans = sorted(intervals, key=lambda x: x[0])
    merged = []
    curr_start, curr_end = sorted_spans[0]
    for s, e in sorted_spans[1:]:
        if s <= curr_end:
            curr_end = max(curr_end, e)
        else:
            merged.append((curr_start, curr_end))
            curr_start, curr_end = s, e
    merged.append((curr_start, curr_end))
    return sum(e - s for s, e in merged)


def _intersection_duration(list_a: list[tuple[float, float]], list_b: list[tuple[float, float]]) -> float:
    total = 0.0
    for a_s, a_e in list_a:
        for b_s, b_e in list_b:
            total += _intervals_overlap(a_s, a_e, b_s, b_e)
    return total


def evaluate_plan(
    items: list[PlanItem],
    case: BenchmarkCase,
    overlap_threshold: float = 0.3,
) -> BenchmarkMetrics:
    """Evaluate proposed plan cuts against human ground-truth benchmark decisions."""
    proposed_cuts = [
        it for it in items
        if it.enabled and it.kind in {"cut", "filler", "repeat"}
    ]

    gold_intervals = [(gc.start, gc.end) for gc in case.gold_cuts]
    prop_intervals = [(it.start, it.end) for it in proposed_cuts]

    matched_gold = set()
    matched_proposed = set()

    for p_idx, prop in enumerate(proposed_cuts):
        for g_idx, gold in enumerate(case.gold_cuts):
            inter = _intervals_overlap(prop.start, prop.end, gold.start, gold.end)
            if inter > 0:
                union = max(prop.end, gold.end) - min(prop.start, gold.start)
                iou = inter / max(0.001, union)
                if iou >= overlap_threshold or inter >= 0.5 * (gold.end - gold.start):
                    matched_gold.add(g_idx)
                    matched_proposed.add(p_idx)

    tp = len(matched_proposed)
    fp = len(proposed_cuts) - tp
    fn = len(case.gold_cuts) - len(matched_gold)

    precision = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if len(case.gold_cuts) == 0 else 0.0)
    recall = len(matched_gold) / len(case.gold_cuts) if len(case.gold_cuts) > 0 else (1.0 if len(proposed_cuts) == 0 else 0.0)
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) > 0 else 0.0

    inter_dur = _intersection_duration(prop_intervals, gold_intervals)
    union_dur = _union_duration(prop_intervals + gold_intervals)
    temporal_iou = inter_dur / max(0.001, union_dur) if union_dur > 0 else 1.0

    protected_violations = 0
    for prot in case.gold_protected:
        for prop in proposed_cuts:
            if _intervals_overlap(prop.start, prop.end, prot.start, prot.end) > 0.01:
                protected_violations += 1

    score = (f1 * 75.0) + (temporal_iou * 25.0) - (protected_violations * 40.0)
    human_score = max(0.0, min(100.0, round(score, 1)))
    verdict = "PASS" if human_score >= 75.0 and protected_violations == 0 else "FAIL"

    return BenchmarkMetrics(
        case_id=case.case_id,
        title=case.title,
        total_duration_s=case.duration,
        gold_cuts_count=len(case.gold_cuts),
        proposed_cuts_count=len(proposed_cuts),
        true_positives=tp,
        false_positives=fp,
        false_negatives=fn,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
        temporal_iou=round(temporal_iou, 4),
        protected_violations=protected_violations,
        human_score=human_score,
        verdict=verdict,
    )


DEFAULT_CORPUS: list[BenchmarkCase] = [
    BenchmarkCase(
        case_id="case_01_interview_fillers",
        title="Dialogue with filler words and intro lock",
        description="Host dialogue containing filler words ('um', 'uh') with protected intro.",
        duration=15.0,
        gold_cuts=[
            GoldCut(start=3.2, end=3.8, kind="filler", label="um"),
            GoldCut(start=7.1, end=7.6, kind="filler", label="uh"),
            GoldCut(start=11.0, end=12.2, kind="cut", label="awkward silence"),
        ],
        gold_protected=[
            GoldProtected(start=0.0, end=3.0, label="guest name and show intro"),
        ],
    ),
    BenchmarkCase(
        case_id="case_02_retake_false_start",
        title="Host retake and stumble recovery",
        description="Host stumbles on first sentence take, then repeats cleanly.",
        duration=12.0,
        gold_cuts=[
            GoldCut(start=1.5, end=4.0, kind="repeat", label="stumbled false start"),
        ],
        gold_protected=[
            GoldProtected(start=4.5, end=11.5, label="clean retake sentence"),
        ],
    ),
    BenchmarkCase(
        case_id="case_03_dead_air_and_thud",
        title="Long dead air gap with mic bump",
        description="3.5-second silence gap while consulting notes, plus transient thud.",
        duration=18.0,
        gold_cuts=[
            GoldCut(start=5.0, end=8.2, kind="cut", label="dead air gap"),
            GoldCut(start=13.0, end=13.4, kind="cut", label="table thud"),
        ],
        gold_protected=[],
    ),
    BenchmarkCase(
        case_id="case_04_punchline_emphasis",
        title="Dramatic pause preceding punchline",
        description="Intentional rhetorical pause before key conclusion; must NOT be cut.",
        duration=10.0,
        gold_cuts=[],
        gold_protected=[
            GoldProtected(start=4.0, end=5.8, label="intentional dramatic silence"),
        ],
    ),
]


def load_corpus(corpus_dir: Optional[Path] = None) -> list[BenchmarkCase]:
    """Load benchmark cases from directory or fall back to DEFAULT_CORPUS."""
    if not corpus_dir or not Path(corpus_dir).is_dir():
        return DEFAULT_CORPUS

    cases = []
    for json_path in sorted(Path(corpus_dir).glob("*.json")):
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            cases.append(BenchmarkCase.from_dict(data, base_dir=Path(corpus_dir)))
        except Exception:
            continue
    return cases if cases else DEFAULT_CORPUS


def run_benchmark_suite(
    corpus_dir: Optional[Path] = None,
    candidate_items_by_case: Optional[dict[str, list[PlanItem]]] = None,
) -> dict[str, Any]:
    """Score each benchmark case's candidate plan against its human ground truth.

    A candidate must come from outside the answer key -- `candidate_items_by_case`
    (a real planner run wired in by the caller), the case's inline
    `candidate_cuts`, or the plan.json its `candidate_plan` names. A case with
    none of those is listed in `summary.skipped` and never scored, and any
    skipped case forces `summary.all_passed` to false.

    Falling back to `case.gold_cuts` as the candidate -- the previous
    behaviour -- made every metric 1.0 and `all_passed` true on any machine,
    including one where the planner was broken. The report was structurally
    incapable of failing, so an honest "skipped" is the only safe default.
    """
    cases = load_corpus(corpus_dir)
    results = []
    skipped: list[str] = []
    candidate_map = candidate_items_by_case or {}

    for case in cases:
        items = candidate_map.get(case.case_id)
        if items is None:
            items = case.candidate_items()
        if items is None:
            skipped.append(case.case_id)
            continue
        results.append(evaluate_plan(items, case))

    scored = len(results)
    passed = sum(1 for r in results if r.verdict == "PASS")
    avg_score = sum(r.human_score for r in results) / scored if scored > 0 else 0.0
    avg_f1 = sum(r.f1 for r in results) / scored if scored > 0 else 0.0
    total_violations = sum(r.protected_violations for r in results)

    return {
        "summary": {
            "total_cases": len(cases),
            "scored_cases": scored,
            "passed_cases": passed,
            "skipped_cases": len(skipped),
            "skipped": skipped,
            "all_passed": scored > 0 and passed == scored and not skipped,
            "average_human_score": round(avg_score, 1),
            "average_f1": round(avg_f1, 4),
            "total_protected_violations": total_violations,
        },
        "cases": [r.to_dict() for r in results],
    }
