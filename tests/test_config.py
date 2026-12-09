from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from podcast_autopilot.config import (
    AISuggestConfigError,
    AppConfig,
    FFmpegNotFoundError,
    load_config,
    resolve_binary,
    resolve_ffmpeg_binaries,
)

EXE = ".exe" if os.name == "nt" else ""


@pytest.fixture
def fake_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / f"ffmpeg{EXE}").write_bytes(b"")
    (bin_dir / f"ffprobe{EXE}").write_bytes(b"")
    return bin_dir


def test_ffmpeg_path_as_directory_resolves_both(fake_bin: Path):
    ffmpeg, ffprobe = resolve_ffmpeg_binaries(AppConfig(ffmpeg_path=str(fake_bin)))
    assert ffmpeg == fake_bin / f"ffmpeg{EXE}"
    assert ffprobe == fake_bin / f"ffprobe{EXE}"


def test_ffmpeg_path_as_ffmpeg_exe_resolves_sibling_ffprobe(fake_bin: Path):
    ffmpeg, ffprobe = resolve_ffmpeg_binaries(AppConfig(ffmpeg_path=str(fake_bin / f"ffmpeg{EXE}")))
    assert ffmpeg == fake_bin / f"ffmpeg{EXE}"
    assert ffprobe == fake_bin / f"ffprobe{EXE}"
    assert ffprobe.stem == "ffprobe"


def test_ffmpeg_path_exe_without_sibling_falls_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lonely = tmp_path / f"ffmpeg{EXE}"
    lonely.write_bytes(b"")
    monkeypatch.setattr("podcast_autopilot.config.shutil.which", lambda name: None)
    monkeypatch.setattr("podcast_autopilot.config.DEFAULT_TOOLS_BIN", tmp_path / "nowhere")
    assert resolve_binary("ffmpeg", str(lonely)) == lonely
    with pytest.raises(FFmpegNotFoundError):
        resolve_binary("ffprobe", str(lonely))


def _write_config(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("source", [
    "ai_suggest: {command: [claude, SECRET-VALUE",
    "ai_suggest:\n  command: \"\\qSECRET-VALUE\"",
])
def test_malformed_yaml_has_sanitized_config_error(tmp_path: Path, source: str):
    path = tmp_path / "profile.yaml"
    path.write_text(source, encoding="utf-8")
    with pytest.raises(AISuggestConfigError, match="Profile YAML is invalid") as excinfo:
        load_config(path)
    assert "SECRET-VALUE" not in str(excinfo.value)


def test_ai_suggest_command_accepts_nonempty_argv_list(tmp_path: Path):
    config = load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude", "-p"]}}))
    assert config.ai_suggest_command == ["claude", "-p"]


def test_ai_suggest_command_none_when_unset(tmp_path: Path):
    config = load_config(_write_config(tmp_path, {}))
    assert config.ai_suggest_command is None


def test_ai_suggest_command_rejects_bare_string(tmp_path: Path):
    """A bare string used to be silently split into one-character argv
    entries by `list("claude -p")`; it must now be rejected instead."""
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": "claude -p"}}))


def test_ai_suggest_command_rejects_empty_list(tmp_path: Path):
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": []}}))


def test_ai_suggest_command_rejects_non_string_entries(tmp_path: Path):
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude", 1]}}))


def test_ai_suggest_command_rejects_blank_executable(tmp_path: Path):
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["  "]}}))


def test_ai_suggest_command_allows_blank_trailing_argv_entry(tmp_path: Path):
    """A later argv entry may legitimately be "" -- e.g. Claude Code's
    `--tools ""` disables built-in tools (see profiles/default.example.yaml)."""
    config = load_config(
        _write_config(tmp_path, {"ai_suggest": {"command": ["claude", "-p", "--tools", ""]}})
    )
    assert config.ai_suggest_command == ["claude", "-p", "--tools", ""]


def test_ai_suggest_timeout_rejects_zero_or_negative(tmp_path: Path):
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude"], "timeout_s": 0}}))
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude"], "timeout_s": -5}}))


def test_ai_suggest_timeout_rejects_non_finite(tmp_path: Path):
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude"], "timeout_s": float("inf")}}))


def test_ai_suggest_timeout_accepts_positive_number(tmp_path: Path):
    config = load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude"], "timeout_s": 30}}))
    assert config.ai_suggest_timeout_s == 30.0


def test_ai_suggest_block_rejects_non_mapping(tmp_path: Path):
    """`ai_suggest: "claude -p"` (a scalar instead of a mapping) used to hit
    `.get()` on a string and raise an uncaught AttributeError (-> HTTP 500);
    it must now be a controlled AISuggestConfigError."""
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": "claude -p"}))


def test_ai_suggest_command_rejects_embedded_nul(tmp_path: Path):
    """An embedded NUL would otherwise reach subprocess.run and raise an
    uncaught ValueError outside ai_suggest.py's controlled AISuggestError
    handlers; it must be rejected at config-validation time instead."""
    with pytest.raises(AISuggestConfigError):
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": ["claude\x00", "-p"]}}))


def test_ai_suggest_command_error_never_echoes_the_configured_value(tmp_path: Path):
    """A malformed `command` may itself be (or contain) a credential, e.g. a
    mistyped bare string "cli --api-key SECRET"; the exception text -- which
    can reach an HTTP response via /api/ai-suggest/status -- must not repeat
    it back."""
    secret = "cli --api-key SECRET-VALUE"
    with pytest.raises(AISuggestConfigError) as excinfo:
        load_config(_write_config(tmp_path, {"ai_suggest": {"command": secret}}))
    assert secret not in str(excinfo.value)
    assert "SECRET-VALUE" not in str(excinfo.value)
