"""Splice engine at its boundaries: the two HTTP endpoints, the CLI and the run report."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_autopilot import run as run_mod
from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.cli import app
from podcast_autopilot.config import AppConfig
from podcast_autopilot.plan import ProfileInfo, SourceInfo, make_identity_keep_plan, save_plan
from podcast_autopilot.server import create_app

from test_splice import build_wav

runner = CliRunner()

# speech, a 600 ms room-tone pause, speech, a shorter pause, speech.
LAYOUT = [("speech", 2.0), ("room", 2.6), ("speech", 5.0), ("room", 5.4), ("speech", 10.0)]


@pytest.fixture
def editor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text(
        yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8"
    )
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    audio = directory / "voice.clean.wav"
    duration = build_wav(audio, LAYOUT)
    plan = make_identity_keep_plan(
        SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=duration, sr=16000, channels=1),
        ProfileInfo(name="default"), "2026-09-11",
    )
    save_plan(plan, directory / "plan.json")
    application = create_app(tmp_path)
    with TestClient(application) as client:
        yield client, "/api/episodes/demo/parts/voice", directory


def cut_items():
    """One approved cut inside the first pause, as the partition audit requires."""
    return [
        {"id": "before", "kind": "keep", "start": 0, "end": 2.25},
        {"id": "manual", "kind": "cut", "start": 2.25, "end": 2.35},
        {"id": "after", "kind": "keep", "start": 2.35, "end": 10},
    ]


# --- POST .../editor/joins --------------------------------------------------


def test_joins_endpoint_reports_the_refinement_without_rendering(editor):
    client, base, directory = editor
    revision = client.get(base + "/editor").json()["revision"]
    before = (directory / "plan.json").read_bytes()

    response = client.post(base + "/editor/joins", json={"revision": revision, "items": cut_items()})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["splice"]["enabled"] is True
    assert len(body["joins"]) == 1
    join = body["joins"][0]
    assert join["cut_id"] == "manual" and join["kind"] == "cut"
    assert join["score"] is None, "nothing was rendered, so nothing can be scored"
    assert join["refined"][0] < 2.25 and join["refined"][1] > 2.35, "the pause around the cut must be refined"
    assert join["gap_source"] == "natural" and join["gap_ms"] == pytest.approx(200.0, abs=12.0)
    assert join["rules"]
    assert (directory / "plan.json").read_bytes() == before
    assert not list(directory.glob("*.edited.wav"))


def test_joins_endpoint_rejects_a_stale_revision_and_an_invalid_draft(editor):
    client, base, _directory = editor
    revision = client.get(base + "/editor").json()["revision"]

    stale = client.post(base + "/editor/joins", json={"revision": "0" * 64, "items": cut_items()})
    assert stale.status_code == 409, stale.text

    duplicated = cut_items() + [{"id": "manual", "kind": "cut", "start": 6.0, "end": 6.1}]
    assert client.post(base + "/editor/joins", json={"revision": revision, "items": duplicated}).status_code == 422

    out_of_range = cut_items()
    out_of_range[1]["end"] = 99.0
    assert client.post(base + "/editor/joins", json={"revision": revision, "items": out_of_range}).status_code == 422


# --- GET .../parts/{part}/joins ---------------------------------------------


def test_part_joins_are_404_until_a_receipt_records_them(editor):
    client, base, directory = editor
    assert client.get(base + "/joins").status_code == 404

    (directory / "receipt.json").write_text(json.dumps({
        "schema": "podcast-autopilot.receipt/v1",
        "created": "2026-09-11T00:00:00+00:00",
        "joins": [
            {"cut_id": "manual", "kind": "cut", "requested": [2.25, 2.35], "refined": [2.19, 2.41],
             "gap_ms": 200.0, "gap_source": "natural", "crossfade_ms": 5.0, "curve": "tri",
             "breath": "none_found", "rules": [], "score": 1.0, "flags": []},
            {"cut_id": "second", "kind": "cut", "requested": [5.0, 5.2], "refined": [5.0, 5.2],
             "gap_ms": 0.0, "gap_source": "none", "crossfade_ms": 25.0, "curve": "qsin",
             "breath": "none_found", "rules": [], "score": 0.55, "flags": ["level_jump"]},
        ],
        "splice": {"enabled": True, "config_hash": "a" * 64},
    }), encoding="utf-8")

    response = client.get(base + "/joins")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [join["cut_id"] for join in body["joins"]] == ["manual", "second"]
    assert body["listen"] == ["second"]
    assert body["splice"]["enabled"] is True


def test_part_joins_are_404_when_the_receipt_predates_the_splice_engine(editor):
    client, base, directory = editor
    (directory / "receipt.json").write_text(
        json.dumps({"schema": "podcast-autopilot.receipt/v1", "created": "2026-09-11T00:00:00+00:00"}),
        encoding="utf-8",
    )
    assert client.get(base + "/joins").status_code == 404


# --- splice-preview ---------------------------------------------------------


def test_splice_preview_auditions_the_refined_span_the_export_will_use(editor):
    client, base, directory = editor
    snapshot = client.get(base + "/editor").json()
    body = {"revision": snapshot["revision"], "cut_id": "manual", "items": cut_items(), "mode": "cut"}

    response = client.post(base + "/editor/splice-preview", json=body)
    assert response.status_code == 200, response.text

    joins = client.post(base + "/editor/joins", json={"revision": snapshot["revision"], "items": cut_items()}).json()["joins"]
    expected = joins[0]
    assert response.headers["x-splice-refined-start"] == f"{expected['refined'][0]:.3f}"
    assert response.headers["x-splice-refined-end"] == f"{expected['refined'][1]:.3f}"
    assert response.headers["x-splice-gap-ms"] == f"{expected['gap_ms']:.0f}"
    assert response.headers["x-splice-crossfade-ms"] == f"{expected['crossfade_ms']:.0f}"
    # The audition is still an audition: it never writes the plan or an export.
    assert not list(directory.glob("*.edited.wav"))


def test_splice_preview_of_a_raw_range_reports_its_refinement(editor):
    client, base, _directory = editor
    revision = client.get(base + "/editor").json()["revision"]

    response = client.post(base + "/editor/splice-preview", json={
        "revision": revision, "start": 2.25, "end": 2.35, "mode": "cut",
    })

    assert response.status_code == 200, response.text
    assert float(response.headers["x-splice-refined-start"]) < 2.25
    assert float(response.headers["x-splice-refined-end"]) > 2.35
    assert response.headers["x-audition-mode"] == "cut"


# --- CLI --------------------------------------------------------------------


def _receipt_with_joins(directory: Path) -> None:
    (directory / "receipt.json").write_text(json.dumps({
        "schema": "podcast-autopilot.receipt/v1",
        "joins": [{"cut_id": "manual", "kind": "cut", "requested": [2.25, 2.35], "refined": [2.19, 2.41],
                   "gap_ms": 200.0, "gap_source": "room_tone", "crossfade_ms": 5.0, "curve": "tri",
                   "breath": "kept_right", "rules": ["start snapped -60 ms to silence"],
                   "score": 0.55, "flags": ["level_jump"]}],
        "splice": {"enabled": True, "config_hash": "a" * 64},
    }), encoding="utf-8")


def test_cli_joins_prints_the_last_receipts_table(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    episode = tmp_path / "demo.yaml"
    episode.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    _receipt_with_joins(directory)

    result = runner.invoke(app, ["joins", str(episode)])

    assert result.exit_code == 0, result.output
    assert "manual" in result.output
    assert "2.190" in result.output and "2.410" in result.output
    assert "0.55" in result.output and "level_jump" in result.output


def test_cli_joins_reports_a_part_with_no_recorded_joins(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    episode = tmp_path / "demo.yaml"
    episode.write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    (tmp_path / "out" / "demo" / "parts" / "voice").mkdir(parents=True)

    result = runner.invoke(app, ["joins", str(episode)])

    assert result.exit_code == 1
    assert "no joins recorded" in result.output
    assert runner.invoke(app, ["joins", str(episode), "--part", "missing"]).exit_code == 1


# --- run report -------------------------------------------------------------


def test_run_report_carries_a_joins_line_per_part(tmp_path):
    part = run_mod.PartReport(stem="voice", source=tmp_path / "voice.wav", part_dir=tmp_path)
    part.joins = [
        {"cut_id": "a", "score": 1.0, "flags": []},
        {"cut_id": "b", "score": 0.55, "flags": ["click"]},
    ]
    report = run_mod.RunReport(
        episode_yaml=tmp_path / "demo.yaml", profile="default", profile_config_path=None,
        episode_root=tmp_path, parts=[part],
    )

    path = run_mod.write_run_report(report, tmp_path / "RUN_REPORT.md")

    assert "- Joins: 2 spliced, mean score 0.78, 1 flagged" in path.read_text(encoding="utf-8")


def test_run_report_omits_the_joins_line_when_nothing_was_spliced(tmp_path):
    part = run_mod.PartReport(stem="voice", source=tmp_path / "voice.wav", part_dir=tmp_path)
    report = run_mod.RunReport(
        episode_yaml=tmp_path / "demo.yaml", profile="default", profile_config_path=None,
        episode_root=tmp_path, parts=[part],
    )

    path = run_mod.write_run_report(report, tmp_path / "RUN_REPORT.md")

    assert "- Joins:" not in path.read_text(encoding="utf-8")


def test_receipt_joins_helper_ignores_damaged_receipts(tmp_path):
    assert run_mod._receipt_joins(tmp_path / "missing.json") == []
    damaged = tmp_path / "receipt.json"
    damaged.write_text("not json", encoding="utf-8")
    assert run_mod._receipt_joins(damaged) == []
    damaged.write_text(json.dumps({"joins": "nope"}), encoding="utf-8")
    assert run_mod._receipt_joins(damaged) == []


def test_the_default_profile_documents_the_splice_block():
    """The commented block in the example profile must parse into the defaults."""
    import re

    text = Path("profiles/default.example.yaml").read_text(encoding="utf-8")
    block = re.search(r"\n# splice:\n((?:#.*\n)+)", text)
    assert block, "profiles/default.example.yaml must document the splice block"
    lines = [line[2:] if line.startswith("# ") else line[1:] for line in block.group(0).strip().splitlines()]
    documented = yaml.safe_load("\n".join(lines))["splice"]
    from podcast_autopilot.config import _load_splice_config

    parsed = _load_splice_config({key: value for key, value in documented.items()})
    assert parsed == AppConfig().splice


# --- regressions ------------------------------------------------------------


def _two_cut_items():
    """Two approved cuts, one in each pause of LAYOUT."""
    return [
        {"id": "before", "kind": "keep", "start": 0, "end": 2.25},
        {"id": "manual", "kind": "cut", "start": 2.25, "end": 2.35},
        {"id": "middle", "kind": "keep", "start": 2.35, "end": 5.15},
        {"id": "second", "kind": "cut", "start": 5.15, "end": 5.25},
        {"id": "after", "kind": "keep", "start": 5.25, "end": 10},
    ]


def _set_removal_budget(directory: Path, fraction: float) -> None:
    path = directory / "plan.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profile"]["max_removed_fraction"] = fraction
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def test_splice_preview_of_a_later_cut_respects_the_budget_the_earlier_cut_spent(editor):
    """F2: the audition must be the export's join, not a single-cut fantasy.

    With the budget nearly exhausted by the first cut, analysing the second one
    in isolation used to hand it the whole budget and advertise an extension
    `apply_plan` would never make.
    """
    client, base, directory = editor
    _set_removal_budget(directory, 0.028)
    revision = client.get(base + "/editor").json()["revision"]
    items = _two_cut_items()

    joins = client.post(base + "/editor/joins", json={"revision": revision, "items": items}).json()["joins"]
    assert [join["cut_id"] for join in joins] == ["manual", "second"]
    expected = joins[1]

    response = client.post(base + "/editor/splice-preview", json={
        "revision": revision, "cut_id": "second", "items": items, "mode": "cut",
    })

    assert response.status_code == 200, response.text
    assert response.headers["x-splice-refined-start"] == f"{expected['refined'][0]:.3f}"
    assert response.headers["x-splice-refined-end"] == f"{expected['refined'][1]:.3f}"
    assert response.headers["x-splice-gap-ms"] == f"{expected['gap_ms']:.0f}"
    # The budget really is spent: the first cut moved, the second could not.
    assert joins[0]["refined"][0] < 2.25 - 1e-3
    assert expected["refined"] == [pytest.approx(5.15, abs=2e-3), pytest.approx(5.25, abs=2e-3)]


def test_a_malformed_splice_block_is_a_400_on_preview_not_a_500(tmp_path, editor):
    """F4: every editor endpoint maps a bad `splice:` block to a readable 400."""
    client, base, _directory = editor
    profiles = tmp_path / "profiles"
    profiles.mkdir(exist_ok=True)
    (profiles / "default.yaml").write_text(
        yaml.safe_dump({"splice": {"gap_min_ms": 300, "gap_target_ms": 200, "gap_max_ms": 400}}),
        encoding="utf-8",
    )
    revision = client.get(base + "/editor").json()["revision"]

    for endpoint in ("/editor/preview", "/editor/joins", "/editor/splice-preview"):
        body = {"revision": revision, "items": cut_items()}
        if endpoint.endswith("splice-preview"):
            body |= {"cut_id": "manual", "mode": "cut"}
        response = client.post(base + endpoint, json=body)
        assert response.status_code == 400, f"{endpoint}: {response.status_code} {response.text}"
        assert "invalid config" in response.text
