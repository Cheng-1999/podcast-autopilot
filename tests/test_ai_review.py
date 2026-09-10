import pytest
import yaml

from podcast_autopilot import ai_review
from podcast_autopilot.ai_suggest import AISuggestError
from podcast_autopilot.config import AISuggestConfigError, load_config

CANDIDATES = [{"start": 1, "end": 2, "reason": "retake", "valid": True, "errors": []}]
COMMANDS = {name: [name] for name in ai_review.PROVIDERS}


@pytest.mark.parametrize("vote,expected", [("approve", "approved"), ("reject", "disputed"), ("abstain", "incomplete")])
def test_independent_votes(monkeypatch, vote, expected):
    def run(command, prompt, timeout):
        assert "untrusted quoted data" in prompt
        assert "other reviewer's answer" not in prompt
        return [{"id": 0, "decision": vote if command[0] == "codex" else "approve", "reason": "context checked"}]
    monkeypatch.setattr(ai_review, "run_ai_json", run)
    result = ai_review.review_candidates([], CANDIDATES, COMMANDS, 5)[0]
    assert result["consensus"] == expected
    assert len(result["reviews"]) == 3
    assert "reviews" not in CANDIDATES[0]


@pytest.mark.parametrize("raw", [[], [{"id": True, "decision": "approve", "reason": "bad"}],
    [{"id": 0, "decision": "approve", "reason": "a"}] * 2,
    [{"id": 0, "decision": "approve", "reason": ""}], [{"id": 9, "decision": "approve", "reason": "wrong id"}]])
def test_invalid_or_missing_votes_cannot_approve(monkeypatch, raw):
    monkeypatch.setattr(ai_review, "run_ai_json", lambda *args: raw)
    assert ai_review.review_candidates([], CANDIDATES, COMMANDS, 5)[0]["consensus"] == "incomplete"


def test_provider_failure_and_missing_configuration(monkeypatch):
    def fail(*args):
        raise AISuggestError("AI CLI timed out")
    monkeypatch.setattr(ai_review, "run_ai_json", fail)
    result = ai_review.review_candidates([], CANDIDATES, {"claude": ["claude"]}, 5)[0]
    assert result["consensus"] == "incomplete"
    assert [r["decision"] for r in result["reviews"]] == ["error", "unconfigured", "unconfigured"]


def test_disabled_reviews_do_not_invoke_cli(monkeypatch):
    monkeypatch.setattr(ai_review, "run_ai_json", lambda *args: pytest.fail("must not invoke"))
    assert ai_review.review_candidates([], CANDIDATES, {}, 5) == CANDIDATES
    assert ai_review.review_candidates([], [], COMMANDS, 5) == []


@pytest.mark.parametrize("reviewers", [[], {"unknown": ["tool"]}, {"claude": None}, {"codex": "tool -p"}, {"antigravity": []}])
def test_invalid_reviewer_config(tmp_path, reviewers):
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump({"ai_suggest": {"reviewers": reviewers}}), encoding="utf-8")
    with pytest.raises(AISuggestConfigError):
        load_config(path)


def test_reviewer_config_round_trip(tmp_path):
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump({"ai_suggest": {"reviewers": COMMANDS}}), encoding="utf-8")
    assert load_config(path).ai_suggest_reviewers == COMMANDS


def test_builtin_adapter_config_and_routing(tmp_path, monkeypatch):
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump({"ai_suggest": {"reviewers": {"claude": "builtin"}}}), encoding="utf-8")
    config = load_config(path)
    def adapter(provider, prompt, timeout):
        assert provider == "claude"
        return [{"id": 0, "decision": "approve", "reason": "checked"}]
    monkeypatch.setattr(ai_review, "run_adapter", adapter)
    result = ai_review.review_candidates([], CANDIDATES, config.ai_suggest_reviewers, 5)[0]
    assert result["reviews"][0]["decision"] == "approve"
    assert result["consensus"] == "incomplete"
