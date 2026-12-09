import sys

import pytest

from podcast_autopilot.ai_suggest import AISuggestError, run_ai_json


def test_custom_command_keeps_stdin_unicode_and_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = run_ai_json([sys.executable, "-c", "import sys,json,os; print(json.dumps([sys.stdin.buffer.read().decode('utf-8'), os.getcwd()]))"], "剪輯測試", 10)
    assert result == ["剪輯測試", str(tmp_path)]


def test_custom_command_output_limit():
    with pytest.raises(AISuggestError, match="output exceeded"):
        run_ai_json([sys.executable, "-c", "print('x' * 2100000)"], "test", 10)


def test_custom_command_timeout():
    with pytest.raises(AISuggestError, match="timed out"):
        run_ai_json([sys.executable, "-c", "import time; time.sleep(30)"], "test", .2)


def test_custom_command_stderr_is_not_exposed():
    with pytest.raises(AISuggestError) as error:
        run_ai_json([sys.executable, "-c", "import sys; sys.stderr.write('PRIVATE-CREDENTIAL'); sys.exit(2)"], "test", 10)
    assert "PRIVATE" not in str(error.value)


def test_custom_command_input_limit_precedes_launch():
    with pytest.raises(AISuggestError, match="input exceeds"):
        run_ai_json(["nonexistent-command"], "x" * 2000001, 10)
