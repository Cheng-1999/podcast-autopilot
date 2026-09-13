"""Episode `run` orchestration: probe -> clean -> plan-pauses -> transcribe ->
plan-fillers -> plan-repeats -> autopilot -> audit -> apply per part, then assemble.

Each stage's outputs are cached under a per-part `stage_cache.json`, keyed on
(source sha256, profile sha256, stage version) as described in the README.
"source" here means the actual file(s) a stage reads (e.g. plan.json + the
cleaned audio for `audit`/`apply`), so editing plan.json by hand -- the
Streamlit "apply again" flow -- invalidates only audit/apply/assemble and
leaves the expensive clean/transcribe stages cached.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import apply as apply_mod
from . import assemble as assemble_mod
from . import autopilot as autopilot_mod
from . import audit as audit_mod
from . import plan as plan_mod
from . import probe as probe_mod
from . import receipts as receipts_mod
from . import redundancy as redundancy_mod
from . import transcribe as transcribe_mod
from . import voice_chain as voice_chain_mod
from .config import AppConfig, AutopilotConfig
from .ffmpeg import measure_loudness, run_ffmpeg
from .pauses import build_pause_plan

STAGE_ORDER = ["probe", "clean", "plan-pauses", "transcribe", "plan-fillers", "plan-repeats", "autopilot", "audit", "apply"]
ALL_STAGES = STAGE_ORDER + ["assemble"]

# Bump a stage's version to force every run to treat existing cache entries
# for that stage as stale, even though (source sha256, profile sha256) is
# unchanged (e.g. after fixing a bug in that stage's logic).
STAGE_VERSIONS: dict[str, int] = {
    "probe": 1,
    "clean": 1,
    # v2: silence threshold is relative to integrated loudness (pauses.noise
    # "0LU"); v1 plans made on cleaned audio with the absolute -35dB found nothing.
    "plan-pauses": 2,
    "transcribe": 1,
    # v2: energy-onset snapping + pre/post-roll padding to capture word start.
    "plan-fillers": 2,
    "plan-repeats": 1,
    "autopilot": 1,
    "audit": 1,
    "apply": 1,
    "assemble": 1,
}


class RunError(RuntimeError):
    pass


class CancelledError(RunError):
    pass


# One event per stage transition: {"stage", "part" (None for the episode-level
# "assemble" stage), "event" ("started"|"finished"|"cached"|"skipped"), "elapsed"}.
# A stage may also emit any number of "progress" events between its own
# "started" and "finished" to report sub-progress mid-stage, adding an
# optional "progress" (0..1 fraction), "current", and "total" -- see
# JobEvent's docstring in server/jobs.py for the full contract.
ProgressFn = Callable[[dict], None]


def _emit(
    progress_fn: Optional[ProgressFn],
    stage: str,
    part: Optional[str],
    event: str,
    elapsed: float = 0.0,
    *,
    progress: Optional[float] = None,
    current: Optional[int] = None,
    total: Optional[int] = None,
) -> None:
    if progress_fn is None:
        return
    payload: dict = {"stage": stage, "part": part, "event": event, "elapsed": elapsed}
    if progress is not None:
        payload["progress"] = progress
    if current is not None:
        payload["current"] = current
    if total is not None:
        payload["total"] = total
    progress_fn(payload)


def _check_cancel(should_cancel: Optional[Callable[[], bool]]) -> None:
    if should_cancel is not None and should_cancel():
        raise CancelledError("run cancelled")


@dataclass
class StageOutcome:
    name: str
    status: str  # "ran" | "cached" | "skipped" | "planned"
    elapsed_s: float = 0.0
    detail: dict = field(default_factory=dict)


@dataclass
class PartReport:
    stem: str
    source: Path
    part_dir: Path
    clean_wav: Path | None = None
    edited_wav: Path | None = None
    plan_path: Path | None = None
    transcript_path: Path | None = None
    probe_before: dict | None = None
    loudness_after_clean: dict | None = None
    stages: list[StageOutcome] = field(default_factory=list)
    seconds_removed: float = 0.0
    disabled_filler_proposals: list[dict] = field(default_factory=list)
    # Splice engine report for this part's render, read back from receipt.json
    # so a cached apply stage still reports the joins it produced.
    joins: list[dict] = field(default_factory=list)


@dataclass
class RunReport:
    episode_yaml: Path
    profile: str
    profile_config_path: Path | None
    episode_root: Path
    model_size: str = "small"
    out_dir: Path = Path("out")
    skip: list[str] = field(default_factory=list)
    parts: list[PartReport] = field(default_factory=list)
    assemble_stage: StageOutcome | None = None
    assemble_result: dict | None = None
    # One entry per episode produced (Part E2). A manifest without splits
    # produces exactly one, so every reader has the same shape either way.
    episodes: list[dict] = field(default_factory=list)
    dry_run: bool = False


def _hash_files(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(audit_mod.sha256_of_file(Path(p)).encode("utf-8"))
    return h.hexdigest()


def _assemble_cache_key(episode_yaml: Path, edited_parts: list[Path], split_parts: list) -> str:
    """(manifest + edited parts + every split) -- see `splits_fingerprint`."""
    base = _hash_files(episode_yaml, *edited_parts)
    fingerprint = splits_fingerprint(split_parts)
    if not any(part.splits for part in split_parts):
        # A project with no splits keys exactly as it did before Part E2, so
        # upgrading does not invalidate every export already on disk.
        return base
    return hashlib.sha256(f"{base}|splits={fingerprint}".encode("utf-8")).hexdigest()


def _apply_cache_key(plan_path: Path, clean_wav: Path) -> str:
    """(plan *without its splits* + cleaned audio) -- the apply stage's real inputs.

    `apply` never reads `splits`; the edited render is byte-identical with and
    without them (`test_the_edited_render_is_byte_identical_with_and_without_splits`).
    But splits live in plan.json, so hashing the file made moving a boundary
    re-render the whole part -- minutes of ffmpeg for an output that cannot
    change. Projecting `splits` out is the same trick `plan_document` performs
    when it omits an empty list.

    A plan with no splits keys exactly as it did before Part E2, so upgrading
    does not invalidate a single rendered part on disk; adding the *first*
    split costs one re-render, and every move after that is free.
    """
    plan_path = Path(plan_path)
    try:
        document = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        document = None
    if not isinstance(document, dict) or not document.get("splits"):
        return _hash_files(plan_path, clean_wav)
    document.pop("splits", None)
    projected = hashlib.sha256(
        json.dumps(document, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    h = hashlib.sha256()
    h.update(projected.encode("utf-8"))
    h.update(audit_mod.sha256_of_file(Path(clean_wav)).encode("utf-8"))
    return h.hexdigest()


def _profile_sha256(config_path: Path | None) -> str:
    if config_path is not None and Path(config_path).is_file():
        return hashlib.sha256(Path(config_path).read_bytes()).hexdigest()
    return hashlib.sha256(b"podcast-autopilot-default-profile").hexdigest()


def _load_cache(cache_path: Path) -> dict:
    if not cache_path.is_file():
        return {}
    try:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cache(cache_path: Path, cache: dict) -> None:
    cache_path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _cache_hit(cache: dict, stage: str, cache_key: str, profile_sha: str, outputs: list[Path]) -> bool:
    record = cache.get(stage)
    if not record:
        return False
    if (
        record.get("cache_key") != cache_key
        or record.get("profile_sha256") != profile_sha
        or record.get("version") != STAGE_VERSIONS[stage]
    ):
        return False
    return all(Path(p).is_file() for p in outputs)


def _record(cache: dict, stage: str, cache_key: str, profile_sha: str, extra: dict | None = None) -> None:
    cache[stage] = {
        "cache_key": cache_key,
        "profile_sha256": profile_sha,
        "version": STAGE_VERSIONS[stage],
        **(extra or {}),
    }


def _transcribe_cache_key(clean_wav: Path, model_size: str) -> str:
    return hashlib.sha256(f"{_hash_files(clean_wav)}|model={model_size}".encode("utf-8")).hexdigest()


def _loudness_after_clean(clean_receipt: Path, clean_wav: Path, config: AppConfig, measure: bool) -> dict | None:
    """Post-clean loudness in probe format ({input_i, input_tp}); the clean
    receipt already holds the verification pass, so fall back to a fresh
    measurement only when the receipt is unavailable (e.g. --skip clean)."""
    if clean_receipt.is_file():
        try:
            verification = json.loads(clean_receipt.read_text(encoding="utf-8")).get("verification") or {}
            lufs, tp = verification.get("lufs"), verification.get("true_peak_dbtp")
            if lufs is not None and tp is not None:
                return {"input_i": float(lufs), "input_tp": float(tp), "source": "clean_receipt"}
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            pass
    if measure and clean_wav.is_file():
        measured = measure_loudness(clean_wav, config)
        return {
            "input_i": float(measured.get("input_i", "nan")),
            "input_tp": float(measured.get("input_tp", "nan")),
            "source": "measured",
        }
    return None


def run_part(
    source: Path,
    parts_dir: Path,
    config: AppConfig,
    profile_sha: str,
    model_size: str,
    skip: set[str],
    force: bool,
    dry_run: bool,
    progress: Optional[ProgressFn] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    profile_name: str = "default",
) -> PartReport:
    source = Path(source)
    part_dir = Path(parts_dir) / source.stem
    part_dir.mkdir(parents=True, exist_ok=True)
    cache_path = part_dir / "stage_cache.json"
    cache = {} if force else _load_cache(cache_path)

    report = PartReport(stem=source.stem, source=source, part_dir=part_dir)

    if not source.is_file():
        raise RunError(f"part not found: {source}")

    # --- probe ---
    stage = "probe"
    _check_cancel(should_cancel)
    source_sha = audit_mod.sha256_of_file(source)
    if _cache_hit(cache, stage, source_sha, profile_sha, []) and isinstance(cache[stage].get("probe"), dict):
        report.probe_before = cache[stage]["probe"]
        report.stages.append(StageOutcome(stage, "cached"))
        _emit(progress, stage, report.stem, "cached")
    elif dry_run:
        report.stages.append(StageOutcome(stage, "planned"))
    else:
        _emit(progress, stage, report.stem, "started")
        t0 = time.monotonic()
        report.probe_before = probe_mod.probe_audio(source, config)
        _record(cache, stage, source_sha, profile_sha, {"probe": report.probe_before})
        _save_cache(cache_path, cache)
        elapsed = time.monotonic() - t0
        report.stages.append(StageOutcome(stage, "ran", elapsed))
        _emit(progress, stage, report.stem, "finished", elapsed)

    # --- clean ---
    stage = "clean"
    _check_cancel(should_cancel)
    clean_wav = part_dir / f"{source.stem}.clean.wav"
    clean_receipt = part_dir / "clean_receipt.json"
    report.clean_wav = clean_wav
    if stage in skip:
        if not clean_wav.is_file():
            raise RunError(f"--skip clean requested but {clean_wav} does not exist yet")
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        key = source_sha
        if dry_run:
            status = "cached" if _cache_hit(cache, stage, key, profile_sha, [clean_wav, clean_receipt]) else "planned"
            report.stages.append(StageOutcome(stage, status))
        elif _cache_hit(cache, stage, key, profile_sha, [clean_wav, clean_receipt]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()
            prior_path = part_dir / "plan.json"
            if prior_path.is_file() and any(item.kind == "protect" and item.enabled for item in plan_mod.load_plan(prior_path).items):
                raise RunError("Clean audio has protected regions; use reapply or explicitly review/disable protections before reprocessing")
            out_wav, out_receipt = voice_chain_mod.clean_audio(source, parts_dir, config)
            if out_receipt != clean_receipt:
                shutil.move(str(out_receipt), str(clean_receipt))
            _record(cache, stage, key, profile_sha)
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed))
            _emit(progress, stage, report.stem, "finished", elapsed)

    report.loudness_after_clean = _loudness_after_clean(clean_receipt, clean_wav, config, measure=not dry_run)

    if dry_run and not clean_wav.is_file():
        # Nothing downstream can be previewed without the cleaned audio.
        for name in ("plan-pauses", "transcribe", "plan-fillers", "plan-repeats", "autopilot", "audit", "apply"):
            report.stages.append(StageOutcome(name, "planned"))
        return report

    # --- plan-pauses ---
    stage = "plan-pauses"
    _check_cancel(should_cancel)
    plan_path = part_dir / "plan.json"
    report.plan_path = plan_path
    pauses_reran = False
    # Set by any stage that rewrites plan.json's proposals; autopilot must
    # re-tier after them even when its own (audio, transcript) key is unchanged.
    proposals_reran = False
    if stage in skip:
        if not plan_path.is_file():
            raise RunError(f"--skip plan-pauses requested but {plan_path} does not exist yet")
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        key = _hash_files(clean_wav) if clean_wav.is_file() else "missing"
        if dry_run:
            status = "cached" if clean_wav.is_file() and _cache_hit(cache, stage, key, profile_sha, [plan_path]) else "planned"
            report.stages.append(StageOutcome(stage, status))
            # A preview that ignores the rerun cascade reports "cached" for
            # stages the real run would rerun; carry the same flags the live
            # branches set so --dry-run predicts the same statuses.
            pauses_reran = pauses_reran or status == "planned"
            proposals_reran = proposals_reran or status == "planned"
        elif _cache_hit(cache, stage, key, profile_sha, [plan_path]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()
            known_lufs = report.loudness_after_clean.get("input_i") if report.loudness_after_clean else None
            pause_plan = build_pause_plan(clean_wav, config, integrated_lufs=known_lufs)
            if plan_path.is_file():
                from .protection import carry_protections
                pause_plan = carry_protections(plan_mod.load_plan(plan_path), pause_plan)
            plan_mod.save_plan(pause_plan, plan_path)
            _record(cache, stage, key, profile_sha)
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed))
            _emit(progress, stage, report.stem, "finished", elapsed)
            pauses_reran = True
            proposals_reran = True

    # --- transcribe ---
    stage = "transcribe"
    _check_cancel(should_cancel)
    transcript_path = part_dir / "transcript.json"
    report.transcript_path = transcript_path
    if stage in skip:
        if not transcript_path.is_file():
            raise RunError(f"--skip transcribe requested but {transcript_path} does not exist yet")
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        # The transcript depends on the model as much as on the audio, so
        # `--model medium` after a `--model small` run must not reuse it.
        key = _transcribe_cache_key(clean_wav, model_size) if clean_wav.is_file() else "missing"
        if dry_run:
            status = "cached" if clean_wav.is_file() and _cache_hit(cache, stage, key, profile_sha, [transcript_path]) else "planned"
            report.stages.append(StageOutcome(stage, status))
        elif _cache_hit(cache, stage, key, profile_sha, [transcript_path]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()

            def on_transcribe_progress(fraction: float, current: int, total: Optional[int]) -> None:
                _emit(
                    progress,
                    stage,
                    report.stem,
                    "progress",
                    progress=fraction,
                    current=current,
                    total=total,
                )

            data = transcribe_mod.transcribe_audio(
                clean_wav,
                model_size=model_size,
                config=config,
                progress=on_transcribe_progress,
            )
            transcribe_mod.save_transcript(data, transcript_path)
            transcribe_mod.write_srt(data["segments"], part_dir / "transcript.srt")
            transcribe_mod.write_markdown(data["segments"], part_dir / "transcript.md")
            _record(cache, stage, key, profile_sha, {"language": data.get("language"), "model_size": model_size})
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed))
            _emit(progress, stage, report.stem, "finished", elapsed)

    # --- plan-fillers ---
    stage = "plan-fillers"
    _check_cancel(should_cancel)
    if stage in skip:
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        key = _hash_files(clean_wav, transcript_path) if clean_wav.is_file() and transcript_path.is_file() else "missing"
        # plan-fillers merges into plan.json, so its key cannot include that
        # file; instead it must rerun whenever plan-pauses just rewrote it
        # (a fresh pause-only plan holds none of the earlier proposals).
        if dry_run:
            status = ("cached" if not pauses_reran and clean_wav.is_file() and transcript_path.is_file()
                      and _cache_hit(cache, stage, key, profile_sha, [plan_path]) else "planned")
            report.stages.append(StageOutcome(stage, status))
            proposals_reran = proposals_reran or status == "planned"
        elif not pauses_reran and _cache_hit(cache, stage, key, profile_sha, [plan_path]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()
            transcript_data = transcribe_mod.load_transcript(transcript_path)
            words = transcribe_mod.words_from_transcript(transcript_data)
            candidates = transcribe_mod.detect_fillers(
                words,
                filler_words=config.filler_words,
                pause_threshold_s=config.filler_pause_threshold_s,
                min_probability=config.filler_min_probability,
                pre_roll_s=config.filler_pre_roll_s,
                post_roll_s=config.filler_post_roll_s,
                audio_path=clean_wav,
            )
            edit_plan = plan_mod.load_plan(plan_path)
            keep_spans = audit_mod._effective_keep_spans(edit_plan)
            valid_candidates = [
                c for c in candidates
                if any(ks <= c["start"] and c["end"] <= ke for ks, ke in keep_spans)
            ]
            edit_plan.items = transcribe_mod.merge_filler_items(edit_plan.items, valid_candidates)
            result = audit_mod.audit_plan(edit_plan, clean_wav)
            if not result.ok:
                raise RunError(f"plan-fillers produced an invalid plan for {source}: {'; '.join(result.errors)}")
            plan_mod.save_plan(edit_plan, plan_path)
            proposals_reran = True
            _record(cache, stage, key, profile_sha, {"candidates": len(valid_candidates)})
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed))
            _emit(progress, stage, report.stem, "finished", elapsed)

    # --- plan-repeats ---
    stage = "plan-repeats"
    _check_cancel(should_cancel)
    if stage in skip:
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        key = _hash_files(clean_wav, transcript_path) if clean_wav.is_file() and transcript_path.is_file() else "missing"
        # plan-repeats merges into plan.json, so its key cannot include that
        # file; instead it must rerun whenever plan-pauses just rewrote it
        # (a fresh pause-only plan holds none of the earlier proposals).
        if dry_run:
            status = ("cached" if not pauses_reran and clean_wav.is_file() and transcript_path.is_file()
                      and _cache_hit(cache, stage, key, profile_sha, [plan_path]) else "planned")
            report.stages.append(StageOutcome(stage, status))
            proposals_reran = proposals_reran or status == "planned"
        elif not pauses_reran and _cache_hit(cache, stage, key, profile_sha, [plan_path]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()
            transcript_data = transcribe_mod.load_transcript(transcript_path)
            segments = transcribe_mod.segments_from_transcript(transcript_data)
            candidates = redundancy_mod.detect_repeats(
                segments,
                min_similarity=config.repeat_min_similarity,
                window_s=config.repeat_window_s,
                min_chars=config.repeat_min_chars,
            )
            edit_plan = plan_mod.load_plan(plan_path)
            keep_spans = audit_mod._effective_keep_spans(edit_plan)
            valid_candidates = [
                c for c in candidates
                if any(ks <= c["start"] and c["end"] <= ke for ks, ke in keep_spans)
            ]
            edit_plan.items = redundancy_mod.merge_repeat_items(edit_plan.items, valid_candidates)
            result = audit_mod.audit_plan(edit_plan, clean_wav)
            if not result.ok:
                raise RunError(f"plan-repeats produced an invalid plan for {source}: {'; '.join(result.errors)}")
            plan_mod.save_plan(edit_plan, plan_path)
            proposals_reran = True
            _record(cache, stage, key, profile_sha, {"candidates": len(valid_candidates)})
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed))
            _emit(progress, stage, report.stem, "finished", elapsed)

    # --- autopilot ---
    stage = "autopilot"
    _check_cancel(should_cancel)
    policy = getattr(config, "autopilot", None) or AutopilotConfig()
    autopilot_record = part_dir / autopilot_mod.RECORD_NAME
    if stage in skip or policy.mode == "off":
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        key = _hash_files(clean_wav, transcript_path) if clean_wav.is_file() and transcript_path.is_file() else "missing"
        # Review generations and profile selection are inputs too; otherwise
        # a cached run ignores newly requested AI proposals indefinitely.
        archive_digest = "missing"
        if clean_wav.is_file() and transcript_path.is_file() and plan_path.is_file():
            try:
                current_plan = plan_mod.load_plan(plan_path)
            except Exception:  # noqa: BLE001 - a plan this stage cannot read is a cache miss, not a crash
                # --dry-run only reports; an unreadable plan.json must not turn
                # it into an exception, and a real run rediscovers the problem
                # when it loads the plan for the work itself.
                archive_digest = "unreadable"
            else:
                archive = autopilot_mod.suggestion_archive_path(part_dir, profile_name, current_plan.source.sha256)
                if archive.is_file():
                    archive_digest = _hash_files(archive)
        key = hashlib.sha256(f"{key}:{profile_name}:{archive_digest}".encode()).hexdigest()
        # Like plan-fillers/plan-repeats, autopilot reads their output
        # out of plan.json, so plan.json cannot be part of its own cache key;
        # `proposals_reran` covers the case where they just rewrote it.
        if dry_run:
            status = ("cached" if not proposals_reran and clean_wav.is_file() and transcript_path.is_file()
                      and _cache_hit(cache, stage, key, profile_sha, [plan_path, autopilot_record]) else "planned")
            report.stages.append(StageOutcome(stage, status))
        elif not proposals_reran and _cache_hit(cache, stage, key, profile_sha, [plan_path, autopilot_record]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()
            edit_plan = plan_mod.load_plan(plan_path)
            # The pipeline never invokes an AI CLI: only suggestions a human
            # already requested (and the reviewers already voted on) are reused.
            suggestions = autopilot_mod.load_archived_suggestions(part_dir, profile_name, edit_plan.source.sha256)
            # Proposals the human skipped in the editor queue stay skipped:
            # without this a plan-fillers rerun would re-enable them.
            declined = set(autopilot_mod.record_declined(autopilot_mod.read_record(part_dir)))
            try:
                result = autopilot_mod.run_autopilot(edit_plan, clean_wav, config, suggestions, declined=declined,
                                                     transcript=part_transcript(part_dir))
            except autopilot_mod.AutopilotError as exc:
                raise RunError(f"autopilot produced an invalid plan for {source}: {exc}") from exc
            plan_mod.save_plan(result.plan, plan_path)
            autopilot_mod.write_record(part_dir, result.record)
            _record(cache, stage, key, profile_sha, {"summary": result.record["summary"]})
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed, {"summary": result.record["summary"]}))
            _emit(progress, stage, report.stem, "finished", elapsed)

    # --- audit ---
    stage = "audit"
    _check_cancel(should_cancel)
    key = _hash_files(plan_path, clean_wav)
    if dry_run:
        status = "cached" if _cache_hit(cache, stage, key, profile_sha, []) else "planned"
        report.stages.append(StageOutcome(stage, status))
    elif _cache_hit(cache, stage, key, profile_sha, []):
        cached_extra = cache[stage]
        report.seconds_removed = cached_extra["seconds_removed"]
        report.disabled_filler_proposals = cached_extra["disabled_filler_proposals"]
        report.stages.append(StageOutcome(stage, "cached"))
        _emit(progress, stage, report.stem, "cached")
    else:
        _emit(progress, stage, report.stem, "started")
        t0 = time.monotonic()
        loaded_plan = plan_mod.load_plan(plan_path)
        audit_result = audit_mod.audit_plan(loaded_plan, clean_wav)
        if not audit_result.ok:
            raise RunError(f"audit failed for {source}: {'; '.join(audit_result.errors)}")
        report.seconds_removed = audit_result.total_cut_duration
        report.disabled_filler_proposals = [
            {"id": it.id, "start": it.start, "end": it.end, "reason": it.reason}
            for it in loaded_plan.items
            if it.kind == "filler" and not it.enabled
        ]
        _record(cache, stage, key, profile_sha, {
            "seconds_removed": report.seconds_removed,
            "disabled_filler_proposals": report.disabled_filler_proposals,
        })
        _save_cache(cache_path, cache)
        elapsed = time.monotonic() - t0
        report.stages.append(StageOutcome(stage, "ran", elapsed))
        _emit(progress, stage, report.stem, "finished", elapsed)

    # --- apply ---
    stage = "apply"
    _check_cancel(should_cancel)
    edited_wav = part_dir / f"{source.stem}.edited.wav"
    receipt_path = part_dir / "receipt.json"
    report.edited_wav = edited_wav
    if stage in skip:
        if not edited_wav.is_file():
            raise RunError(f"--skip apply requested but {edited_wav} does not exist yet")
        report.stages.append(StageOutcome(stage, "skipped"))
        _emit(progress, stage, report.stem, "skipped")
    else:
        key = _apply_cache_key(plan_path, clean_wav)
        if dry_run:
            status = "cached" if _cache_hit(cache, stage, key, profile_sha, [edited_wav, receipt_path]) else "planned"
            report.stages.append(StageOutcome(stage, status))
        elif _cache_hit(cache, stage, key, profile_sha, [edited_wav, receipt_path]):
            report.stages.append(StageOutcome(stage, "cached"))
            _emit(progress, stage, report.stem, "cached")
        else:
            _emit(progress, stage, report.stem, "started")
            t0 = time.monotonic()
            loaded_plan = plan_mod.load_plan(plan_path)
            render_part_export(
                part_dir, loaded_plan, clean_wav, config,
                plan_path=plan_path,
                should_cancel=should_cancel,
            )
            _record(cache, stage, key, profile_sha)
            _save_cache(cache_path, cache)
            elapsed = time.monotonic() - t0
            report.stages.append(StageOutcome(stage, "ran", elapsed))
            _emit(progress, stage, report.stem, "finished", elapsed)

    report.joins = _receipt_joins(receipt_path)
    return report


def part_transcript(part_dir: Path) -> dict | None:
    """The part's transcript, or None when there is not a readable one.

    The splice word guard is an optimisation of the silence detector, not a
    precondition: an unreadable transcript degrades the splice to
    detector-only, it never fails the render.
    """
    transcript_file = Path(part_dir) / "transcript.json"
    if not transcript_file.is_file():
        return None
    try:
        return transcribe_mod.load_transcript(transcript_file)
    except (OSError, ValueError):
        return None


def render_part_export(
    part_dir: Path,
    plan: plan_mod.EditPlan,
    clean_wav: Path,
    config: AppConfig,
    *,
    plan_path: Path | None = None,
    plan_sha256: str | None = None,
    progress: Optional[Callable[[float], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> tuple[Path, list]:
    """Render one part's export and write its receipt. Returns (wav, joins).

    The single implementation of "what the `apply` stage does", called both by
    `run_part` above and by the dashboard's async export job, so the file the
    editor's `Export part` button produces is the same file -- and the same
    receipt -- a pipeline run would produce. Everything about caching and
    reporting stays with the caller; this function only renders.

    The render lands on a scratch path under `<part>/<stem>/` and is only moved
    onto `<part>.edited.wav` once it is complete, so a cancelled or failed
    export leaves the previous good export -- the one `receipt.json` still
    describes -- untouched. The partial and its directory are removed here,
    where the path is known; a caller must never guess at it.
    """
    part_dir = Path(part_dir)
    clean_wav = Path(clean_wav)
    plan_path = Path(plan_path) if plan_path is not None else part_dir / "plan.json"
    edited_wav = part_dir / f"{clean_wav.stem.removesuffix('.clean')}.edited.wav"
    pending = part_dir / clean_wav.stem / f"{clean_wav.stem}.edited.wav"
    segments: list[dict] = []
    try:
        nested_output, joins = apply_mod.apply_plan_with_joins(
            plan, clean_wav, part_dir, config,
            transcript=part_transcript(part_dir),
            progress=progress,
            should_cancel=should_cancel,
            out_path=pending,
            on_segments=segments.extend,
        )
    except BaseException:
        pending.unlink(missing_ok=True)
        if pending.parent != part_dir:
            shutil.rmtree(pending.parent, ignore_errors=True)
        raise
    if nested_output != edited_wav:
        shutil.move(str(nested_output), str(edited_wav))
        shutil.rmtree(nested_output.parent, ignore_errors=True)
    receipts_mod.write_receipt(
        plan, clean_wav, plan_path, edited_wav, part_dir, config,
        joins=joins if joins else None,
        plan_sha256=plan_sha256,
        segments=segments or None,
    )
    return edited_wav, joins


def _receipt_joins(receipt_path: Path) -> list[dict]:
    """The joins recorded by the last render of this part, or none."""
    try:
        if not receipt_path.is_file() or receipt_path.stat().st_size > 8_000_000:
            return []
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    joins = data.get("joins") if isinstance(data, dict) else None
    return [entry for entry in joins if isinstance(entry, dict)] if isinstance(joins, list) else []


# --- episode splitting (Part E2) ---------------------------------------------
#
# The recording is edited once and rendered once: `apply` still produces one
# `<part>.edited.wav` per part, byte-identical whether or not the plan carries
# splits. Splitting happens at assemble time, by cutting those already-rendered
# WAVs at the output offsets a split's source time maps to (the receipt's
# segment map) and assembling each piece as its own episode.
#
# Fade at each end of an episode cut, so a boundary landing mid-waveform does
# not start or stop the file with a step.
SPLIT_EDGE_FADE_S = 0.005


@dataclass
class PartSplits:
    """One part's contribution to the episode timeline."""

    stem: str
    edited_wav: Path
    segments: list[dict] = field(default_factory=list)
    splits: list[plan_mod.SplitPoint] = field(default_factory=list)
    edited_duration: float = 0.0


