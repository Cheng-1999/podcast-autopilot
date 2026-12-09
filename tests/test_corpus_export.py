"""Part C4: an honest benchmark, built from decisions a human actually made.

`DEFAULT_CORPUS` is four hand-written cases invented alongside the planner, so
it can only ever confirm what the planner already does. This slice exports one
case per part from a real project -- `plan.json` as the human left it is the
answer key, `autopilot.json` is what the machine proposed -- and teaches the
benchmark to report the two numbers that differ operationally: what the
machine enabled by itself, and what it merely offered.
"""
from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.cli import app
from podcast_autopilot.eval_benchmark import BenchmarkCase, load_corpus, run_benchmark_suite
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, SourceInfo, save_plan

RATE = 16000
runner = CliRunner()


def _tone(path: Path, seconds: float) -> None:
    frames = bytearray()
    for index in range(int(seconds * RATE)):
        frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 300 * index / RATE)))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(bytes(frames))


@pytest.fixture
def project(tmp_path, monkeypatch):
    """An `out/` tree the shape a real run leaves behind, for one part."""
    monkeypatch.chdir(tmp_path)
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    manifest = episodes / "demo.yaml"
    manifest.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    audio = directory / "voice.clean.wav"
    _tone(audio, 60.0)
    (directory / "transcript.json").write_text('{"segments": [], "language": "en"}', encoding="utf-8")

    # What the human saved: two removals kept, one protected region, and one
    # proposal they left switched off.
    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1", created="2026-09-12",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=60.0, sr=RATE, channels=1),
        profile=ProfileInfo(name="default"),
        items=[
            PlanItem(id="keep-0", kind="keep", start=0.0, end=10.0),
            PlanItem(id="cut-1", kind="cut", start=10.0, end=12.0, reason="dead air"),
            PlanItem(id="keep-1", kind="keep", start=12.0, end=60.0),
            PlanItem(id="filler-1", kind="filler", start=20.0, end=20.4, reason="um", enabled=True),
            PlanItem(id="filler-2", kind="filler", start=30.0, end=30.4, reason="uh", enabled=False),
            PlanItem(id="protect-1", kind="protect", start=45.0, end=50.0, reason="sponsor read"),
        ],
    )
    save_plan(plan, directory / "plan.json")

    # What the machine proposed, tiers intact: one auto that the human kept,
    # one auto they did not want, one review they took, one review they left.
    (directory / "autopilot.json").write_text(json.dumps({
        "schema": "podcast-autopilot.autopilot/v1",
        "created": "2026-09-12T00:00:00+00:00",
        "source_sha256": plan.source.sha256,
        "mode": "full",
        "policy": {"mode": "full", "filler_mode": "cut"},
        "decisions": [
            {"item_id": "filler-1", "kind": "filler", "start": 20.0, "end": 20.4, "reason": "um",
             "confidence": 0.97, "tier": "auto", "rules": [], "mode": "cut"},
            {"item_id": "filler-9", "kind": "filler", "start": 55.0, "end": 55.4, "reason": "uh",
             "confidence": 0.91, "tier": "auto", "rules": [], "mode": "cut"},
            {"item_id": "cut-1", "kind": "cut", "start": 10.0, "end": 12.0, "reason": "dead air",
             "confidence": 0.7, "tier": "review", "rules": [], "mode": "cut"},
            {"item_id": "filler-2", "kind": "filler", "start": 30.0, "end": 30.4, "reason": "uh",
             "confidence": 0.6, "tier": "review", "rules": [], "mode": "cut"},
        ],
        "declined": ["filler-2"],
        "summary": {"auto": 2, "review": 2, "rejected": 0},
    }, indent=2), encoding="utf-8")
    return tmp_path, manifest, directory


def test_corpus_export_writes_one_case_per_part_from_the_saved_plan(project):
    root, manifest, _directory = project
    result = runner.invoke(app, ["corpus", "export", str(manifest), "--out", "benchmarks/corpus/real"])
    assert result.exit_code == 0, result.output

    case_path = root / "benchmarks" / "corpus" / "real" / "demo-voice.json"
    assert case_path.is_file()
    document = json.loads(case_path.read_text(encoding="utf-8"))

    # Gold = what the human left enabled, kind preserved.
    assert sorted((gold["start"], gold["end"], gold["kind"]) for gold in document["gold_cuts"]) == [
        (10.0, 12.0, "cut"), (20.0, 20.4, "filler"),
    ]
    assert [(g["start"], g["end"]) for g in document["gold_protected"]] == [(45.0, 50.0)]
    # Candidates = every decision, all tiers, with tier and confidence.
    assert {(c["item_id"], c["tier"]) for c in document["candidate_cuts"]} == {
        ("filler-1", "auto"), ("filler-9", "auto"), ("cut-1", "review"), ("filler-2", "review"),
    }
    assert document["declined"] == ["filler-2"]
    # Provenance, never content.
    assert document["source"]["audio_sha256"] and document["source"]["plan_sha256"]
    assert document["source"]["transcript_sha256"]
    assert "text" not in json.dumps(document)


