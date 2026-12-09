from itertools import product

import pytest

from podcast_autopilot import ai_review
from podcast_autopilot.ai_suggest import AISuggestError


STATES = ("approve", "reject", "abstain", "error", "unconfigured")


@pytest.mark.parametrize("states", list(product(STATES, repeat=3)))
def test_all_three_reviewer_outcome_combinations(monkeypatch, states):
    outcomes = dict(zip(ai_review.PROVIDERS, states))
    commands = {provider: [provider] for provider, state in outcomes.items() if state != "unconfigured"}
    def invoke(command, prompt, timeout):
        state = outcomes[command[0]]
        if state == "error":
            raise AISuggestError("request failed")
        return [{"id": 0, "decision": state, "reason": "independent judgment"}]
    monkeypatch.setattr(ai_review, "run_ai_json", invoke)
    candidate = {"start": 1, "end": 2, "reason": "retake", "valid": True, "errors": []}
    result = ai_review.review_candidates([], [candidate], commands, 5)[0]
    if not commands:
        # Reviews explicitly disabled: no consensus claim is emitted.
        assert "consensus" not in result
        return
    expected = "disputed" if "reject" in states else "approved" if states == ("approve",) * 3 else "incomplete"
    assert result["consensus"] == expected
    assert [vote["decision"] for vote in result["reviews"]] == list(states)
    assert "reviews" not in candidate


@pytest.mark.parametrize("bad", [
    {"id": False, "decision": "approve", "reason": "bad ID"},
    {"id": 0, "decision": ["approve"], "reason": "bad decision"},
    {"id": 0, "decision": "approve", "reason": None},
    {"id": 0, "decision": "approve", "reason": "   "},
])
def test_one_malformed_reviewer_cannot_be_outvoted(monkeypatch, bad):
    def invoke(command, prompt, timeout):
        return [bad] if command[0] == "codex" else [{"id": 0, "decision": "approve", "reason": "checked"}]
    monkeypatch.setattr(ai_review, "run_ai_json", invoke)
    result = ai_review.review_candidates([], [{"start": 1, "end": 2, "reason": "retake"}], {p: [p] for p in ai_review.PROVIDERS}, 5)[0]
    assert result["consensus"] == "incomplete"
    assert [vote["decision"] for vote in result["reviews"]] == ["approve", "error", "approve"]