@dataclass
class EpisodePiece:
    """A slice of one part's edited WAV that belongs to one episode."""

    part_index: int
    edited_wav: Path
    output_start: float
    output_end: float


@dataclass
class EpisodeRange:
    episode: int
    title: str
    programme_start: float
    programme_end: float
    pieces: list[EpisodePiece] = field(default_factory=list)
    # The same boundary expressed on the timeline the *manifest's chapters* are
    # written against: the finished single-episode export, i.e. intro + parts +
    # ROOM_TONE_GAP_S between them. `programme_*` is the edited parts laid end
    # to end with neither, so the two differ by the intro length plus 0.5 s per
    # preceding part boundary -- exactly the window in which a chapter would
    # otherwise be filed under the wrong episode. See `episode_ranges`.
    chapter_start: float = 0.0
    chapter_end: float = 0.0
    # How far into *this* episode's own export its first sample of programme
    # sits: the episode gets the same intro, so a chapter at the very start of
    # the range lands here, not at 0.
    chapter_lead_in: float = 0.0

    @property
    def duration(self) -> float:
        return max(0.0, self.programme_end - self.programme_start)


def receipt_segments(receipt_path: Path) -> list[dict]:
    """The source->output segment map recorded by this part's last render."""
    receipt_path = Path(receipt_path)
    try:
        if not receipt_path.is_file() or receipt_path.stat().st_size > 64_000_000:
            return []
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    keys = ("source_start", "source_end", "output_start", "output_end")
    return [row for row in rows
            if isinstance(row, dict) and all(isinstance(row.get(key), (int, float)) for key in keys)]


