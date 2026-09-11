"""Fixed headless CLI contracts. Requested restrictions are not sandbox certification."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

from .ai_suggest import AISuggestError

MAX_INPUT_BYTES = 2_000_000
MAX_OUTPUT_BYTES = 2_000_000


def adapter_command(provider: str) -> list[str]:
    if provider == "claude":
        return ["claude", "-p", "--output-format", "json", "--tools", "",
                "--safe-mode", "--no-session-persistence", "--disable-slash-commands",
                "--permission-mode", "dontAsk", "--permission-prompts", "none"]
    if provider == "codex":
        return ["codex", "--ask-for-approval", "never", "exec", "--sandbox", "read-only", "--ephemeral",
                "--skip-git-repo-check", "--json", "-"]
    if provider == "antigravity":
        return ["agy", "--input-format", "stream-json", "--output-format", "stream-json",
                "--mode", "plan", "--sandbox", "--disable-slash-commands"]
    raise AISuggestError("Unknown AI adapter")


def _stop(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        # Target only this invocation and its child tree, never a process name.
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            # Still terminate the direct process if tree termination is unavailable.
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def run_bounded(command: list[str], prompt: str, timeout_s: float, cwd: Path) -> str:
    payload = prompt.encode("utf-8")
    if len(payload) > MAX_INPUT_BYTES:
        raise AISuggestError("AI input exceeds the 2 MB limit; review a shorter interval")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise AISuggestError("AI timeout must be positive and finite")
    executable = shutil.which(command[0]) if command else None
    if not executable:
        raise AISuggestError("AI adapter executable not found on PATH")
    deadline = time.monotonic() + timeout_s
    # File-backed I/O avoids deadlocks on full pipes and unbounded RAM capture.
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        stdin.write(payload)
        stdin.seek(0)
        try:
            proc = subprocess.Popen([executable, *command[1:]], stdin=stdin, stdout=stdout, stderr=stderr,
                                    cwd=cwd, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                                    start_new_session=os.name != "nt")
        except OSError as exc:
            raise AISuggestError(f"AI adapter could not launch ({type(exc).__name__})") from None
        try:
            while True:
                if any(os.fstat(stream.fileno()).st_size > MAX_OUTPUT_BYTES for stream in (stdout, stderr)):
                    raise AISuggestError("AI adapter output exceeded the 2 MB limit")
                if proc.poll() is not None:
                    break
                if time.monotonic() >= deadline:
                    raise AISuggestError(f"AI adapter timed out after {timeout_s}s")
                time.sleep(0.05)
            if proc.returncode:
                raise AISuggestError(f"AI adapter exited {proc.returncode}; check CLI authentication and configuration")
            stdout.seek(0)
            try:
                return stdout.read(MAX_OUTPUT_BYTES).decode("utf-8")
            except UnicodeDecodeError:
                raise AISuggestError("AI adapter returned invalid UTF-8") from None
        finally:
            if proc.poll() is None:
                _stop(proc)


def _reject_constant(literal: str) -> float:
    """`NaN` / `Infinity` / `-Infinity`: accepted by `json.loads`, undefined by
    JSON and unstorable here (`suggestion_runs.serialize` uses allow_nan=False).
    Refusing them at the boundary keeps one bad number from aborting a save."""
    raise ValueError(f"non-JSON constant {literal}")


def decode_response(provider: str, output: str, expect: type = list) -> list | dict:
    """Unwrap a provider envelope and parse the answer text as JSON.

    `expect` is the JSON type the caller's contract requires -- `list` for the
    suggestion/review array, `dict` for the editorial object. Anything else is
    a contract violation and fails closed with the same opaque message as a
    broken envelope: model output, CLI errors, transcript fragments and
    credentials must never reach the caller.
    """
    try:
        if provider == "claude":
            envelope = json.loads(output, parse_constant=_reject_constant)
            if envelope.get("is_error") is not False or envelope.get("type") != "result":
                raise ValueError()
            text = envelope["result"]
        else:
            events = [json.loads(line, parse_constant=_reject_constant)
                      for line in output.splitlines() if line.strip()]
            if provider == "codex":
                if any(e.get("type") in ("error", "turn.failed") for e in events):
                    raise ValueError()
                messages = [e["item"]["text"] for e in events if e.get("type") == "item.completed"
                            and e.get("item", {}).get("type") == "agent_message"]
                if not messages or not events or events[-1].get("type") != "turn.completed":
                    raise ValueError()
                text = messages[-1]
            elif provider == "antigravity":
                results = [e["result"] for e in events if e.get("event") == "result"]
                if len(results) != 1 or results[0].get("status") != "SUCCESS":
                    raise ValueError()
                text = results[0]["response"]
            else:
                raise ValueError()
        result = json.loads(text, parse_constant=_reject_constant)
        if not isinstance(result, expect):
            raise ValueError()
        return result
    except (ValueError, KeyError, TypeError, AttributeError):
        # Never return model output, CLI errors, transcript fragments or credentials.
        raise AISuggestError("AI adapter returned an unsuccessful or invalid structured response") from None


def run_adapter(provider: str, prompt: str, timeout_s: float, expect: type = list) -> list | dict:
    command = adapter_command(provider)
    if provider == "antigravity":
        prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    # No repository instructions/media are implicitly supplied as workspace context.
    with tempfile.TemporaryDirectory(prefix="podcast-ai-", ignore_cleanup_errors=True) as directory:
        output = run_bounded(command, prompt, timeout_s, Path(directory))
    return decode_response(provider, output, expect)
