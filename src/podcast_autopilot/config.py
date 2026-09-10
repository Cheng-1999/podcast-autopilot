from __future__ import annotations

import math
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TOOLS_BIN = PROJECT_ROOT / "tools" / "ffmpeg" / "bin"
DEFAULT_MODELS_DIR = PROJECT_ROOT / "tools" / "models"

# Isolated filler tokens; multi-character entries only match if faster-whisper's
# word-level alignment happens to emit them as a single word (CJK word
# boundaries are not guaranteed, see README).
DEFAULT_FILLER_WORDS: tuple[str, ...] = ("嗯", "呃", "啊", "那個", "就是說", "然後")


class FFmpegNotFoundError(RuntimeError):
    pass


class AISuggestConfigError(ValueError):
    """Raised when profile YAML cannot be parsed or its AI settings are malformed."""


class AutopilotConfigError(ValueError):
    """Raised when a profile's `autopilot:` block is malformed.

    Fail closed like the AI settings above: a typo in a threshold must stop
    the run, never silently fall back to a default that enables more cuts
    than the human asked for.
    """


AUTOPILOT_MODES = ("off", "review", "assist", "full")


@dataclass
class AppConfig:
    ffmpeg_path: str | None = None
    loudness_target_i: float = -16.0
    loudness_target_tp: float = -1.5
    profile_name: str = "default"
    pauses: "PauseConfig" = None  # type: ignore[assignment]
    whisper_model_size: str = "small"
    whisper_language: str | None = None  # None = auto-detect per file; else pin e.g. "zh", "en"
    filler_words: list[str] = field(default_factory=lambda: list(DEFAULT_FILLER_WORDS))
    filler_pause_threshold_s: float = 0.2
    filler_min_probability: float = 0.5
    filler_pre_roll_s: float = 0.15
    filler_post_roll_s: float = 0.05
    filler_carve_padding_start_s: float = 0.0
    filler_carve_padding_end_s: float = 0.0
    repeat_min_similarity: float = 0.6
    repeat_window_s: float = 120.0
    repeat_min_chars: int = 6
    denoise_engine: str = "auto"
    voice_chain: "VoiceChainConfig" = None  # type: ignore[assignment]
    clips: "ClipsConfig" = None  # type: ignore[assignment]
    # A CLI to shell out to for AI-suggested cuts (e.g. ["claude", "-p"], ["codex", "exec"]).
    # None (the default) disables the feature entirely -- nothing is ever invoked or sent
    # anywhere unless a profile opts in explicitly. See ai_suggest.py.
    ai_suggest_command: list[str] | None = None
    ai_suggest_timeout_s: float = 120.0
    ai_suggest_reviewers: dict[str, list[str] | str] = field(default_factory=dict)
    autopilot: "AutopilotConfig" = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.pauses is None:
            self.pauses = PauseConfig()
        if self.autopilot is None:
            self.autopilot = AutopilotConfig()
        if self.voice_chain is None:
            self.voice_chain = VoiceChainConfig(denoise_engine=self.denoise_engine)
        if self.clips is None:
            self.clips = ClipsConfig()


@dataclass
class AutopilotConfig:
    """Policy for autopilot.py: which proposals it may enable on its own.

    Defaults are deliberately conservative -- `review` tiers every candidate
    for a human and enables nothing -- so a profile that says nothing about
    autopilot never gets automatic cuts.
    """

    mode: str = "review"  # off | review | assist | full
    filler_min_probability: float = 0.85
    repeat_min_similarity: float = 0.85
    ai_max_cut_s: float = 20.0
    ai_require_unanimous: bool = True


@dataclass
class PauseConfig:
    noise: str = "0LU"  # relative to integrated loudness; "-35dB" = absolute dBFS
    min_duration: float = 0.6
    max_keep: float = 1.5
    target: float = 0.6
    guard: float = 0.15
    min_segment: float = 0.5
    head: float = 0.3
    tail: float = 1.0
    max_removed_fraction: float = 0.25