def read_part_splits(part_dir: Path, edited_wav: Path, config: AppConfig | None = None) -> PartSplits:
    """Everything episode splitting needs to know about one rendered part."""
    part_dir = Path(part_dir)
    edited_wav = Path(edited_wav)
    segments = receipt_segments(part_dir / "receipt.json")
    splits: list[plan_mod.SplitPoint] = []
    plan_path = part_dir / "plan.json"
    if plan_path.is_file():
        try:
            splits = list(plan_mod.load_plan(plan_path).splits)
        except (OSError, ValueError):
            splits = []
    if segments:
        duration = float(segments[-1]["output_end"])
    elif edited_wav.is_file():
        # A part rendered before the segment map existed, or restored from a
        # backup: the file itself still knows how long it is. A file ffprobe
        # cannot read is reported as zero-length rather than failing the
        # assemble stage -- a part whose duration is unknown simply cannot
        # carry an episode boundary.
        try:
            duration = float(probe_mod.probe_audio_format(edited_wav, config)["duration"])
        except Exception:  # noqa: BLE001 - any probe failure means "unknown length"
            duration = 0.0
    else:
        duration = 0.0
    return PartSplits(stem=edited_wav.stem, edited_wav=edited_wav, segments=segments,
                      splits=sorted(splits, key=lambda sp: sp.at), edited_duration=duration)


