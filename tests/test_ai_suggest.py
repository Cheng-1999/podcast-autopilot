from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from podcast_autopilot import ai_adapters as ai_adapters_mod
from podcast_autopilot import ai_suggest as ai_suggest_mod
from podcast_autopilot.ai_suggest import (
    AISuggestError,
    build_prompt,
    command_executable_available,
    run_ai_suggest,
)


def stub_output(monkeypatch, stdout: str) -> None:
    """Replace the bounded runner with one that just hands back `stdout`.

    Only the *parsing* tests stub anything: the failure paths below drive real
    subprocesses instead, because `run_bounded` is the code that maps a launch
    failure, a non-zero exit or a timeout onto AISuggestError. Stubbing it
    there would test the stub.
    """
    monkeypatch.setattr(ai_adapters_mod, "run_bounded", lambda command, prompt, timeout_s, cwd: stdout)


def test_build_prompt_includes_timestamps_and_instructs_json_only():
    prompt = build_prompt(
        [{"start": 0.0, "end": 2.5, "text": "hello"}, {"start": 2.5, "end": 5.0, "text": "hello again, take two"}],
        duration=5.0,
    )
    assert "[0.00-2.50] hello" in prompt
    assert "JSON array" in prompt


def test_run_ai_suggest_parses_json_array(monkeypatch):
    seen: dict[str, object] = {}

    def fake_run_bounded(command, prompt, timeout_s, cwd):
        seen["command"] = command
        seen["prompt"] = prompt
        return 'noise before\n[{"start": 1.0, "end": 2.0, "reason": "retake"}]\ntrailing'

    monkeypatch.setattr(ai_adapters_mod, "run_bounded", fake_run_bounded)
    result = run_ai_suggest(["fake-cli", "-p"], "prompt")
    assert seen["command"] == ["fake-cli", "-p"]
    assert seen["prompt"] == "prompt"
    assert len(result) == 1
    assert result[0].start == 1.0 and result[0].end == 2.0 and result[0].reason == "retake"


def test_run_ai_suggest_drops_malformed_entries_without_raising(monkeypatch):
    stub_output(monkeypatch, '[{"start": "x"}, {"start": 1.0, "end": 2.0}]')
    result = run_ai_suggest(["fake-cli"], "prompt")
    assert len(result) == 1
    assert result[0].reason == "ai-suggested"


def test_run_ai_suggest_raises_on_missing_cli():
    with pytest.raises(AISuggestError, match="not found"):
        run_ai_suggest(["definitely-not-a-real-cli-xyz"], "prompt")


def test_run_ai_suggest_raises_when_the_executable_cannot_be_launched(monkeypatch):
    """PermissionError, "[WinError 193] is not a valid Win32 application" and
    friends all arrive as OSError from Popen; run_bounded turns any of them
    into an AISuggestError naming only the exception class."""

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(ai_adapters_mod.shutil, "which", lambda name: str(sys.executable))
    monkeypatch.setattr(ai_adapters_mod.subprocess, "Popen", refuse)
    with pytest.raises(AISuggestError, match="could not launch"):
        run_ai_suggest(["fake-cli"], "prompt")


def test_run_ai_suggest_launch_errors_never_include_full_argv():
    """Only the failure kind may appear in a launch-failure message -- a later
    argv entry can carry a flag value (e.g. an API key) that must not reach an
    HTTP error response."""
    secret_arg = "--api-key=SECRET-VALUE"
    with pytest.raises(AISuggestError) as excinfo:
        run_ai_suggest(["definitely-not-a-real-cli-xyz", secret_arg], "prompt")
    assert secret_arg not in str(excinfo.value)
    assert "SECRET-VALUE" not in str(excinfo.value)


def test_run_ai_suggest_raises_on_timeout():
    with pytest.raises(AISuggestError, match="timed out"):
        run_ai_suggest([sys.executable, "-c", "import time; time.sleep(30)"], "prompt", timeout_s=0.2)


