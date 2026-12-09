from __future__ import annotations

import math
import os
import re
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


class SpliceConfigError(ValueError):
    """Raised when a profile's `splice:` block is malformed.

    Fail closed like the autopilot block: a typo in a snap window or a gap
    target silently widening every cut is worse than refusing to run.
    """


class LoudnessConfigError(ValueError):
    """Raised when a profile's `loudness:` block or its targets are malformed.

    Fail closed like the blocks above: a delivery target nobody meant is an
    episode that has to be rendered again, and a true-peak ceiling above what
    EBU R128 s1 allows is a deliverable a platform will re-encode.
    """


AUTOPILOT_MODES = ("off", "review", "assist", "full")

# --- loudness delivery targets ----------------------------------------------

# One (integrated LUFS, true peak dBTP) pair per delivery destination, so a
# profile says where the episode is going instead of restating two numbers
# every consumer has to agree on. `custom` is the escape hatch: it carries the
# historical defaults and expects the profile to state `loudness_target_i` /
# `loudness_target_tp` explicitly.
LOUDNESS_PRESETS: dict[str, tuple[float, float, str]] = {
    "podcast": (-16.0, -1.5, "Podcast default: Apple/Spotify-safe with 0.5 dB of extra true-peak headroom"),
    "spotify": (-14.0, -1.0, "Spotify / Amazon Music normalisation target"),
    "apple": (-16.0, -1.0, "Apple Podcasts recommended delivery target"),
    "youtube": (-14.0, -1.0, "YouTube playback normalisation target"),
    "ebu": (-23.0, -1.0, "EBU R128 broadcast target"),
    "custom": (-16.0, -1.5, "Explicit loudness_target_i / loudness_target_tp from the profile"),
}
LOUDNESS_PRESET_NAMES = tuple(LOUDNESS_PRESETS)

# EBU R128 s1: a programme louder than -23 LUFS may not peak above -1 dBTP,
# and one at or below -24 LUFS not above -2 dBTP. The band between the two is
# deliberately unconstrained -- that is where R128's own -23 LUFS target sits.
TRUE_PEAK_RULE = "EBU R128 s1 true-peak rule"

# A mono file is measured by `ebur128` as if it were dual-mono, which reads
# ~3 LU louder than the same programme in stereo. Lowering the target by that
# much is what makes a mono part land where a stereo one does on playback.
DUAL_MONO_COMPENSATION_LU = 3.0


def true_peak_ceiling(target_i: float) -> float | None:
    """The loosest true peak `target_i` allows, or None where the rule is silent."""
    if not math.isfinite(target_i):
        return None
    if target_i > -23.0:
        return -1.0
    if target_i <= -24.0:
        return -2.0
    return None