def episode_ranges(manifest: assemble_mod.EpisodeManifest, parts: list[PartSplits],
                   lead_in: float = 0.0) -> list[EpisodeRange]:
    """Turn per-part splits into episode ranges over the joined edited timeline.

    The "programme timeline" is the edited parts laid end to end. Splits are
    per part and applied in part order, so a split in part 2 starts a new
    episode after part 1's content -- all of that arithmetic is here, and only
    here, so the multi-part case is one tested function rather than an inline sum.

    The manifest's *chapters*, though, are written against the finished export:
    `intro + parts + ROOM_TONE_GAP_S between parts + outro` (assemble.py's
    `_crossfade_join` butt-joins with `o=0` precisely so that identity holds).
    Comparing a chapter time straight against `programme_start` would therefore
    misfile every chapter in the first `lead_in` seconds of an episode -- it
    would be handed to the *next* episode and land inside that episode's intro.
    So each range also carries `chapter_start`/`chapter_end` on the chapter
    timeline; pass `lead_in` = the intro's duration (0 when the manifest has
    none). Episode numbers and programme ranges do not depend on it, so a
    caller that only wants the numbering can leave it at 0.
    """
    boundaries: list[tuple[float, int | None, str]] = [(0.0, manifest.episode, manifest.title)]
    offset = 0.0
    for part in parts:
        # No segment map, no source->edited mapping. Taking `at` literally was
        # wrong by the whole removed duration on any real edit, so the part's
        # boundaries are ignored here (deliverables must still answer) and
        # `missing_segment_map_errors` refuses the render outright.
        for split in (sorted(part.splits, key=lambda sp: sp.at) if part.segments else []):
            local = apply_mod.output_time_for_source(part.segments, float(split.at))
            boundaries.append((offset + min(local, part.edited_duration), split.episode, split.title))
        offset += part.edited_duration
    total = offset

    ranges: list[EpisodeRange] = []
    previous_number = manifest.episode
    for index, (start, number, title) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else total
        resolved = number if number is not None else previous_number + 1
        previous_number = resolved
        ranges.append(EpisodeRange(episode=resolved, title=title or manifest.title,
                                   programme_start=start, programme_end=end))

    # Programme time -> chapter time. `boundary < programme` is strict so a
    # split sitting exactly on a part boundary starts the next part rather than
    # the 0.5 s of room tone before it, and so range i's end and range i+1's
    # start (the same programme value) always agree.
    part_boundaries: list[float] = []
    running = 0.0
    for part in parts[:-1]:
        running += part.edited_duration
        part_boundaries.append(running)

    def chapter_time(programme: float) -> float:
        gaps = sum(1 for boundary in part_boundaries if boundary < programme - 1e-9)
        return lead_in + programme + assemble_mod.ROOM_TONE_GAP_S * gaps

    for index, episode in enumerate(ranges):
        # The first episode is a byte-for-byte prefix of the unsplit export --
        # same intro, same start -- so its chapters keep their original times
        # and a chapter inside the intro still belongs to it. The last episode
        # runs to the end, outro included, so nothing falls off the back.
        episode.chapter_start = 0.0 if index == 0 else chapter_time(episode.programme_start)
        episode.chapter_end = math.inf if index + 1 == len(ranges) else chapter_time(episode.programme_end)
        episode.chapter_lead_in = 0.0 if index == 0 else lead_in

    offset = 0.0
    for part_index, part in enumerate(parts):
        part_start, part_end = offset, offset + part.edited_duration
        for episode in ranges:
            start = max(episode.programme_start, part_start)
            end = min(episode.programme_end, part_end)
            if end - start > 1e-6:
                episode.pieces.append(EpisodePiece(
                    part_index=part_index, edited_wav=part.edited_wav,
                    output_start=start - part_start, output_end=end - part_start,
                ))
        offset = part_end
    return ranges


