import json
import subprocess
import sys
from typer.testing import CliRunner

import pytest

from podcast_autopilot.ai_adapters import adapter_command, decode_response, run_bounded
from podcast_autopilot.ai_suggest import AISuggestError
from podcast_autopilot.cli import app


def test_launch_contracts_never_bypass_permissions():
    for provider in ("claude", "codex", "antigravity"):
        command = adapter_command(provider)
        assert not any("dangerously" in arg for arg in command)
    claude = adapter_command("claude")
    assert claude[claude.index("--tools") + 1] == ""
    assert "--safe-mode" in claude
    assert "read-only" in adapter_command("codex")
    assert "--sandbox" in adapter_command("antigravity")


@pytest.mark.parametrize("provider,output", [
    ("claude", '{"type":"result","is_error":false,"result":"[]"}'),
    ("codex", '{"type":"item.completed","item":{"type":"agent_message","text":"[]"}}\n{"type":"turn.completed"}'),
    ("antigravity", '{"event":"result","result":{"status":"SUCCESS","response":"[]"}}'),
])
def test_provider_envelopes(provider, output):
    assert decode_response(provider, output) == []


@pytest.mark.parametrize("provider,output", [
    ("claude", '{"type":"result","is_error":true,"result":"[]"}'),
    ("codex", '{"type":"item.completed","item":{"type":"agent_message","text":"[]"}}'),
    ("codex", '{"type":"turn.failed","error":{"message":"SECRET"}}'),
    ("antigravity", '{"event":"result","result":{"status":"FAILED","response":"[]"}}'),
    ("claude", '"SECRET"'),
])
def test_failed_or_incomplete_results_cannot_become_votes(provider, output):
    with pytest.raises(AISuggestError) as caught:
        decode_response(provider, output)
    assert "SECRET" not in str(caught.value)


def test_real_process_utf8_round_trip(tmp_path):
    command = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
    assert run_bounded(command, "逐字稿\n[]", 5, tmp_path) == "逐字稿\n[]"


def test_real_process_timeout(tmp_path):
    with pytest.raises(AISuggestError, match="timed out"):
        run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], "", .2, tmp_path)


def test_real_process_output_limit(tmp_path):
    with pytest.raises(AISuggestError, match="output exceeded"):
        run_bounded([sys.executable, "-c", "import sys; sys.stdout.write('x'*2100000)"], "", 5, tmp_path)


def test_failed_process_does_not_leak_stderr(tmp_path):
    with pytest.raises(AISuggestError) as caught:
        run_bounded([sys.executable, "-c", "import sys; sys.stderr.write('SECRET'); sys.exit(2)"], "", 5, tmp_path)
    assert "SECRET" not in str(caught.value)


def test_oversize_prompt_rejected_before_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("must not launch"))
    with pytest.raises(AISuggestError, match="input exceeds"):
        run_bounded([sys.executable], "x" * 2_000_001, 5, tmp_path)


def test_check_command_uses_only_synthetic_data(monkeypatch):
    def run(provider, prompt, timeout):
        assert provider == "claude"
        assert "Synthetic protocol check" in prompt
        return []
    monkeypatch.setattr("podcast_autopilot.ai_adapters.run_adapter", run)
    result = CliRunner().invoke(app, ["ai-check", "claude"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["ok"] is True


def test_check_command_reports_failure(monkeypatch):
    def run(*args):
        raise AISuggestError("AI adapter executable not found on PATH")
    monkeypatch.setattr("podcast_autopilot.ai_adapters.run_adapter", run)
    result = CliRunner().invoke(app, ["ai-check", "claude"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["ok"] is False
