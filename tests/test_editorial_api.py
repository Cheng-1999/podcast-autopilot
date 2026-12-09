"""The editorial pass at its boundaries: the HTTP endpoints, the CLI and autopilot.

No test here invokes a real AI CLI. Every "provider" is a Python fixture script
run through the production bounded executor (`tests/test_ai_custom_process.py`
uses the same trick), so the transport, the JSON contract and the failure paths
are exercised for real while nobody's quota is spent.
"""
from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.cli import app
from podcast_autopilot.plan import ProfileInfo, SourceInfo, make_identity_keep_plan, save_plan
from podcast_autopilot.server import create_app

runner = CliRunner()

# Word timings the marks below deliberately miss by less than the 0.5 s snap
# tolerance, so snapping is observable end to end.
TRANSCRIPT = {
    "language": "en",
    "segments": [
        {"id": 0, "start": 1.0, "end": 2.4, "text": "one two",
         "words": [{"word": "one", "start": 1.0, "end": 1.4, "probability": 0.9},
                   {"word": "two", "start": 2.0, "end": 2.4, "probability": 0.9}]},
        {"id": 1, "start": 5.0, "end": 6.4, "text": "five six",
         "words": [{"word": "five", "start": 5.0, "end": 5.4, "probability": 0.9},
                   {"word": "six", "start": 6.0, "end": 6.4, "probability": 0.9}]},
        {"id": 2, "start": 8.0, "end": 9.4, "text": "eight nine",
         "words": [{"word": "eight", "start": 8.0, "end": 8.4, "probability": 0.9},
                   {"word": "nine", "start": 9.0, "end": 9.4, "probability": 0.9}]},
    ],
}

REPLY = {
    "summary": "A short synthetic part used to exercise the editorial contract.",
    "structure": [{"start": 0.0, "end": 5.0, "title": "Opening"}],
    "marks": [
        {"kind": "cut", "start": 1.05, "end": 2.45, "reason": "abandoned sentence", "severity": 2},
        {"kind": "tighten", "start": 5.0, "end": 6.0, "reason": "dead air", "severity": 1, "target_ms": 600},
        {"kind": "keep", "start": 8.0, "end": 9.4, "reason": "the best story", "severity": 3},
        {"kind": "chapter", "start": 5.0, "end": 5.0, "reason": "topic changes", "title": "Careers"},
        {"kind": "flag", "start": 9.0, "end": 9.4, "reason": "verify the figure", "severity": 1},
        {"kind": "cut", "start": 50.0, "end": 60.0, "reason": "past the end of the part"},
        {"kind": "trim", "start": 1.0, "end": 2.0, "reason": "not a kind we know"},
    ],
}


def _script(directory: Path, name: str, body: str) -> list[str]:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return [sys.executable, str(path)]


def proposer_command(directory: Path, reply: object = None, exit_code: int = 0,
                     raw: str | None = None) -> list[str]:
    """A fake editorial CLI: reads the prompt on stdin, prints one JSON object.

    `raw` writes the bytes verbatim, for replies Python cannot express as a
    value -- a `NaN` literal or a number that overflows to `inf`.
    """
    payload = raw if raw is not None else json.dumps(REPLY if reply is None else reply, ensure_ascii=False)
    return _script(directory, "fake_proposer.py",
                   "import sys, json\n"
                   "sys.stdin.buffer.read()\n"
                   f"sys.stdout.write({payload!r})\n"
                   f"raise SystemExit({exit_code})\n")


def reviewer_command(directory: Path, decision: str = "approve") -> list[str]:
    """A fake reviewer CLI: approves (or rejects) every candidate it is sent."""
    return _script(directory, f"fake_reviewer_{decision}.py",
                   "import sys, json\n"
                   "data = json.loads(sys.stdin.read().split('DATA:\\n', 1)[1])\n"
                   "print(json.dumps([{'id': c['id'], 'decision': %r, 'reason': 'fixture vote'}\n"
                   "                  for c in data['candidates']]))\n" % decision)