def missing_segment_map_errors(parts: list[PartSplits]) -> list[str]:
    """Parts that carry a split but whose last render recorded no segment map.

    A split is a *source* time and an episode is cut out of the *edited* WAV,
    so without the map there is no honest way to place the boundary -- it is
    off by the whole removed duration. Reachable only when a part's receipt
    predates Part E2 and its `apply` stage was served from the cache, so the
    fix is to re-render that part.
    """
    return [
        f"part {part.stem} carries {len(part.splits)} split(s) but its receipt has no segment map; "
        f"re-run the part's apply stage (--force) before assembling episodes"
        for part in parts if part.splits and not part.segments
    ]


def episode_number_errors(ranges: list[EpisodeRange]) -> list[str]:
    """Every episode number two ranges both claim.

    Every episode is written to `out/<ep>/ep<NN>/ep<NN>.mp3`, so two ranges
    sharing a number means the second render silently overwrites the first,
    `RUN_REPORT.md` points two rows at one file and the next run's cache check
    sees that file twice and calls it a hit. `audit.split_errors` refuses the
    collisions it can see inside one plan; this is the cross-part backstop that
    also knows the manifest's own number, and it runs before any ffmpeg does.
    """
    errors: list[str] = []
    owner: dict[int, EpisodeRange] = {}
    for episode in ranges:
        previous = owner.get(episode.episode)
        if previous is not None:
            errors.append(
                f"episode number {episode.episode} is claimed twice "
                f"({previous.title!r} and {episode.title!r}); both would be written to "
                f"ep{episode.episode:02d}/ep{episode.episode:02d}.mp3"
            )
            continue
        owner[episode.episode] = episode
    return errors