@dataclass
class ClipsConfig:
    # User-editable topic keywords scored by `clips` (profile.clips.keywords);
    # empty by default so a profile with no opinion on topic just skips that
    # scoring component instead of matching everything.
    keywords: list[str] = field(default_factory=list)
    min_duration: float = 30.0
    max_duration: float = 90.0
    pause_threshold_s: float = 0.4


@dataclass
class VoiceChainConfig:
    denoise_engine: str = "auto"
    highpass_hz: float = 80.0
    deesser_enabled: bool = True
    deesser_frequency: float = 0.5
    deesser_intensity: float = 0.3
    deesser_max: float = 0.5
    compressor_threshold_db: float = -18.0
    compressor_ratio: float = 3.0
    compressor_attack_ms: float = 15.0
    compressor_release_ms: float = 250.0
    loudness_target_i: float = -16.0
    loudness_target_tp: float = -1.5
    loudness_target_lra: float = 11.0
    adeclick: bool = False
    adeclip: bool = False


def _validate_ai_suggest_command(command: object) -> list[str] | None:
    """`None` (unset) disables ai_suggest; otherwise it must be a nonempty
    argv list of strings, its first entry (the executable) nonblank.
    `list("claude -p")` would silently split a string into one-character
    "words", so a bare string is rejected rather than coerced -- but a later
    entry may legitimately be `""` (e.g. Claude Code's `--tools ""` disables
    built-in tools; see profiles/default.example.yaml), so only the
    executable itself is required to be non-blank.

    Error messages never echo the configured value back: `command` may carry
    a credential (e.g. a mistyped bare string `"cli --api-key SECRET"`), and
    these messages can reach an HTTP response (see the ai-suggest/status
    endpoint in server/routes.py)."""
    if command is None:
        return None
    if not isinstance(command, list) or not command:
        raise AISuggestConfigError(
            "ai_suggest.command must be a nonempty list of strings, e.g. [\"claude\", \"-p\"]; "
            f"got a {type(command).__name__}"
        )
    validated: list[str] = []
    for entry in command:
        if not isinstance(entry, str):
            raise AISuggestConfigError(
                f"ai_suggest.command entries must be strings; got an entry of type {type(entry).__name__}"
            )
        if "\x00" in entry:
            # subprocess.run raises an uncaught ValueError on an embedded NUL
            # (outside ai_suggest.py's controlled AISuggestError handlers) --
            # reject it here instead, before it ever reaches a launch attempt.
            raise AISuggestConfigError("ai_suggest.command entries must not contain NUL characters")
        validated.append(entry)
    if not validated[0].strip():
        raise AISuggestConfigError("ai_suggest.command's first entry (the executable) must be a nonempty string")
    return validated


def _validate_ai_suggest_timeout(value: object) -> float:
    try:
        timeout = float(value)
    except (TypeError, ValueError) as exc:
        raise AISuggestConfigError(
            f"ai_suggest.timeout_s must be a positive finite number; got a {type(value).__name__}"
        ) from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise AISuggestConfigError("ai_suggest.timeout_s must be a positive finite number")
    return timeout