def write_profile(root: Path, block: dict) -> None:
    directory = root / "profiles"
    directory.mkdir(exist_ok=True)
    (directory / "default.yaml").write_text(yaml.safe_dump({"name": "default", **block}), encoding="utf-8")


def suggest_command(directory: Path, suggestions: list[dict]) -> list[str]:
    """A fake *quick* ai-suggest CLI: prints the bare array that pass expects."""
    payload = json.dumps(suggestions)
    return _script(directory, "fake_suggester.py",
                   "import sys\n"
                   "sys.stdin.buffer.read()\n"
                   f"sys.stdout.write({payload!r})\n")


def configured_profile(root: Path, *, reviewers: bool = False, decision: str = "approve",
                       exit_code: int = 0, reply: object = None, extra: dict | None = None,
                       raw: str | None = None) -> None:
    scripts = root / "fixtures"
    scripts.mkdir(exist_ok=True)
    block: dict = {"ai_suggest": {"command": proposer_command(scripts, reply, exit_code, raw), "timeout_s": 30}}
    if reviewers:
        command = reviewer_command(scripts, decision)
        block["ai_suggest"]["reviewers"] = {name: command for name in ("claude", "codex", "antigravity")}
    write_profile(root, {**block, **(extra or {})})


def make_part(root: Path) -> Path:
    """A 10 s silent part with a plan and a transcript, as the pipeline leaves it."""
    episodes = root / "episodes"
    episodes.mkdir(exist_ok=True)
    (episodes / "demo.yaml").write_text(
        yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    directory = root / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    audio = directory / "voice.clean.wav"
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0\0" * 160000)
    plan = make_identity_keep_plan(
        SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=10, sr=16000, channels=1),
        ProfileInfo(name="default"), "2026-09-11")
    save_plan(plan, directory / "plan.json")
    (directory / "transcript.json").write_text(json.dumps(TRANSCRIPT), encoding="utf-8")
    return directory


@pytest.fixture
def editor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = make_part(tmp_path)
    with TestClient(create_app(tmp_path)) as client:
        yield client, "/api/episodes/demo/parts/voice/editor", directory


def _revision(client, url: str) -> str:
    return client.get(url).json()["revision"]


# --- POST .../editor/editorial ----------------------------------------------