def _loudness_number(value: object, name: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise LoudnessConfigError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise LoudnessConfigError(f"{name} must be a finite number; got {number}")
    return number


def resolve_loudness_targets(
    preset: object = "podcast",
    target_i: object = None,
    target_tp: object = None,
    *,
    where: str = "loudness",
) -> tuple[float, float]:
    """(integrated LUFS, true peak dBTP) for one consumer, preset resolved.

    An explicit `loudness_target_i` / `loudness_target_tp` overrides the
    preset; anything the profile left unset the preset fills in, so
    `voice_chain`, `assemble`, `plan.render` and the QC targets all see one
    pair of numbers rather than each re-deriving them.

    The true-peak rule only ever tightens: a preset's ceiling is clamped down
    to what `true_peak_ceiling` allows, while an *explicit* ceiling looser than
    the rule is a refusal naming the rule -- silently overriding a number a
    human wrote in a profile would be worse than stopping.
    """
    if preset is None:
        preset = "podcast"
    if preset not in LOUDNESS_PRESETS:
        raise LoudnessConfigError(
            f"{where}.preset must be one of {list(LOUDNESS_PRESET_NAMES)}; got {preset!r}"
        )
    preset_i, preset_tp, _note = LOUDNESS_PRESETS[preset]
    explicit_tp = target_tp is not None
    # The profile key to name in a refusal: the top-level pair is written
    # `loudness_target_tp`, a consumer's own pair `voice_chain.loudness_target_tp`.
    # Naming the wrong one sends the reader to a line that is not there.
    prefix = "" if where == "loudness" else f"{where}."
    resolved_i = preset_i if target_i is None else _loudness_number(target_i, f"{prefix}loudness_target_i")
    resolved_tp = preset_tp if target_tp is None else _loudness_number(target_tp, f"{prefix}loudness_target_tp")
    ceiling = true_peak_ceiling(resolved_i)
    if ceiling is not None and resolved_tp > ceiling:
        if explicit_tp:
            raise LoudnessConfigError(
                f"{prefix}loudness_target_tp {resolved_tp:g} dBTP is above the {ceiling:g} dBTP ceiling the "
                f"{TRUE_PEAK_RULE} sets for an integrated target of {resolved_i:g} LUFS; "
                "lower the ceiling or raise the integrated target"
            )
        resolved_tp = ceiling
    return resolved_i, resolved_tp


def effective_loudness_target_i(
    target_i: float, *, channels: int | None, dual_mono_compensation: bool
) -> tuple[float, bool]:
    """The integrated target to render to, plus whether compensation applied.

    Compensation is opt-in (`loudness.dual_mono_compensation`, default false):
    platforms measure the delivered file, and a mono file is measured as mono.
    Even when it is on, only a *mono* output is compensated: a stereo render is
    already measured the way it will be played back, so lowering its target
    would simply make the episode 3 LU quiet.
    """
    if dual_mono_compensation and channels == 1:
        return target_i - DUAL_MONO_COMPENSATION_LU, True
    return target_i, False


def part_loudness_targets(config: "AppConfig") -> tuple[float, float]:
    """The (integrated LUFS, true peak dBTP) pair one *part* is rendered to.

    `clean` renders a part with the voice chain, and a profile may point that
    chain at its own pair (`voice_chain.loudness_target_i` / `_tp`) instead of
    the episode master's. Every part-level reader -- `plan.render`, the QC
    endpoint, the loudness meter -- has to quote the number the part was
    actually rendered to; reading the top-level pair instead reports every part
    off-target by exactly the size of the override. `assemble` keeps using the
    top-level pair: that is the episode's delivery target, not the chain's.
    """
    chain = getattr(config, "voice_chain", None)
    if chain is None:
        return float(config.loudness_target_i), float(config.loudness_target_tp)
    return float(chain.loudness_target_i), float(chain.loudness_target_tp)


def loudness_preset_table() -> list[dict]:
    """The preset table the dashboard shows, in declaration order."""
    return [
        {"name": name, "i": values[0], "tp": values[1], "note": values[2]}
        for name, values in LOUDNESS_PRESETS.items()
    ]


# How autopilot enables a filler/repeat proposal: remove the span, or keep its
# duration and replace its audio with room tone (see plan.PlanItem.mode).
AUTOPILOT_FILLER_MODES = ("cut", "mute")
SPLICE_BREATH_MODES = ("keep_one", "keep_left", "keep_right", "ignore")
SPLICE_ROOM_TONE_MODES = ("auto", "off")

# A level threshold is either absolute dBFS (`-45`, `"-45dB"`) or relative to
# the file's integrated loudness (`"-20LU"`). One grammar for both
# `pauses.noise` and `splice.silence_db`: a fixed dBFS threshold cannot serve a
# raw recording and a -16 LUFS cleaned part at once, and two dialects for the
# same idea would be one more thing to get wrong in a profile.
_RELATIVE_LEVEL = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*LU\s*$", re.IGNORECASE)
_ABSOLUTE_LEVEL = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?:dBFS|dB)?\s*$", re.IGNORECASE)


