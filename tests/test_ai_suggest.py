from __future__ import annotations

import subprocess

import pytest

from podcast_autopilot.ai_suggest import (
    AISuggestError,
    build_prompt,
    command_executable_available,
    run_ai_suggest,
)


def test_build_prompt_includes_timestamps_and_instructs_json_only():
    prompt = build_prompt(
        [{"start": 0.0, "end": 2.5, "text": "hello"}, {"start": 2.5, "end": 5.0, "text": "hello again, take two"}],
        duration=5.0,
    )
    assert "[0.00-2.50] hello" in prompt
    assert "JSON array" in prompt


def test_run_ai_suggest_parses_json_array(monkeypatch):
    def fake_run(command, input, capture_output, text, encoding, timeout):
        assert command == ["fake-cli", "-p"]
        return subprocess.CompletedProcess(
            command, 0, stdout='noise before\n[{"start": 1.0, "end": 2.0, "reason": "retake"}]\ntrailing', stderr=""
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = run_ai_suggest(["fake-cli", "-p"], "prompt")
    assert len(result) == 1
    assert result[0].start == 1.0 and result[0].end == 2.0 and result[0].reason == "retake"


def test_run_ai_suggest_drops_malformed_entries_without_raising(monkeypatch):
    def fake_run(command, input, capture_output, text, encoding, timeout):
        return subprocess.CompletedProcess(command, 0, stdout='[{"start": "x"}, {"start": 1.0, "end": 2.0}]', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = run_ai_suggest(["fake-cli"], "prompt")
    assert len(result) == 1
    assert result[0].reason == "ai-suggested"


def test_run_ai_suggest_raises_on_missing_cli(monkeypatch):
    def fake_run(*args, **kwargs):
        raise FileNotFoundError()

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError, match="not found"):
        run_ai_suggest(["nonexistent-cli"], "prompt")


def test_run_ai_suggest_raises_on_permission_error(monkeypatch):
    def fake_run(*args, **kwargs):
        raise PermissionError()

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError, match="not permitted to run"):
        run_ai_suggest(["fake-cli"], "prompt")


def test_run_ai_suggest_raises_on_other_os_error(monkeypatch):
    """e.g. Windows' "[WinError 193] %1 is not a valid Win32 application" for
    an executable of the wrong format -- previously an uncaught OSError."""

    def fake_run(*args, **kwargs):
        raise OSError("not a valid Win32 application")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError, match="failed to launch"):
        run_ai_suggest(["fake-cli"], "prompt")


def test_run_ai_suggest_launch_errors_never_include_full_argv(monkeypatch):
    """Only the executable name may appear in a launch-failure message -- a
    later argv entry can carry a flag value (e.g. an API key) that must not
    reach an HTTP error response."""
    secret_arg = "--api-key=SECRET-VALUE"

    def fake_run(*args, **kwargs):
        raise FileNotFoundError()

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError) as excinfo:
        run_ai_suggest(["nonexistent-cli", secret_arg], "prompt")
    assert secret_arg not in str(excinfo.value)


def test_run_ai_suggest_raises_on_timeout(monkeypatch):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="fake-cli", timeout=1.0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError, match="timed out"):
        run_ai_suggest(["fake-cli"], "prompt", timeout_s=1.0)


def test_run_ai_suggest_raises_on_nonzero_exit(monkeypatch):
    def fake_run(command, input, capture_output, text, encoding, timeout):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="boom")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError, match="exited 1"):
        run_ai_suggest(["fake-cli"], "prompt")


def test_run_ai_suggest_nonzero_exit_never_includes_stderr(monkeypatch):
    """A CLI rejecting a malformed argv entry (e.g. a bad `--api-key SECRET`
    flag) can echo that value back on stderr; this error reaches the
    ai-suggest endpoint's HTTP response, so stderr must never appear in it."""
    secret = "sk-super-secret-value"

    def fake_run(command, input, capture_output, text, encoding, timeout):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr=f"error: rejected --api-key={secret}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError) as excinfo:
        run_ai_suggest(["fake-cli"], "prompt")
    assert secret not in str(excinfo.value)


def test_run_ai_suggest_raises_when_no_json_array_found(monkeypatch):
    def fake_run(command, input, capture_output, text, encoding, timeout):
        return subprocess.CompletedProcess(command, 0, stdout="I don't see anything worth cutting.", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(AISuggestError, match="did not return a JSON array"):
        run_ai_suggest(["fake-cli"], "prompt")


def test_run_ai_suggest_caps_suggestion_count(monkeypatch):
    entries = ", ".join(f'{{"start": {i}.0, "end": {i}.5, "reason": "x"}}' for i in range(30))

    def fake_run(command, input, capture_output, text, encoding, timeout):
        return subprocess.CompletedProcess(command, 0, stdout=f"[{entries}]", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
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

    monkeypatch.setattr(subprocess, "run", fail_if_called)
    monkeypatch.setattr(subprocess, "Popen", fail_if_called)
    command_executable_available(["python"])


def test_nonfinite_timestamps_are_rejected(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 0, stdout='[{"start": NaN, "end": 2}, {"start": 1, "end": Infinity}]', stderr=""
    ))
    assert run_ai_suggest(["fake"], "prompt") == []


def test_invalid_stdout_is_not_echoed_in_errors(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], 0, stdout="PRIVATE TRANSCRIPT OR CREDENTIAL", stderr=""
    ))
    with pytest.raises(AISuggestError) as caught:
        run_ai_suggest(["fake"], "prompt")
    assert "PRIVATE" not in str(caught.value)