def test_editorial_run_returns_every_mark_kind_and_never_writes_the_plan(editor):
    client, url, directory = editor
    configured_profile(Path.cwd())
    before = (directory / "plan.json").read_bytes()
    manifest = Path.cwd() / "episodes" / "demo.yaml"
    manifest_before = manifest.read_bytes()

    response = client.post(url + "/editorial", json={"revision": _revision(client, url), "style": "tight"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["run_id"]) == 64
    assert body["style"] == "tight"
    assert body["summary"].startswith("A short synthetic part")
    assert body["structure"] == [{"start": 0.0, "end": 5.0, "title": "Opening"}]
    assert [mark["kind"] for mark in body["marks"]] == ["cut", "tighten", "keep", "chapter", "flag"]
    assert body["chapters"] == [{"start": 5.0, "title": "Careers", "reason": "topic changes"}]
    assert body["flags"][0]["reason"] == "verify the figure"
    # keep -> a *disabled* protect proposal; enabling it stays a human act.
    assert body["protect"][0]["kind"] == "protect" and body["protect"][0]["enabled"] is False
    # The out-of-range and unknown-kind marks were dropped with reasons, and the
    # run survived both.
    assert len(body["dropped"]) == 2
    assert {"outside" in entry["reason"] or "unknown mark kind" in entry["reason"] for entry in body["dropped"]} == {True}
    assert (directory / "plan.json").read_bytes() == before
    # Chapters are stored, never written into the episode manifest by this pass.
    assert manifest.read_bytes() == manifest_before
    assert "chapters" not in yaml.safe_load(manifest.read_text(encoding="utf-8"))


def test_marks_snap_to_word_edges_within_half_a_second(editor):
    client, url, _directory = editor
    configured_profile(Path.cwd())

    body = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()

    cut = body["marks"][0]
    assert (cut["start"], cut["end"]) == (1.0, 2.4), "1.05/2.45 must land on the word edges"
    assert any("start snapped" in rule for rule in cut["rules"])
    assert any("end snapped" in rule for rule in cut["rules"])


def test_tighten_becomes_a_cut_that_removes_only_the_excess(editor):
    client, url, _directory = editor
    configured_profile(Path.cwd())

    body = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()

    mark = next(mark for mark in body["marks"] if mark["kind"] == "tighten")
    candidate = next(c for c in body["candidates"] if c["mark_kind"] == "tighten")
    pause = mark["end"] - mark["start"]
    assert candidate["end"] - candidate["start"] == pytest.approx(pause - 0.6)
    assert candidate["reason"] == f"tighten: {pause:.1f}s -> 0.6s"
    assert candidate["valid"] is True and candidate["origin"] == "editorial"


def test_candidates_reach_the_archive_the_queue_and_autopilot_already_read(editor):
    from podcast_autopilot.autopilot import load_archived_suggestions

    client, url, directory = editor
    configured_profile(Path.cwd())
    plan_hash = json.loads((directory / "plan.json").read_text(encoding="utf-8"))["source"]["sha256"]

    client.post(url + "/editorial", json={"revision": _revision(client, url)})

    archived = load_archived_suggestions(directory, "default", plan_hash)
    assert len(archived) == 2
    assert {entry["origin"] for entry in archived} == {"editorial"}
    assert {entry["mark_kind"] for entry in archived} == {"cut", "tighten"}
    assert all(entry["valid"] is True for entry in archived)
    # The saved shape stays a superset of the ai-suggest one.
    assert all({"start", "end", "reason", "valid", "errors"} <= set(entry) for entry in archived)
    saved = client.get(url.replace("/editor", "/plan/ai-suggest")).json()
    assert len(saved["suggestions"]) == 2


def test_reviewer_votes_travel_with_editorial_candidates(editor):
    client, url, _directory = editor
    configured_profile(Path.cwd(), reviewers=True)

    body = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()

    for candidate in body["candidates"]:
        assert candidate["consensus"] == "approved"
        assert sorted(vote["provider"] for vote in candidate["reviews"]) == ["antigravity", "claude", "codex"]


def test_a_rejecting_reviewer_makes_the_candidate_disputed(editor):
    client, url, _directory = editor
    configured_profile(Path.cwd(), reviewers=True, decision="reject")

    body = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()

    assert {candidate["consensus"] for candidate in body["candidates"]} == {"disputed"}


@pytest.mark.parametrize("reply", [
    "not json at all",
    [{"kind": "cut", "start": 1, "end": 2}],
    {"marks": [{"kind": "cut", "start": 1, "end": 2}]},
])
def test_a_malformed_or_failing_provider_is_a_502_and_the_plan_is_untouched(editor, reply):
    client, url, directory = editor
    before = (directory / "plan.json").read_bytes()
    if isinstance(reply, dict):
        configured_profile(Path.cwd(), reply=reply, exit_code=3)  # a valid object, but the CLI failed
    else:
        configured_profile(Path.cwd(), reply=reply)

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 502, response.text
    assert (directory / "plan.json").read_bytes() == before
    assert not (directory / "editorial").exists()


def test_editorial_is_refused_without_a_configured_proposer(editor):
    client, url, directory = editor
    before = (directory / "plan.json").read_bytes()

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 400, response.text
    assert "no editorial proposer" in response.text
    assert (directory / "plan.json").read_bytes() == before
    assert not (directory / "editorial").exists()


def test_editorial_is_refused_when_the_profile_block_is_invalid(editor):
    client, url, directory = editor
    write_profile(Path.cwd(), {"ai_suggest": {"proposer": "gpt"}})
    before = (directory / "plan.json").read_bytes()

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 400, response.text
    assert (directory / "plan.json").read_bytes() == before


def test_editorial_rejects_a_stale_revision_before_spending_an_inference_call(editor):
    client, url, directory = editor
    configured_profile(Path.cwd())
    before = (directory / "plan.json").read_bytes()

    response = client.post(url + "/editorial", json={"revision": "0" * 64})

    assert response.status_code == 409, response.text
    assert (directory / "plan.json").read_bytes() == before
    assert not (directory / "editorial").exists()


def test_editorial_needs_a_transcript(editor):
    client, url, directory = editor
    configured_profile(Path.cwd())
    (directory / "transcript.json").unlink()

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 404, response.text


# --- GET .../editor/editorial and its history -------------------------------


def test_latest_editorial_run_is_404_until_one_exists(editor):
    client, url, _directory = editor
    assert client.get(url + "/editorial").status_code == 404
    assert client.get(url + "/editorial/runs").json() == {"runs": [], "total": 0, "offset": 0}


def test_latest_editorial_run_is_served_back_verbatim(editor):
    client, url, _directory = editor
    configured_profile(Path.cwd())
    body = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()

    latest = client.get(url + "/editorial")

    assert latest.status_code == 200, latest.text
    assert latest.json() == {key: value for key, value in body.items() if key != "run_id"}


def test_run_history_is_immutable_and_hash_checked(editor):
    client, url, directory = editor
    configured_profile(Path.cwd())
    first = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()["run_id"]
    second = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()["run_id"]
    assert first != second, "each run is content-addressed by its own provenance"

    listing = client.get(url + "/editorial/runs").json()
    assert listing["total"] == 2
    assert {row["id"] for row in listing["runs"]} == {first, second}
    assert all(row["readable"] and row["mark_count"] == 5 for row in listing["runs"])
    assert listing["runs"][0]["provenance"]["proposer"]["mode"] == "command"
    assert listing["runs"][0]["provenance"]["proposer"]["identity_verified"] is False

    detail = client.get(url + f"/editorial/runs/{first}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["marks"] == client.get(url + "/editorial").json()["marks"]

    runs = directory / "editorial" / "runs"
    record = next(runs.glob("*/" + first + ".json"))
    record.write_bytes(record.read_bytes() + b" ")  # valid JSON, wrong content hash
    assert client.get(url + f"/editorial/runs/{first}").status_code == 422
    assert any(row["readable"] is False for row in client.get(url + "/editorial/runs").json()["runs"])
    assert client.get(url + "/editorial/runs/not-a-hash").status_code == 422
    assert client.get(url + "/editorial/runs/" + "0" * 64).status_code == 404


def test_a_new_transcript_hides_the_previous_editorial_family(editor):
    client, url, directory = editor
    configured_profile(Path.cwd())
    client.post(url + "/editorial", json={"revision": _revision(client, url)})

    (directory / "transcript.json").write_text(json.dumps({**TRANSCRIPT, "revision": 2}), encoding="utf-8")

    assert client.get(url + "/editorial").status_code == 404
    assert client.get(url + "/editorial/runs").json()["runs"] == []


# --- autopilot consumes the candidates --------------------------------------


def _run_autopilot(client, url, mode: str) -> dict:
    # `join_guard: false`: this fixture is a digitally silent part, so every
    # predicted join is "no pause at the join" and the guard would demote each
    # candidate before the tier under test was reached. Guard behaviour has its
    # own tests (tests/test_autopilot.py::test_join_guard_*).
    configured_profile(Path.cwd(), reviewers=True,
                       extra={"autopilot": {"mode": mode, "join_guard": False}})
    client.post(url + "/editorial", json={"revision": _revision(client, url)})
    response = client.post(url + "/autopilot", json={"revision": _revision(client, url)})
    assert response.status_code == 200, response.text
    return response.json()


def test_assist_keeps_editorial_cuts_in_the_human_queue(editor):
    client, url, _directory = editor
    body = _run_autopilot(client, url, "assist")

    decisions = [d for d in body["autopilot"]["decisions"] if d["origin"] == "editorial"]
    assert len(decisions) == 2
    assert {d["tier"] for d in decisions} == {"review"}
    assert any("mode assist keeps AI cuts for human review" in d["rules"] for d in decisions)
    assert {d["severity"] for d in decisions} == {1, 2}
    assert all(item["enabled"] is False for item in body["plan"]["items"] if item["id"].startswith("ai-"))


def test_full_mode_enables_editorial_cuts_only_with_unanimous_approval(editor):
    client, url, _directory = editor
    body = _run_autopilot(client, url, "full")

    decisions = [d for d in body["autopilot"]["decisions"] if d["origin"] == "editorial"]
    assert {d["tier"] for d in decisions} == {"auto"}
    assert all(item["enabled"] for item in body["plan"]["items"] if item["id"].startswith("ai-"))


def test_full_mode_still_refuses_editorial_cuts_that_were_not_reviewed(editor):
    client, url, _directory = editor
    configured_profile(Path.cwd(), extra={"autopilot": {"mode": "full"}})  # no reviewers configured
    client.post(url + "/editorial", json={"revision": _revision(client, url)})

    body = client.post(url + "/autopilot", json={"revision": _revision(client, url)}).json()

    decisions = [d for d in body["autopilot"]["decisions"] if d["origin"] == "editorial"]
    assert len(decisions) == 2 and {d["tier"] for d in decisions} == {"review"}


# --- CLI ---------------------------------------------------------------------


def test_cli_editorial_runs_every_part_and_exits_zero(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    make_part(tmp_path)
    configured_profile(tmp_path)

    result = runner.invoke(app, ["editorial", str(tmp_path / "episodes" / "demo.yaml"), "--style", "minimal"])

    assert result.exit_code == 0, result.output
    row = json.loads(result.output.strip().splitlines()[-1])
    assert row["ok"] is True and row["part"] == "voice" and row["style"] == "minimal"
    assert row["counts"] == {"marks": 5, "candidates": 2, "chapters": 1, "flags": 1, "protect": 1, "dropped": 2}
    assert (tmp_path / "out" / "demo" / "parts" / "voice" / "editorial").is_dir()


@pytest.mark.parametrize("args, fragment", [
    (["--style", "brutal"], "--style must be one of"),
    (["--part", "missing"], "no part 'missing'"),
])
def test_cli_editorial_rejects_bad_arguments_with_exit_code_one(tmp_path, monkeypatch, args, fragment):
    monkeypatch.chdir(tmp_path)
    make_part(tmp_path)
    configured_profile(tmp_path)

    result = runner.invoke(app, ["editorial", str(tmp_path / "episodes" / "demo.yaml"), *args])

    assert result.exit_code == 1
    assert fragment in result.output


def test_cli_editorial_without_a_proposer_exits_one_and_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = make_part(tmp_path)

    result = runner.invoke(app, ["editorial", str(tmp_path / "episodes" / "demo.yaml")])

    assert result.exit_code == 1
    assert "no editorial proposer" in result.output
    assert not (directory / "editorial").exists()


def test_cli_editorial_reports_a_failed_part_without_hiding_the_others(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = make_part(tmp_path)
    configured_profile(tmp_path)
    (directory / "transcript.json").unlink()

    result = runner.invoke(app, ["editorial", str(tmp_path / "episodes" / "demo.yaml")])

    assert result.exit_code == 1
    assert json.loads(result.output.strip())["ok"] is False


# --- ai-check --editorial ----------------------------------------------------


def _fake_adapter(monkeypatch, tmp_path, reply: object) -> None:
    """Point the built-in adapter at a fixture that speaks Claude's envelope."""
    from podcast_autopilot import ai_adapters as ai_adapters_mod

    envelope = json.dumps({"type": "result", "is_error": False,
                           "result": json.dumps(reply, ensure_ascii=False)})
    command = _script(tmp_path, "fake_claude.py",
                      "import sys\n"
                      "sys.stdin.buffer.read()\n"
                      f"sys.stdout.write({envelope!r})\n")
    monkeypatch.setattr(ai_adapters_mod, "adapter_command", lambda provider: list(command))


def test_ai_check_editorial_round_trips_a_synthetic_transcript(tmp_path, monkeypatch):
    _fake_adapter(monkeypatch, tmp_path, {"summary": "synthetic", "structure": [], "marks": []})

    result = runner.invoke(app, ["ai-check", "claude", "--editorial"])

    assert result.exit_code == 0, result.output
    body = json.loads(result.output.strip())
    assert body == {"ok": True, "provider": "claude", "contract": "editorial",
                    "scope": "synthetic protocol only; not audio quality or sandbox certification"}


def test_ai_check_editorial_fails_when_the_contract_is_broken(tmp_path, monkeypatch):
    _fake_adapter(monkeypatch, tmp_path, {"summary": "synthetic",
                                          "marks": [{"kind": "cut", "start": 0, "end": 999}]})

    result = runner.invoke(app, ["ai-check", "claude", "--editorial"])

    assert result.exit_code == 1
    assert json.loads(result.output.strip())["ok"] is False


def test_ai_check_without_the_flag_still_wants_an_array(tmp_path, monkeypatch):
    _fake_adapter(monkeypatch, tmp_path, {"summary": "an object, not the cut array"})

    assert runner.invoke(app, ["ai-check", "claude"]).exit_code == 1


# --- untrusted numbers, and the shared archive both passes write -------------


def test_a_non_finite_literal_in_the_reply_is_a_502_not_an_unhandled_500(editor):
    """`json.loads` accepts `NaN`; `serialize(..., allow_nan=False)` refuses to
    archive it. The reply is refused at the transport boundary instead, so the
    failure is the same controlled 502 as any other malformed reply."""
    client, url, directory = editor
    raw = json.dumps({"summary": "s", "structure": [],
                      "marks": [{"kind": "cut", "start": float("nan"), "end": 2.0, "reason": "bad"}]})
    assert "NaN" in raw
    configured_profile(Path.cwd(), raw=raw)
    before = (directory / "plan.json").read_bytes()

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 502, response.text
    assert (directory / "plan.json").read_bytes() == before
    assert not (directory / "editorial").exists()


def test_an_overflowing_number_drops_only_that_mark_and_the_run_is_still_saved(editor):
    """`1e999` is a plain JSON number that parses to `inf`, so it reaches the
    validator rather than the transport. One bad span must not cost the run."""
    client, url, directory = editor
    configured_profile(Path.cwd(), raw=(
        '{"summary": "s", "structure": [], "marks": ['
        '{"kind": "cut", "start": 1e999, "end": 2.0, "reason": "overflowed"},'
        '{"kind": "cut", "start": 1.05, "end": 2.45, "reason": "abandoned sentence"}]}'))

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["run_id"]) == 64
    assert [(mark["start"], mark["end"]) for mark in body["marks"]] == [(1.0, 2.4)]
    [dropped] = body["dropped"]
    assert dropped["mark"]["start"] is None and dropped["mark"]["end"] == 2.0
    assert "finite" in dropped["reason"]
    assert (directory / "editorial").is_dir()
    # Saved and readable back, i.e. the record really was serialisable.
    assert client.get(url + "/editorial").json() == {k: v for k, v in body.items() if k != "run_id"}


def test_a_record_that_cannot_be_serialised_is_a_controlled_500(editor, monkeypatch):
    """`result_digest` serializes the whole record with allow_nan=False; it must
    sit inside the try that turns a ValueError into a 500, or the exception
    escapes the handler and the run dies unhandled."""
    from podcast_autopilot.server import routes as routes_mod

    def refuse(record, *args, **kwargs):
        raise ValueError("Out of range float values are not JSON compliant: nan")

    client, url, directory = editor
    configured_profile(Path.cwd())
    monkeypatch.setattr(routes_mod, "result_digest", refuse)
    before = (directory / "plan.json").read_bytes()

    response = client.post(url + "/editorial", json={"revision": _revision(client, url)})

    assert response.status_code == 500, response.text
    assert "JSON compliant" in response.text
    assert (directory / "plan.json").read_bytes() == before


def test_quick_cut_suggestions_no_longer_delete_the_editorial_candidates(editor):
    """Both passes share one archive per fingerprint. The quick pass replaces
    its own previous output and nothing else: an editorial candidate cost a
    real inference call and no other code path republishes it."""
    from podcast_autopilot.autopilot import load_archived_suggestions

    client, url, directory = editor
    root = Path.cwd()
    configured_profile(root)
    source_hash = json.loads((directory / "plan.json").read_text(encoding="utf-8"))["source"]["sha256"]
    client.post(url + "/editorial", json={"revision": _revision(client, url)})
    assert {entry["origin"] for entry in load_archived_suggestions(directory, "default", source_hash)} == {"editorial"}

    # The Queue's old "Quick cut suggestions" button, twice.
    write_profile(root, {"ai_suggest": {
        "command": suggest_command(root / "fixtures", [{"start": 8.0, "end": 9.0, "reason": "retake"}]),
        "timeout_s": 30}})
    suggest_url = "/api/episodes/demo/parts/voice/plan/ai-suggest"
    assert client.post(suggest_url, json={"profile": "default"}).status_code == 200
    assert client.post(suggest_url, json={"profile": "default"}).status_code == 200

    archived = load_archived_suggestions(directory, "default", source_hash)
    assert [entry.get("origin") for entry in archived].count("editorial") == 2
    # The second quick run superseded the first rather than piling up.
    assert [entry.get("origin") for entry in archived].count(None) == 1
    assert len(archived) == 3


def test_each_archived_candidate_carries_the_provenance_of_the_run_that_made_it(editor):
    """One record-level block can only describe whichever pass wrote last;
    ADR-001 is about who produced *this* claim."""
    from podcast_autopilot.autopilot import load_archived_suggestions

    client, url, directory = editor
    root = Path.cwd()
    configured_profile(root)
    source_hash = json.loads((directory / "plan.json").read_text(encoding="utf-8"))["source"]["sha256"]
    client.post(url + "/editorial", json={"revision": _revision(client, url), "style": "tight"})
    write_profile(root, {"ai_suggest": {
        "command": suggest_command(root / "fixtures", [{"start": 8.0, "end": 9.0, "reason": "retake"}]),
        "timeout_s": 30}})
    client.post("/api/episodes/demo/parts/voice/plan/ai-suggest", json={"profile": "default"})

    archived = load_archived_suggestions(directory, "default", source_hash)
    editorial_entry = next(entry for entry in archived if entry.get("origin") == "editorial")
    quick_entry = next(entry for entry in archived if entry.get("origin") is None)
    assert editorial_entry["provenance"]["style"] == "tight"
    assert editorial_entry["provenance"]["schema"].startswith("podcast-autopilot.")
    # The quick pass has no style and never claims the editorial proposer's one.
    assert "style" not in quick_entry["provenance"]


def test_tighten_scans_at_the_splice_silence_threshold_not_the_pause_policy(editor, monkeypatch):
    """The spec asks for the silent runs inside the span at `splice.silence_db`,
    measured on the decoded span (C2) rather than by a whole-file
    `silencedetect` pass whose 0.6 s minimum hid every pause a tighten mark
    wants shortened."""
    from podcast_autopilot.server import routes as routes_mod

    seen: dict = {}

    def fake_runs(path, start, end, threshold_db, config=None, **kwargs):
        seen["threshold_db"] = threshold_db
        seen["span"] = (start, end)
        seen["pad_s"] = kwargs.get("pad_s")
        return [(5.0, 6.0)]

    client, url, _directory = editor
    configured_profile(Path.cwd(), extra={"splice": {"silence_db": -50},
                                          "pauses": {"noise": "0LU", "min_duration": 0.6}})
    monkeypatch.setattr(routes_mod.splice_mod, "span_silence_runs", fake_runs)

    body = client.post(url + "/editorial", json={"revision": _revision(client, url)}).json()

    assert seen["threshold_db"] == -50, "an absolute threshold, so no loudnorm probe is needed"
    # Only the span is decoded, padded so a pause across the mark's edge is
    # measured as one run rather than clipped into two short ones.
    assert seen["pad_s"] == routes_mod.EDITORIAL_SPAN_PAD_S
    candidate = next(c for c in body["candidates"] if c["mark_kind"] == "tighten")
    assert (candidate["start"], candidate["end"]) == pytest.approx((5.3, 5.7))