def test_the_exported_case_loads_back_as_a_benchmark_case(project):
    root, manifest, _directory = project
    runner.invoke(app, ["corpus", "export", str(manifest)])
    cases = load_corpus(root / "benchmarks" / "corpus" / "real")
    assert [case.case_id for case in cases] == ["demo-voice"]
    assert isinstance(cases[0], BenchmarkCase)
    assert [item.id for item in cases[0].candidate_items()] == ["filler-1", "filler-9", "cut-1", "filler-2"]


def test_benchmark_reports_auto_and_auto_plus_review_and_names_the_auto_false_positives(project):
    root, manifest, _directory = project
    runner.invoke(app, ["corpus", "export", str(manifest)])
    report = run_benchmark_suite(root / "benchmarks" / "corpus" / "real")

    tiers = report["cases"][0]["tiers"]
    # Auto enabled two spans; only one of them is in the human's saved plan.
    assert tiers["auto"]["proposed"] == 2
    assert tiers["auto"]["true_positives"] == 1
    assert tiers["auto"]["false_positives"] == 1
    assert tiers["auto"]["precision"] == pytest.approx(0.5)
    assert tiers["auto"]["recall"] == pytest.approx(0.5)
    assert tiers["auto"]["false_positive_ids"] == ["filler-9"]
    # Offering the review tier as well finds both human decisions, at the cost
    # of one more proposal a human had to say no to.
    assert tiers["auto+review"]["recall"] == pytest.approx(1.0)
    assert tiers["auto+review"]["proposed"] == 4

    summary = report["summary"]["tiers"]
    assert summary["auto"]["precision"] == pytest.approx(0.5)
    assert summary["auto+review"]["recall"] == pytest.approx(1.0)
    assert summary["auto_false_positives"] == [{"case_id": "demo-voice", "id": "filler-9"}]


def test_a_corpus_without_tiers_reports_no_tier_breakdown():
    """The synthetic default corpus has no tiers to report, and must not have
    one invented for it."""
    report = run_benchmark_suite(None)
    assert report["summary"]["tiers"] == {}
    assert all(case["tiers"] == {} for case in report["cases"])


def test_corpus_export_fails_loudly_on_a_part_that_was_never_run(project):
    root, manifest, directory = project
    (directory / "plan.json").unlink()
    result = runner.invoke(app, ["corpus", "export", str(manifest)])
    assert result.exit_code == 1
    assert "is missing; run the pipeline first" in result.output


def test_the_exported_corpus_never_carries_a_spoken_word_or_a_models_prose(project):
    """C4: "no audio or transcript text is copied" -- including in the labels.

    A filler decision's reason is `filler:{the word that was said}` and an AI
    decision's reason is the model's sentence about the episode, so copying
    reasons verbatim put transcript words in a file a human is encouraged to
    commit. Only the detector's own name survives.
    """
    root, manifest, directory = project
    record = json.loads((directory / "autopilot.json").read_text(encoding="utf-8"))
    record["decisions"] = [
        dict(record["decisions"][0], reason="filler:zebra p=0.97"),
        dict(record["decisions"][1], reason="repeat:0.91"),
        dict(record["decisions"][2], reason="The host restates the Ontario ferry story twice"),
        dict(record["decisions"][3], reason="tighten: 4.0s -> 2.5s"),
    ]
    (directory / "autopilot.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    assert runner.invoke(app, ["corpus", "export", str(manifest)]).exit_code == 0
    document = (root / "benchmarks" / "corpus" / "real" / "demo-voice.json").read_text(encoding="utf-8")

    assert "zebra" not in document and "Ontario" not in document and "ferry" not in document
    assert "p=" not in document and "restates" not in document
    labels = [candidate["label"] for candidate in json.loads(document)["candidate_cuts"]]
    assert labels == ["filler", "repeat", "", "tighten"]