def manifest_lead_in(manifest: assemble_mod.EpisodeManifest, base_dir: Path, config: AppConfig) -> float:
    """The intro's duration, i.e. how far into the export the programme starts.

    Zero when the manifest has no intro or its length cannot be measured; the
    only cost of a wrong answer is chapter *selection* near a split, never
    audio, so an unreadable intro degrades to today's behaviour instead of
    failing the assemble stage.
    """
    if not manifest.intro:
        return 0.0
    intro_path = assemble_mod._resolve(manifest.intro, Path(base_dir))
    try:
        return float(probe_mod.probe_audio_format(intro_path, config)["duration"])
    except Exception:  # noqa: BLE001 - an unmeasurable intro is "unknown", not fatal
        return 0.0


def rebase_chapters(chapters: list, start: float, end: float, lead_in: float = 0.0) -> list:
    """The chapters inside [start, end), re-timed to an episode that begins at `start`.

    `start`/`end` are on the *chapter* timeline (`EpisodeRange.chapter_start` /
    `chapter_end`), the same timeline the manifest's own chapter times use.
    `lead_in` is how far into the new episode's export its first sample of
    programme sits -- the intro it gets, just like the original export -- so a
    chapter at the split point starts the new episode at `lead_in`, after its
    intro, and not on top of it.

    A chapter at exactly the split point belongs to the new episode, never to
    the one that just ended: the human put the boundary there because the next
    topic starts there.
    """
    rebased = []
    for chapter in chapters:
        at = assemble_mod.parse_timecode(chapter.start)
        if at < start - 1e-9 or at >= end - 1e-9:
            continue
        rebased.append(assemble_mod.ChapterEntry(
            start=f"{max(0.0, at - start) + lead_in:.3f}", title=chapter.title))
    return rebased


def _cut_episode_piece(piece: EpisodePiece, destination: Path, config: AppConfig) -> Path:
    """Sample-accurate `atrim` of one part's edited WAV, with 5 ms edge fades."""
    length = max(0.0, piece.output_end - piece.output_start)
    fade = min(SPLIT_EDGE_FADE_S, length / 2.0)
    filters = [
        f"atrim=start={piece.output_start:.6f}:end={piece.output_end:.6f}",
        "asetpts=PTS-STARTPTS",
    ]
    if fade > 0:
        filters.append(f"afade=t=in:st=0:d={fade:.4f}")
        filters.append(f"afade=t=out:st={max(0.0, length - fade):.4f}:d={fade:.4f}")
    run_ffmpeg([
        "-i", str(piece.edited_wav), "-af", ",".join(filters), "-c:a", "pcm_f32le", str(destination),
    ], config)
    return destination


def splits_fingerprint(parts: list[PartSplits]) -> str:
    """A digest of every split, for the assemble stage's cache key.

    Splits live in plan.json, which the `apply` stage hashes -- but assemble's
    key is (episode manifest + edited parts), and moving a split changes
    neither. Without this, adding a split would be served from the cache as
    the single-episode export already on disk.
    """
    payload = [
        [part.stem, [[split.id, round(float(split.at), 6), split.title, split.episode] for split in part.splits]]
        for part in parts
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def render_episode_splits(
    manifest: assemble_mod.EpisodeManifest,
    base_dir: Path,
    episode_root: Path,
    parts: list[PartSplits],
    config: AppConfig,
    manifest_record: dict | None = None,
    progress: Optional[Callable[[float], None]] = None,
) -> list[dict]:
    """Assemble one MP3 per episode: `out/<ep>/ep<NN>/ep<NN>.mp3`.

    Each episode's audio is cut out of the parts `apply` already rendered --
    those files are never re-rendered, so the edit itself is byte-identical
    with and without splits -- and then handed to `assemble_from_manifest`,
    which gives every episode the manifest's intro/outro/BGM, its own chapters
    (re-based to its own timeline), its own receipt and its own ID3 tags.
    """
    stale = missing_segment_map_errors(parts)
    if stale:
        raise RunError("; ".join(stale))
    ranges = episode_ranges(manifest, parts, manifest_lead_in(manifest, base_dir, config))
    collisions = episode_number_errors(ranges)
    if collisions:
        raise RunError("; ".join(collisions))
    results: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="podcast-autopilot-splits-") as temp:
        tempdir = Path(temp)
        for index, episode in enumerate(ranges):
            if not episode.pieces:
                raise RunError(f"episode {episode.episode} ({episode.title!r}) has no audio between "
                               f"{episode.programme_start:.3f}s and {episode.programme_end:.3f}s")
            cut_parts: list[str] = []
            for piece_index, piece in enumerate(episode.pieces):
                destination = tempdir / f"ep{episode.episode:02d}-{piece_index:02d}.wav"
                cut_parts.append(str(_cut_episode_piece(piece, destination, config)))
            episode_manifest = manifest.model_copy(update={
                "episode": episode.episode,
                "title": episode.title,
                "parts": cut_parts,
                "chapters": rebase_chapters(manifest.chapters, episode.chapter_start,
                                            episode.chapter_end, episode.chapter_lead_in),
            })

            def on_progress(fraction: float, position: int = index) -> None:
                if progress is not None:
                    progress((position + max(0.0, min(1.0, fraction))) / len(ranges))

            result = assemble_mod.assemble_from_manifest(
                episode_manifest, base_dir, episode_root, config,
                manifest_record=manifest_record,
                progress=on_progress if progress is not None else None,
            )
            results.append({
                "episode": episode.episode,
                "title": episode.title,
                "output": result["output"],
                "receipt": result["receipt"],
                "chapters_json": result["chapters_json"],
                "duration": result["duration"],
                "edited_duration": episode.duration,
                "loudness": result["loudness"],
            })
    return results