def _validate_unit_interval(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AutopilotConfigError(f"autopilot.{name} must be a number in [0, 1]") from exc
    if not math.isfinite(number) or not (0.0 <= number <= 1.0):
        raise AutopilotConfigError(f"autopilot.{name} must be a number in [0, 1]; got {number}")
    return number


def _load_autopilot_config(data: object) -> AutopilotConfig:
    """Parse the profile's `autopilot:` block. A missing block means defaults."""
    if data is None:
        return AutopilotConfig()
    if not isinstance(data, dict):
        raise AutopilotConfigError(f"autopilot must be a mapping; got a {type(data).__name__}")
    mode = data.get("mode", "review")
    if mode not in AUTOPILOT_MODES:
        raise AutopilotConfigError(f"autopilot.mode must be one of {list(AUTOPILOT_MODES)}; got {mode!r}")
    try:
        ai_max_cut_s = float(data.get("ai_max_cut_s", 20.0))
    except (TypeError, ValueError) as exc:
        raise AutopilotConfigError("autopilot.ai_max_cut_s must be a positive finite number") from exc
    if not math.isfinite(ai_max_cut_s) or ai_max_cut_s <= 0:
        raise AutopilotConfigError(
            f"autopilot.ai_max_cut_s must be a positive finite number; got {ai_max_cut_s}"
        )
    return AutopilotConfig(
        mode=mode,
        filler_min_probability=_validate_unit_interval(
            data.get("filler_min_probability", 0.85), "filler_min_probability"
        ),
        repeat_min_similarity=_validate_unit_interval(
            data.get("repeat_min_similarity", 0.85), "repeat_min_similarity"
        ),
        ai_max_cut_s=ai_max_cut_s,
        ai_require_unanimous=bool(data.get("ai_require_unanimous", True)),
    )


def load_config(config_path: Path | None = None) -> AppConfig:
    if config_path is None or not config_path.is_file():
        return AppConfig()
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        # Parser diagnostics include source lines, which may contain credentials.
        raise AISuggestConfigError(
            "Profile YAML is invalid; fix the YAML syntax in the selected profile file"
        ) from None
    if not isinstance(data, dict):
        raise AISuggestConfigError("Profile YAML must be a mapping")
    pauses = data.get("pauses") or {}
    voice = data.get("voice_chain") or {}
    clips = data.get("clips") or {}
    repeats = data.get("repeats") or {}
    denoise = data.get("denoise") or {}
    engine = str(denoise.get("engine", voice.get("denoise_engine", "auto")))
    autopilot = _load_autopilot_config(data.get("autopilot"))
    ai_suggest = data.get("ai_suggest") or {}
    if not isinstance(ai_suggest, dict):
        raise AISuggestConfigError(f"ai_suggest must be a mapping; got a {type(ai_suggest).__name__}")
    ai_suggest_command = _validate_ai_suggest_command(ai_suggest.get("command"))
    ai_suggest_timeout_s = _validate_ai_suggest_timeout(ai_suggest.get("timeout_s", 120.0))
    reviewers = ai_suggest.get("reviewers", {})
    if not isinstance(reviewers, dict) or any(name not in ("claude", "codex", "antigravity") for name in reviewers):
        raise AISuggestConfigError("ai_suggest.reviewers must map claude, codex or antigravity to command arrays or builtin")
    validated_reviewers = {}
    for name, command in reviewers.items():
        if command == "builtin":
            validated_reviewers[name] = command
            continue
        validated = _validate_ai_suggest_command(command)
        if validated is None:
            raise AISuggestConfigError("Reviewer commands must be nonempty command arrays")
        validated_reviewers[name] = validated
    return AppConfig(
        ffmpeg_path=data.get("ffmpeg_path"),
        loudness_target_i=float(data.get("loudness_target_i", -16.0)),
        loudness_target_tp=float(data.get("loudness_target_tp", -1.5)),
        profile_name=str(data.get("name", "default")),
        whisper_model_size=str(data.get("whisper_model_size", "small")),
        whisper_language=data.get("whisper_language") or None,
        filler_words=list(data.get("filler_words", DEFAULT_FILLER_WORDS)),
        filler_pause_threshold_s=float(data.get("filler_pause_threshold_s", 0.2)),
        filler_min_probability=float(data.get("filler_min_probability", 0.5)),
        filler_pre_roll_s=float(data.get("filler_pre_roll_s", 0.15)),
        filler_post_roll_s=float(data.get("filler_post_roll_s", 0.05)),
        filler_carve_padding_start_s=float(data.get("filler_carve_padding_start_s", 0.0)),
        filler_carve_padding_end_s=float(data.get("filler_carve_padding_end_s", 0.0)),
        repeat_min_similarity=float(repeats.get("min_similarity", 0.6)),
        repeat_window_s=float(repeats.get("window_s", 120.0)),
        repeat_min_chars=int(repeats.get("min_chars", 6)),
        denoise_engine=engine,
        ai_suggest_command=ai_suggest_command,
        ai_suggest_timeout_s=ai_suggest_timeout_s,
        ai_suggest_reviewers=validated_reviewers,
        autopilot=autopilot,
        clips=ClipsConfig(
            keywords=list(clips.get("keywords", [])),
            min_duration=float(clips.get("min_duration", 30.0)),
            max_duration=float(clips.get("max_duration", 90.0)),
            pause_threshold_s=float(clips.get("pause_threshold_s", 0.4)),
        ),
        voice_chain=VoiceChainConfig(
            denoise_engine=engine,
            highpass_hz=float(voice.get("highpass_hz", 80.0)),
            deesser_enabled=bool(voice.get("deesser_enabled", True)),
            deesser_frequency=float(voice.get("deesser_frequency", 0.5)),
            deesser_intensity=float(voice.get("deesser_intensity", 0.3)),
            deesser_max=float(voice.get("deesser_max", 0.5)),
            compressor_threshold_db=float(voice.get("compressor_threshold_db", -18.0)),
            compressor_ratio=float(voice.get("compressor_ratio", 3.0)),
            compressor_attack_ms=float(voice.get("compressor_attack_ms", 15.0)),
            compressor_release_ms=float(voice.get("compressor_release_ms", 250.0)),
            loudness_target_i=float(voice.get("loudness_target_i", data.get("loudness_target_i", -16.0))),
            loudness_target_tp=float(voice.get("loudness_target_tp", data.get("loudness_target_tp", -1.5))),
            loudness_target_lra=float(voice.get("loudness_target_lra", 11.0)),
            adeclick=bool(voice.get("adeclick", False)),
            adeclip=bool(voice.get("adeclip", False)),
        ),
        pauses=PauseConfig(
            noise=str(pauses.get("noise", "0LU")),
            min_duration=float(pauses.get("min_duration", pauses.get("d", 0.6))),
            max_keep=float(pauses.get("max_keep", 1.5)),
            target=float(pauses.get("target", 0.6)),
            guard=float(pauses.get("guard", 0.15)),
            min_segment=float(pauses.get("min_segment", 0.5)),
            head=float(pauses.get("head", 0.3)),
            tail=float(pauses.get("tail", 1.0)),
            max_removed_fraction=float(pauses.get("max_removed_fraction", 0.25)),
        ),
    )


def resolve_binary(name: str, configured_path: str | None = None) -> Path:
    """Resolve an ffmpeg-suite binary.

    Order: configured_path > PATH > tools/ffmpeg/bin. Fails closed with a
    message pointing at the README install steps.

    `configured_path` may be a directory (looked up for `<name>.exe`) or a
    path to one executable. If it names an executable with a different stem
    (e.g. ffmpeg.exe while resolving ffprobe), the sibling `<name>.exe` in
    the same directory is used, so a single `ffmpeg_path` setting serves
    both tools instead of returning ffmpeg.exe for ffprobe.
    """
    exe_name = f"{name}.exe" if os.name == "nt" else name

    if configured_path:
        configured = Path(configured_path)
        if configured.is_dir():
            candidate = configured / exe_name
        elif configured.stem.lower() == name.lower():
            candidate = configured
        else:
            candidate = configured.parent / exe_name
        if candidate.is_file():
            return candidate

    found_on_path = shutil.which(name)
    if found_on_path:
        return Path(found_on_path)

    bundled = DEFAULT_TOOLS_BIN / exe_name
    if bundled.is_file():
        return bundled

    raise FFmpegNotFoundError(
        f"Could not find '{name}'. Install it with "
        f"`winget install Gyan.FFmpeg`, add it to PATH, or place it in "
        f"{DEFAULT_TOOLS_BIN} (see README.md)."
    )


def resolve_ffmpeg_binaries(config: AppConfig | None = None) -> tuple[Path, Path]:
    config = config or AppConfig()
    ffmpeg = resolve_binary("ffmpeg", config.ffmpeg_path)
    ffprobe = resolve_binary("ffprobe", config.ffmpeg_path)
    return ffmpeg, ffprobe