def relative_level_offset(value: object) -> float | None:
    """The LU offset of a relative threshold, or None when it is absolute.

    `"-20LU"` -> -20.0; `-45`, `"-45dB"`, `"-45"` -> None (absolute dBFS).
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None
    match = _RELATIVE_LEVEL.match(str(value))
    return float(match.group(1)) if match else None


def absolute_level_db(value: object) -> float:
    """`value` read as an absolute dBFS number. Raises ValueError otherwise."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = _ABSOLUTE_LEVEL.match(str(value))
    if not match:
        raise ValueError(f"{value!r} is not a dBFS level or an 'LU' offset")
    return float(match.group(1))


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
    # A built-in adapter ("claude" | "codex" | "antigravity") for the editorial
    # pass, used when no `command` is configured. `command` wins when both are
    # set: an explicit argv list is the more specific statement of intent.
    ai_suggest_proposer: str | None = None
    ai_suggest_timeout_s: float = 120.0
    ai_suggest_reviewers: dict[str, list[str] | str] = field(default_factory=dict)
    autopilot: "AutopilotConfig" = None  # type: ignore[assignment]
    splice: "SpliceConfig" = None  # type: ignore[assignment]
    loudness: "LoudnessConfig" = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.pauses is None:
            self.pauses = PauseConfig()
        if self.loudness is None:
            self.loudness = LoudnessConfig()
        if self.autopilot is None:
            self.autopilot = AutopilotConfig()
        if self.splice is None:
            self.splice = SpliceConfig()
        if self.voice_chain is None:
            self.voice_chain = VoiceChainConfig(denoise_engine=self.denoise_engine)
        if self.clips is None:
            self.clips = ClipsConfig()


@dataclass
class LoudnessConfig:
    """Where this profile's audio is going, and how mono is measured.

    `preset` names the delivery target (see `LOUDNESS_PRESETS`); explicit
    `loudness_target_i` / `loudness_target_tp` in the profile still win.
    `dual_mono_compensation` is **off by default** and opt-in: turning it on
    lowers a mono output's integrated target by `DUAL_MONO_COMPENSATION_LU`
    (the Auphonic convention), so the mono part plays back as loud as the
    stereo one next to it. It stays off by default because Spotify and Apple
    measure the delivered file itself, and a mono file is measured as mono --
    compensating by default would re-target every existing -16 LUFS export to
    -19 and report it non-compliant with nothing having changed.
    """

    preset: str = "podcast"
    dual_mono_compensation: bool = False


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
    # "cut" removes an auto-enabled filler/repeat; "mute" keeps its duration
    # and substitutes room tone, which buys no time but never shifts a
    # timestamp -- the safe default for a part that is already cut to length.
    filler_mode: str = "cut"
    # An `auto` decision must also *sound* right: with the guard on, every
    # candidate that survived the tiering rules is analysed by the splice
    # engine and demoted to `review` when the predicted join is a cut inside a
    # phrase. It only ever demotes (see autopilot.join_guard_reason).
    join_guard: bool = True


@dataclass
class SpliceConfig:
    """Render-time policy for `splice.py`: how an approved cut is joined.

    Every value is a policy, never a plan edit: the human's approved span is
    still the source of truth and refinement may only extend a cut into
    silence or a breath (see docs/SPLICE-EDITORIAL-SPEC.md, rules 1-8).
    Defaults match that spec; a profile with no `splice:` block gets them
    with `enabled: true`.

    `silence_db` is the one threshold that cannot be a fixed number for every
    recording: `"-20LU"` is 20 LU below the file's integrated loudness
    (-36.5 dBFS on a cleaned -16.5 LUFS part), while a plain number or
    `"-45dB"` stays absolute dBFS. Denoised room tone sits above -45 dBFS on
    normalised audio, so the old fixed default classified it as content and
    reported "no silence" at most joins. `splice.resolve_silence_db` turns
    either form into the dBFS value the frame classifier uses.
    """

    enabled: bool = True
    snap_window_ms: float = 60.0
    zero_cross_ms: float = 5.0
    silence_db: float | str = "-20LU"
    breath: str = "keep_one"
    breath_max_ms: float = 500.0
    gap_target_ms: float = 200.0
    gap_min_ms: float = 60.0
    gap_max_ms: float = 400.0
    gap_filler_ms: float = 90.0
    crossfade_silence_ms: float = 5.0
    crossfade_speech_ms: float = 25.0
    level_jump_db: float = 6.0
    room_tone: str = "auto"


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