def _assemble_manifest_for(manifest: assemble_mod.EpisodeManifest, edited_parts: list[Path]) -> assemble_mod.EpisodeManifest:
    # assemble resolves relative part paths against the manifest's directory
    # (examples/ for the bundled manifest), but the edited parts live under
    # --out-dir, which is relative to the *current* directory by default
    # ("out"). Hand over absolute paths so both conventions cannot collide.
    return manifest.model_copy(update={"parts": [str(Path(p).resolve()) for p in edited_parts]})


def run_episode(
    episode_yaml: Path,
    config: AppConfig,
    profile_name: str,
    profile_config_path: Path | None,
    model_size: str,
    out_dir: Path = Path("out"),
    skip: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
    progress: Optional[ProgressFn] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> RunReport:
    episode_yaml = Path(episode_yaml)
    if not episode_yaml.is_file():
        raise RunError(f"episode manifest not found: {episode_yaml}")

    skip_set = set(skip or [])
    unknown = skip_set - set(ALL_STAGES)
    if unknown:
        raise RunError(f"unknown --skip stage(s): {sorted(unknown)}; valid stages are {ALL_STAGES}")

    manifest = assemble_mod.load_manifest(episode_yaml)
    base_dir = episode_yaml.resolve().parent
    profile_sha = _profile_sha256(profile_config_path)

    episode_root = Path(out_dir) / episode_yaml.stem
    parts_dir = episode_root / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    report = RunReport(
        episode_yaml=episode_yaml,
        profile=profile_name,
        profile_config_path=profile_config_path,
        episode_root=episode_root,
        model_size=model_size,
        out_dir=Path(out_dir),
        skip=sorted(skip_set),
        dry_run=dry_run,
    )

    edited_parts: list[Path] = []
    part_dirs: list[Path] = []
    for part in manifest.parts:
        _check_cancel(should_cancel)
        source = assemble_mod._resolve(part, base_dir)
        part_report = run_part(
            source, parts_dir, config, profile_sha, model_size, skip_set, force, dry_run,
            progress=progress, should_cancel=should_cancel, profile_name=profile_name,
        )
        report.parts.append(part_report)
        edited_parts.append(part_report.edited_wav or source)
        part_dirs.append(part_report.part_dir)

    _check_cancel(should_cancel)
    if "assemble" in skip_set:
        report.assemble_stage = StageOutcome("assemble", "skipped")
        _emit(progress, "assemble", None, "skipped")
        return report

    all_edited_ready = all(p.is_file() for p in edited_parts)
    if dry_run:
        status = "planned"
        if all_edited_ready:
            run_manifest = _assemble_manifest_for(manifest, edited_parts)
            split_parts = [read_part_splits(directory, wav, config)
                           for directory, wav in zip(part_dirs, edited_parts)]
            key = _assemble_cache_key(episode_yaml, edited_parts, split_parts)
            episode_cache_path = episode_root / "assemble_cache.json"
            episode_cache = _load_cache(episode_cache_path)
            if _cache_hit(episode_cache, "assemble", key, profile_sha, []):
                status = "cached"
        report.assemble_stage = StageOutcome("assemble", status)
        return report

    if not all_edited_ready:
        raise RunError("cannot assemble: not every part finished 'apply' (see --dry-run for a preview)")

    run_manifest = _assemble_manifest_for(manifest, edited_parts)
    split_parts = [read_part_splits(directory, wav, config)
                   for directory, wav in zip(part_dirs, edited_parts)]
    key = _assemble_cache_key(episode_yaml, edited_parts, split_parts)
    episode_cache_path = episode_root / "assemble_cache.json"
    episode_cache = {} if force else _load_cache(episode_cache_path)
    stale = missing_segment_map_errors(split_parts)
    if stale:
        raise RunError("; ".join(stale))
    ranges = episode_ranges(manifest, split_parts)
    collisions = episode_number_errors(ranges)
    if collisions:
        # Before the cache check, not after: `expected` would otherwise carry
        # the same MP3 twice and report the overwrite as a cache hit.
        raise RunError("; ".join(collisions))
    expected: list[Path] = []
    for episode in ranges:
        episode_stem = f"ep{episode.episode:02d}"
        expected.append(episode_root / episode_stem / f"{episode_stem}.mp3")
        expected.append(episode_root / episode_stem / "receipt.json")

    t0 = time.monotonic()
    if _cache_hit(episode_cache, "assemble", key, profile_sha, expected):
        report.assemble_stage = StageOutcome("assemble", "cached")
        _emit(progress, "assemble", None, "cached")
        report.episodes = []
        for episode, mp3, receipt_path in zip(ranges, expected[0::2], expected[1::2]):
            with open(receipt_path, encoding="utf-8") as fh:
                receipt = json.load(fh)
            chapters = episode_root / f"ep{episode.episode:02d}" / "chapters.json"
            report.episodes.append({
                "episode": episode.episode, "title": episode.title,
                "output": mp3, "receipt": receipt_path,
                "chapters_json": chapters if chapters.is_file() else None,
                "duration": receipt["duration"], "edited_duration": episode.duration,
                "loudness": receipt["loudness"],
            })
        report.assemble_result = {
            "output": report.episodes[0]["output"],
            "receipt": report.episodes[0]["receipt"],
            "duration": report.episodes[0]["duration"],
            "loudness": report.episodes[0]["loudness"],
            "episodes": report.episodes,
        }
    else:
        _emit(progress, "assemble", None, "started")

        def on_assemble_progress(fraction: float) -> None:
            _emit(progress, "assemble", None, "progress", progress=fraction)

        manifest_record = {"path": str(episode_yaml), "sha256": audit_mod.sha256_of_file(episode_yaml)}
        if any(part.splits for part in split_parts):
            episodes = render_episode_splits(
                manifest, base_dir, episode_root, split_parts, config,
                manifest_record=manifest_record, progress=on_assemble_progress,
            )
            report.episodes = episodes
            # `final_mp3` and the run report's single-output line keep pointing
            # at the first episode: every reader that predates splitting still
            # finds the episode the manifest's own number names.
            result = {**{key_: episodes[0][key_] for key_ in ("output", "receipt", "duration", "loudness")},
                      "episodes": episodes}
        else:
            result = assemble_mod.assemble_from_manifest(
                run_manifest, base_dir, episode_root, config,
                manifest_record=manifest_record,
                progress=on_assemble_progress,
            )
            report.episodes = [{
                "episode": manifest.episode, "title": manifest.title,
                "output": result["output"], "receipt": result["receipt"],
                "chapters_json": result.get("chapters_json"),
                "duration": result.get("duration"),
                "edited_duration": ranges[0].duration if ranges else result.get("duration"),
                "loudness": result.get("loudness"),
            }]
            # One shape either way: a caller reading `episodes` never has to
            # ask whether this project happened to carry splits.
            result = {**result, "episodes": report.episodes}
        _record(episode_cache, "assemble", key, profile_sha)
        _save_cache(episode_cache_path, episode_cache)
        elapsed = time.monotonic() - t0
        report.assemble_stage = StageOutcome("assemble", "ran", elapsed)
        report.assemble_result = result
        _emit(progress, "assemble", None, "finished", elapsed)

    return report


def reapply_command(report: RunReport) -> str:
    """A copy-pasteable command that re-renders after a human edits a part's plan.json.

    Caching means this is exactly the original command: unchanged stages
    (clean/plan-pauses/transcribe/plan-fillers/plan-repeats) are skipped
    automatically, only audit/apply/assemble re-run for the parts whose
    plan.json changed.
    """
    parts = [
        f'python -m podcast_autopilot run "{report.episode_yaml}"',
        f"--profile {report.profile}",
        f"--model {report.model_size}",
        f'--out-dir "{report.out_dir}"',
    ]
    if report.profile_config_path is not None:
        # Pin the exact profile file the run used, so the re-apply cannot
        # silently resolve to a different profiles/*.yaml.
        parts.append(f'--config "{report.profile_config_path}"')
    for stage in report.skip:
        parts.append(f"--skip {stage}")
    return " ".join(parts)


def _fmt_loudness(info: dict | None) -> str:
    if not info:
        return "n/a"
    lufs = info.get("input_i")
    tp = info.get("input_tp")
    if lufs is None or tp is None:
        return "n/a"
    return f"{lufs:.1f} LUFS / {tp:.1f} dBTP"


def _fmt_joins(joins: list[dict]) -> str:
    """`<count> joins, mean score <x>, <n> flagged` for the run report."""
    scores = [float(join["score"]) for join in joins if isinstance(join.get("score"), (int, float))]
    flagged = sum(1 for join in joins if join.get("flags"))
    mean = f"{sum(scores) / len(scores):.2f}" if scores else "n/a"
    return f"{len(joins)} spliced, mean score {mean}, {flagged} flagged"


def write_run_report(report: RunReport, path: Path) -> Path:
    lines: list[str] = []
    lines.append(f"# Run Report: {report.episode_yaml.stem}")
    lines.append("")
    lines.append(f"- Generated: {datetime_now_iso()}")
    lines.append(f"- Episode manifest: `{report.episode_yaml}`")
    profile_desc = str(report.profile_config_path) if report.profile_config_path else "built-in defaults"
    lines.append(f"- Profile: `{report.profile}` ({profile_desc})")
    if report.dry_run:
        lines.append("- Mode: **dry run** (no stages were executed; statuses below are a preview)")
    lines.append("")

    for part in report.parts:
        lines.append(f"## Part: {part.stem}")
        lines.append("")
        lines.append(f"- Source: `{part.source}`")
        lines.append(f"- Loudness before clean: {_fmt_loudness(part.probe_before)}")
        lines.append(f"- Loudness after clean: {_fmt_loudness(part.loudness_after_clean)}")
        lines.append(f"- Seconds removed (pauses + enabled fillers): {part.seconds_removed:.2f}s")
        if part.joins:
            lines.append(f"- Joins: {_fmt_joins(part.joins)}")
        if part.transcript_path:
            lines.append(f"- Transcript: `{part.transcript_path}`")
        if part.plan_path:
            lines.append(f"- Edit plan: `{part.plan_path}`")
        lines.append("")
        lines.append("| Stage | Status | Time (s) |")
        lines.append("|---|---|---|")
        for stage in part.stages:
            time_str = f"{stage.elapsed_s:.2f}" if stage.status == "ran" else "-"
            lines.append(f"| {stage.name} | {stage.status} | {time_str} |")
        lines.append("")

        if part.disabled_filler_proposals:
            lines.append(f"### Disabled filler proposals for human review ({len(part.disabled_filler_proposals)})")
            lines.append("")
            lines.append("| id | start (s) | end (s) | reason |")
            lines.append("|---|---|---|---|")
            for item in part.disabled_filler_proposals:
                lines.append(f"| {item['id']} | {item['start']:.2f} | {item['end']:.2f} | {item['reason']} |")
            lines.append("")

    lines.append("## Assembly")
    lines.append("")
    if report.assemble_stage:
        time_str = f"{report.assemble_stage.elapsed_s:.2f}s" if report.assemble_stage.status == "ran" else report.assemble_stage.status
        lines.append(f"- Status: {report.assemble_stage.status} ({time_str})")
    if report.assemble_result:
        lines.append(f"- Output: `{report.assemble_result['output']}`")
        lines.append(f"- Receipt: `{report.assemble_result['receipt']}`")
        lines.append(f"- Duration: {report.assemble_result['duration']:.1f}s")
        lines.append(f"- Loudness (final MP3): {_fmt_loudness(report.assemble_result['loudness'])}")
    if report.episodes:
        lines.append("")
        lines.append(f"### Episodes ({len(report.episodes)})")
        lines.append("")
        lines.append("| Episode | Title | Duration | MP3 |")
        lines.append("|---|---|---|---|")
        for episode in report.episodes:
            duration = episode.get("duration")
            measured = f"{float(duration):.1f}s" if isinstance(duration, (int, float)) else "n/a"
            lines.append(
                f"| {episode['episode']} | {episode['title']} | {measured} | `{episode['output']}` |"
            )
    lines.append("")

    lines.append("## Re-apply after editing plan.json")
    lines.append("")
    lines.append(
        "Enable/disable items in a part's `plan.json` (by hand, or via the Streamlit app's "
        "checkboxes), then re-run the same command below. Caching skips every stage whose "
        "input did not change, so this only re-runs `audit` / `apply` for the edited part(s) "
        "and then `assemble`:"
    )
    lines.append("")
    lines.append("```")
    lines.append(reapply_command(report))
    lines.append("```")
    lines.append("")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def datetime_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
