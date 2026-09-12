"""Replay live-smoke vote patterns through policy and real FFmpeg rendering."""
import wave

import numpy as np
import pytest

from podcast_autopilot.apply import apply_plan
from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.autopilot import run_autopilot
from podcast_autopilot.config import AppConfig, AutopilotConfig
from podcast_autopilot.export_freshness import check_export_receipt
from podcast_autopilot.plan import PlanItem, ProfileInfo, SourceInfo, make_identity_keep_plan, save_plan
from podcast_autopilot.receipts import write_receipt


@pytest.mark.parametrize("channels", [1, 2])
def test_reviewed_cuts_render_only_approved_audio_and_produce_current_receipt(tmp_path, channels):
    rate = 16000
    time = np.arange(rate * 10) / rate
    samples = np.stack([np.sin(2 * np.pi * frequency * time) * 12000 for frequency in (440, 880)[:channels]], axis=1).astype("<i2")
    source = tmp_path / "voice.clean.wav"
    with wave.open(str(source), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(samples.tobytes())
    original_hash = sha256_of_file(source)
    plan = make_identity_keep_plan(SourceInfo(path=str(source), sha256=original_hash, duration=10, sr=rate, channels=channels), ProfileInfo(name="default"), "2026-09-11")
    plan.render.crossfade_ms = 0  # exact sample comparison; no intentional mix at joins
    plan.items.append(PlanItem(id="human-protect", kind="protect", start=8, end=9))
    suggestions = []
    for start, end, decision in [(.5, .8, "reject"), (4, 6, "approve")]:
        suggestions.append({"start": start, "end": end, "reason": "synthetic cross-review replay", "valid": True,
                            "consensus": "approved" if decision == "approve" else "disputed",
                            "reviews": [{"provider": provider, "decision": decision, "reason": "synthetic judgment"}
                                        for provider in ("claude", "codex", "antigravity")]})
    # The fixture is an unbroken tone, so every join the splice-quality guard
    # could predict is a cut inside "speech"; this test replays *vote* patterns
    # through the renderer, which is a separate gate, so the guard is off.
    config = AppConfig(autopilot=AutopilotConfig(mode="full", join_guard=False))
    result = run_autopilot(plan, source, config, suggestions)
    assert audit_plan(result.plan, source).ok
    enabled = [item for item in result.plan.items if item.kind == "cut" and item.enabled]
    assert [(item.start, item.end) for item in enabled] == [(4, 6)]
    assert next(item for item in result.plan.items if item.id == "human-protect").enabled
    plan_path = tmp_path / "plan.json"
    save_plan(result.plan, plan_path)
    rendered = apply_plan(result.plan, source, tmp_path / "render", config)
    with wave.open(str(rendered), "rb") as output:
        assert output.getnchannels() == channels
        assert output.getframerate() == rate
        actual = np.frombuffer(output.readframes(output.getnframes()), dtype="<i2").reshape(-1, channels)
    expected = np.concatenate([samples[:4 * rate], samples[6 * rate:]])
    np.testing.assert_array_equal(actual, expected)
    assert sha256_of_file(source) == original_hash
    write_receipt(result.plan, source, plan_path, rendered, tmp_path, config)
    assert check_export_receipt(tmp_path, "voice", sha256_of_file(rendered))["status"] == "current"
    result.plan.items[-1].reason = "later saved human decision"
    save_plan(result.plan, plan_path)
    assert check_export_receipt(tmp_path, "voice", sha256_of_file(rendered))["status"] == "stale"