AI_PROVIDERS = ("claude", "codex", "antigravity")


def _validate_ai_suggest_proposer(value: object) -> str | None:
    """`None` (unset) leaves the editorial pass without a built-in proposer.

    Only the three fixed adapter labels are accepted; an unknown value would
    otherwise reach `ai_adapters.adapter_command` at run time and fail there,
    long after the profile could have been corrected.
    """
    if value is None:
        return None
    if value not in AI_PROVIDERS:
        raise AISuggestConfigError(
            f"ai_suggest.proposer must be one of {AI_PROVIDERS} or unset"
        )
    return str(value)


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
    filler_mode = data.get("filler_mode", "cut")
    if filler_mode not in AUTOPILOT_FILLER_MODES:
        raise AutopilotConfigError(
            f"autopilot.filler_mode must be one of {list(AUTOPILOT_FILLER_MODES)}; got {filler_mode!r}"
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
        filler_mode=filler_mode,
        join_guard=bool(data.get("join_guard", True)),
    )


def _load_loudness_config(data: object) -> LoudnessConfig:
    """Parse the profile's `loudness:` block. A missing block means defaults."""
    if data is None:
        return LoudnessConfig()
    if not isinstance(data, dict):
        raise LoudnessConfigError(f"loudness must be a mapping; got a {type(data).__name__}")
    preset = data.get("preset", "podcast")
    if preset not in LOUDNESS_PRESETS:
        raise LoudnessConfigError(
            f"loudness.preset must be one of {list(LOUDNESS_PRESET_NAMES)}; got {preset!r}"
        )
    return LoudnessConfig(
        preset=str(preset),
        dual_mono_compensation=bool(data.get("dual_mono_compensation", False)),
    )


def _splice_number(data: dict, name: str, default: float) -> float:
    """A `splice:` scalar: positive and finite, or the block is refused."""
    try:
        number = float(data.get(name, default))
    except (TypeError, ValueError) as exc:
        raise SpliceConfigError(f"splice.{name} must be a positive finite number") from exc
    if not math.isfinite(number) or number <= 0:
        raise SpliceConfigError(f"splice.{name} must be a positive finite number; got {number}")
    return number


def _splice_silence_db(value: object) -> float | str:
    """Validate `splice.silence_db`, keeping a relative threshold relative.

    Absolute forms are normalised to a float so the config hash does not change
    when a profile writes `-45` instead of `"-45dB"`; a relative one is kept as
    a canonical `"<offset>LU"` string because it cannot be resolved until a
    file's integrated loudness is known.
    """
    offset = relative_level_offset(value)
    if offset is not None:
        if not math.isfinite(offset) or offset > 0:
            raise SpliceConfigError(
                f"splice.silence_db must be an 'LU' offset at or below 0; got {value!r}"
            )
        return f"{offset:g}LU"
    try:
        absolute = absolute_level_db(value)
    except (TypeError, ValueError) as exc:
        raise SpliceConfigError(
            "splice.silence_db must be a finite dBFS value (-45, \"-45dB\") or an "
            f"offset relative to integrated loudness (\"-20LU\"); got {value!r}"
        ) from exc
    # silence_db is a dBFS threshold, so it is negative by nature and the
    # "positive finite" rule for the other scalars would reject every sane value.
    if not math.isfinite(absolute) or absolute > 0:
        raise SpliceConfigError(f"splice.silence_db must be a finite dBFS value at or below 0; got {absolute}")
    return absolute


