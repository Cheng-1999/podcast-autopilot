"""Optional AI-assisted cut suggestions.

Shells out to a locally installed AI coding-agent CLI (e.g. `claude -p`,
`codex exec`) the same way the sibling `agentboard` project drives those
CLIs for code review: feed it a prompt over stdin, read structured JSON back
from stdout. Nothing here is invoked unless a profile sets
`ai_suggest.command` explicitly (see config.py), and nothing this module
returns is ever written to a plan directly -- every suggestion is validated
with `audit.audit_plan` and surfaced to the human in the Review page for a
one-click accept/discard, the same trust boundary as the pause/filler/clip
detectors already in this pipeline.
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from dataclasses import dataclass

DEFAULT_TIMEOUT_S = 120.0
MAX_SUGGESTIONS = 20


class AISuggestError(RuntimeError):
    pass


@dataclass
class CutSuggestion:
    start: float
    end: float
    reason: str


def build_prompt(segments: list[dict], duration: float) -> str:
    lines = [
        "You are reviewing a podcast episode transcript to find spans of audio "
        "worth cutting: redundant retakes of the same sentence, off-topic "
        "tangents, or a mistake the speaker immediately corrected. Pauses and "
        "filler words (um, uh, etc.) are already handled by other tools -- do "
        "not suggest those.",
        f"The audio is {duration:.1f} seconds long. Each line below is "
        '"[start-end] text" with timestamps in seconds.',
        "",
    ]
    for seg in segments:
        lines.append(f"[{float(seg['start']):.2f}-{float(seg['end']):.2f}] {seg.get('text', '')}")
    lines.append("")
    lines.append(
        "Reply with ONLY a JSON array (no prose, no markdown fences) of objects "
        '{"start": <seconds>, "end": <seconds>, "reason": "<short reason>"}, one '
        "per span you recommend cutting. Reply with [] if nothing stands out."
    )
    return "\n".join(lines)


def command_executable_available(command: list[str]) -> bool:
    """Whether the configured command's executable can be located, without
    running it. A presence check only -- it cannot confirm the CLI is
    authenticated or that inference will actually succeed."""
    if not command:
        return False
    return shutil.which(command[0]) is not None


def _extract_json_array(text: str) -> list:
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end < start:
        raise AISuggestError("AI CLI did not return a JSON array")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AISuggestError(f"AI CLI returned invalid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise AISuggestError("AI CLI's JSON reply was not a list")
    return data


def run_ai_json(
    command: list[str],
    prompt: str,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> list:
    """Run the configured AI CLI under `ai_adapters.run_bounded` and pull a
    JSON array out of its stdout.

    Every failure mode -- missing or unrunnable executable, non-zero exit,
    timeout, oversized input/output, invalid UTF-8 -- is raised by
    `run_bounded` as `AISuggestError` and passed straight through. Wrapping it
    here would only re-word messages that are already argv- and stderr-free,
    which matters because they reach the ai-suggest endpoint's HTTP error
    response: a later argv entry can hold an API key, and a CLI rejecting a
    malformed flag can echo that value back on stderr.

    Custom commands keep the server's working directory (`Path.cwd()`), the
    same directory a plain `subprocess.run(cwd=None)` would have inherited.
    """
    # Lazy import avoids the shared AISuggestError dependency cycle.
    from .ai_adapters import run_bounded

    output = run_bounded(list(command), prompt, timeout_s, Path.cwd())
    return _extract_json_array(output)


def run_ai_suggest(command: list[str], prompt: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> list[CutSuggestion]:
    raw = run_ai_json(command, prompt, timeout_s)[:MAX_SUGGESTIONS]
    suggestions: list[CutSuggestion] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        if isinstance(entry.get("start"), bool) or isinstance(entry.get("end"), bool):
            continue
        try:
            start = float(entry["start"])
            end = float(entry["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(start) or not math.isfinite(end):
            continue
        reason = str(entry.get("reason") or "ai-suggested")
        suggestions.append(CutSuggestion(start=start, end=end, reason=reason))
    return suggestions