def test_run_ai_suggest_raises_on_nonzero_exit():
    with pytest.raises(AISuggestError, match="exited 1"):
        run_ai_suggest([sys.executable, "-c", "raise SystemExit(1)"], "prompt", timeout_s=20)


def test_run_ai_suggest_nonzero_exit_never_includes_stderr():
    """A CLI rejecting a malformed argv entry (e.g. a bad `--api-key SECRET`
    flag) can echo that value back on stderr; this error reaches the
    ai-suggest endpoint's HTTP response, so stderr must never appear in it."""
    secret = "sk-super-secret-value"
    command = [sys.executable, "-c", f"import sys; sys.stderr.write('rejected --api-key={secret}'); raise SystemExit(1)"]
    with pytest.raises(AISuggestError) as excinfo:
        run_ai_suggest(command, "prompt", timeout_s=20)
    assert secret not in str(excinfo.value)


def test_run_ai_suggest_raises_when_no_json_array_found():
    with pytest.raises(AISuggestError, match="did not return a JSON array"):
        run_ai_suggest([sys.executable, "-c", "print(\"I don't see anything worth cutting.\")"], "prompt", timeout_s=20)


def test_run_ai_suggest_raises_when_the_reply_is_not_a_json_array():
    with pytest.raises(AISuggestError, match="invalid JSON"):
        run_ai_suggest([sys.executable, "-c", "print('[not json at all]')"], "prompt", timeout_s=20)


def test_run_ai_suggest_caps_suggestion_count(monkeypatch):
    entries = ", ".join(f'{{"start": {i}.0, "end": {i}.5, "reason": "x"}}' for i in range(30))
    stub_output(monkeypatch, f"[{entries}]")
    result = run_ai_suggest(["fake-cli"], "prompt")
    assert len(result) == 20


def test_command_executable_available_finds_something_on_path():
    assert command_executable_available(["python"]) or command_executable_available(["python3"])


def test_command_executable_available_false_for_missing_binary():
    assert command_executable_available(["definitely-not-a-real-cli-xyz"]) is False


def test_command_executable_available_false_for_empty_command():
    assert command_executable_available([]) is False


def test_command_executable_available_does_not_invoke_subprocess(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("command_executable_available must not run the command")

    monkeypatch.setattr(ai_adapters_mod, "run_bounded", fail_if_called)
    monkeypatch.setattr(subprocess, "Popen", fail_if_called)
    command_executable_available(["python"])


def test_nonfinite_timestamps_are_rejected(monkeypatch):
    stub_output(monkeypatch, '[{"start": NaN, "end": 2}, {"start": 1, "end": Infinity}]')
    assert run_ai_suggest(["fake"], "prompt") == []


def test_invalid_stdout_is_not_echoed_in_errors(monkeypatch):
    stub_output(monkeypatch, "PRIVATE TRANSCRIPT OR CREDENTIAL")
    with pytest.raises(AISuggestError) as caught:
        run_ai_suggest(["fake"], "prompt")
    assert "PRIVATE" not in str(caught.value)


def test_boolean_timestamps_are_not_seconds(monkeypatch):
    # JSON true/false are ints to float(); they must never become 1.0 s / 0.0 s.
    stub_output(monkeypatch, '[{"start": true, "end": 2}, {"start": 0, "end": true}]')
    assert run_ai_suggest(["fake"], "prompt") == []


def test_ai_suggest_no_longer_wraps_run_bounded_in_dead_handlers():
    """run_ai_json used to catch FileNotFoundError/PermissionError/
    TimeoutExpired and inspect a returncode that _execute hard-coded to 0.
    run_bounded raises AISuggestError for all of those, so those branches were
    unreachable -- and the tests that stubbed _execute were the only thing
    keeping them alive."""
    assert not hasattr(ai_suggest_mod, "_execute")
    assert shutil.which("definitely-not-a-real-cli-xyz") is None