def _load_splice_config(data: object) -> SpliceConfig:
    """Parse the profile's `splice:` block. A missing block means defaults."""
    if data is None:
        return SpliceConfig()
    if not isinstance(data, dict):
        raise SpliceConfigError(f"splice must be a mapping; got a {type(data).__name__}")
    breath = data.get("breath", "keep_one")
    if breath not in SPLICE_BREATH_MODES:
        raise SpliceConfigError(f"splice.breath must be one of {list(SPLICE_BREATH_MODES)}; got {breath!r}")
    room_tone = data.get("room_tone", "auto")
    if room_tone not in SPLICE_ROOM_TONE_MODES:
        raise SpliceConfigError(f"splice.room_tone must be one of {list(SPLICE_ROOM_TONE_MODES)}; got {room_tone!r}")
    silence_db = _splice_silence_db(data.get("silence_db", SpliceConfig.silence_db))
    config = SpliceConfig(
        enabled=bool(data.get("enabled", True)),
        snap_window_ms=_splice_number(data, "snap_window_ms", 60.0),
        zero_cross_ms=_splice_number(data, "zero_cross_ms", 5.0),
        silence_db=silence_db,
        breath=breath,
        breath_max_ms=_splice_number(data, "breath_max_ms", 500.0),
        gap_target_ms=_splice_number(data, "gap_target_ms", 200.0),
        gap_min_ms=_splice_number(data, "gap_min_ms", 60.0),
        gap_max_ms=_splice_number(data, "gap_max_ms", 400.0),
        gap_filler_ms=_splice_number(data, "gap_filler_ms", 90.0),
        crossfade_silence_ms=_splice_number(data, "crossfade_silence_ms", 5.0),
        crossfade_speech_ms=_splice_number(data, "crossfade_speech_ms", 25.0),
        level_jump_db=_splice_number(data, "level_jump_db", 6.0),
        room_tone=room_tone,
    )
    if not (config.gap_min_ms <= config.gap_target_ms <= config.gap_max_ms):
        raise SpliceConfigError(
            "splice requires gap_min_ms <= gap_target_ms <= gap_max_ms; got "
            f"{config.gap_min_ms}, {config.gap_target_ms}, {config.gap_max_ms}"
        )
    return config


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
    splice = _load_splice_config(data.get("splice"))
    loudness = _load_loudness_config(data.get("loudness"))
    # One pair of numbers for every consumer: the preset fills in whatever the
    # profile left unset, and the true-peak rule clamps what it filled in.
    target_i, target_tp = resolve_loudness_targets(
        loudness.preset, data.get("loudness_target_i"), data.get("loudness_target_tp")
    )
    voice_target_i, voice_target_tp = resolve_loudness_targets(
        loudness.preset,
        voice.get("loudness_target_i", data.get("loudness_target_i")),
        voice.get("loudness_target_tp", data.get("loudness_target_tp")),
        where="voice_chain",
    )
    ai_suggest = data.get("ai_suggest") or {}
    if not isinstance(ai_suggest, dict):
        raise AISuggestConfigError(f"ai_suggest must be a mapping; got a {type(ai_suggest).__name__}")
    ai_suggest_command = _validate_ai_suggest_command(ai_suggest.get("command"))
    ai_suggest_proposer = _validate_ai_suggest_proposer(ai_suggest.get("proposer"))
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
        loudness_target_i=target_i,
        loudness_target_tp=target_tp,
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
        ai_suggest_proposer=ai_suggest_proposer,
        ai_suggest_timeout_s=ai_suggest_timeout_s,
        ai_suggest_reviewers=validated_reviewers,
        autopilot=autopilot,
        splice=splice,
        loudness=loudness,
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
            loudness_target_i=voice_target_i,
            loudness_target_tp=voice_target_tp,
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
