"""All /api routes. Every handler wraps existing pipeline modules (plan,
audit, transcribe, run) instead of re-implementing their logic; the server's
job is orchestration (background jobs, progress, media serving), not
business logic."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .. import ai_editorial as ai_editorial_mod
from .. import ai_suggest as ai_suggest_mod
from ..ai_review import review_candidates
from .. import assemble as assemble_mod
from .. import autopilot as autopilot_mod
from .. import audit as audit_mod
from .. import cli as cli_mod
from .. import cutlist as cutlist_mod
from .. import ffmpeg as ffmpeg_mod
from .. import plan as plan_mod
from .. import probe as probe_mod
from .. import loudness as loudness_mod
from .. import qc as qc_mod
from .. import run as run_mod
from .. import splice as splice_mod
from ..config import (
    AISuggestConfigError,
    AutopilotConfigError,
    DEFAULT_MODELS_DIR,
    DUAL_MONO_COMPENSATION_LU,
    FFmpegNotFoundError,
    LoudnessConfigError,
    SpliceConfigError,
    effective_loudness_target_i,
    load_config,
    loudness_preset_table,
    part_loudness_targets,
    resolve_ffmpeg_binaries,
)
from . import episodes as episodes_mod
from . import media as media_mod
from .jobs import EpisodeBusyError, EpisodeDeletingError, Job, JobManager
from .edit_guard import exclusive_edit
from .suggestion_runs import read_run, result_digest, save_result

ALLOWED_UPLOAD_EXTENSIONS = {".wav", ".mp3", ".flac", ".m4a"}

router = APIRouter(prefix="/api")


@router.get("/profiles")
def list_profiles(request: Request) -> list[str]:
    """List names supported by the CLI, including example-file fallback."""
    directory = _project_root(request) / "profiles"
    if not directory.is_dir():
        return []
    names = set()
    for path in directory.glob("*.yaml"):
        name = path.name.removesuffix(".yaml").removesuffix(".example")
        if name and media_mod._is_safe_segment(name) and cli_mod._resolve_profile_config_path(name, base_dir=_project_root(request)) is not None:
            names.add(name)
    return sorted(names, key=lambda name: (name != "default", name.casefold(), name))


@router.get("/loudness/presets")
def get_loudness_presets() -> dict:
    """The delivery targets a profile may name, for the UI's preset picker.

    Static policy, not project state: no episode, no lock, no file read. The
    numbers are the ones `config.resolve_loudness_targets` hands every
    consumer, so a UI showing this table is showing what a render will do.
    """
    return {"presets": loudness_preset_table(),
            "dual_mono_compensation_lu": DUAL_MONO_COMPENSATION_LU}


def _job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def _require_valid_profile_name(profile: str) -> None:
    """Reject a profile name that could escape `profiles/` via path
    traversal (e.g. `../outside`) before it reaches `_resolve_profile_config_path`."""
    if not media_mod._is_safe_segment(profile):
        raise HTTPException(400, f"invalid profile name: {profile!r}")


def _project_root(request: Request) -> Path:
    return request.app.state.project_root


def _ref_or_404(project_root: Path, episode_id: str) -> episodes_mod.ManifestRef:
    ref = episodes_mod.find_manifest(project_root, episode_id)
    if ref is None:
        raise HTTPException(404, f"episode not found: {episode_id}")
    return ref


def _part_dir_or_404(project_root: Path, episode_id: str, ref: episodes_mod.ManifestRef, part_id: str) -> Path:
    manifest, error = episodes_mod.load_manifest_safe(ref.path)
    if manifest is None:
        raise HTTPException(422, f"manifest invalid: {error}")
    base_dir = ref.path.resolve().parent
    if part_id not in episodes_mod.part_stems(manifest, base_dir):
        raise HTTPException(404, f"part not found: {part_id}")
    _episode_root, _report_path, parts_dir = episodes_mod.episode_paths(project_root, episode_id)
    return parts_dir / part_id


def _slugify(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^\w]+", "-", text, flags=re.UNICODE)
    text = re.sub(r"-+", "-", text).strip("-")
    return text or "episode"


def _safe_segment(value: str) -> str:
    name = Path(value).name
    return name if name not in ("", ".", "..") else "_uploads"


def _validate_chapters_against_parts(manifest: assemble_mod.EpisodeManifest, base_dir: Path, config) -> None:
    if not manifest.parts:
        raise HTTPException(422, "manifest has no parts")
    total = 0.0
    for p in manifest.parts:
        part_path = assemble_mod._resolve(p, base_dir)
        if not part_path.is_file():
            raise HTTPException(422, f"part not found: {part_path}")
        try:
            total += probe_mod.probe_audio(part_path, config)["duration"]
        except Exception as exc:
            raise HTTPException(422, f"part failed to probe as audio: {part_path}: {exc}") from exc
    try:
        starts = assemble_mod._chapter_starts(manifest.chapters)
    except assemble_mod.AssembleError as exc:
        raise HTTPException(422, str(exc)) from exc
    for chapter, start in zip(manifest.chapters, starts):
        if start >= total:
            raise HTTPException(
                422,
                f"chapter {chapter.title!r} starts at {chapter.start!r} ({start:.3f}s) "
                f"but the part(s) total only {total:.3f}s",
            )


def _dump_manifest_yaml(manifest: assemble_mod.EpisodeManifest) -> str:
    return yaml.safe_dump(manifest.model_dump(mode="json", exclude_none=True), allow_unicode=True, sort_keys=False)


# --- health ------------------------------------------------------------------


@router.get("/health")
def health() -> dict:
    config = load_config(None)
    try:
        ffmpeg, ffprobe = resolve_ffmpeg_binaries(config)
        ffmpeg_ok = True
    except FFmpegNotFoundError:
        ffmpeg = ffprobe = None
        ffmpeg_ok = False

    whisper_models = {}
    for size in cli_mod.VALID_WHISPER_MODEL_SIZES:
        snapshots = DEFAULT_MODELS_DIR / f"models--Systran--faster-whisper-{size}" / "snapshots"
        whisper_models[size] = snapshots.is_dir() and any(snapshots.iterdir())

    try:
        free_disk_gb = round(shutil.disk_usage(DEFAULT_MODELS_DIR.parent.parent).free / (1024 ** 3), 1)
    except OSError:
        free_disk_gb = None

    return {
        "ffmpeg": str(ffmpeg) if ffmpeg else None,
        "ffprobe": str(ffprobe) if ffprobe else None,
        "ffmpeg_ok": ffmpeg_ok,
        "whisper_models": whisper_models,
        "free_disk_gb": free_disk_gb,
    }


@router.post("/shutdown")
def shutdown() -> dict:
    """Stops the dashboard process, e.g. for the "quit" button in the UI.
    Runs in a background thread so this handler's response reaches the
    browser before the process exits."""

    def _exit_soon() -> None:
        time.sleep(0.3)
        os._exit(0)

    threading.Thread(target=_exit_soon, daemon=True).start()
    return {"ok": True}


# --- uploads ------------------------------------------------------------------


@router.post("/uploads")
async def create_upload(request: Request) -> dict:
    project_root = _project_root(request)
    config = load_config(None)
    content_type = request.headers.get("content-type", "")

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file")
        if upload is None:
            raise HTTPException(422, "missing 'file' field")
        original_name = Path(upload.filename or "").name
        if not original_name:
            raise HTTPException(422, "missing filename")
        ext = Path(original_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            raise HTTPException(415, f"unsupported audio extension: {ext or '(none)'}")

        episode_segment = _safe_segment(str(form.get("episode") or "_uploads"))
        dest_dir = project_root / "media" / episode_segment
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / original_name
        dest_path.write_bytes(await upload.read())

        try:
            info = probe_mod.probe_audio_format(dest_path, config)
        except Exception as exc:
            dest_path.unlink(missing_ok=True)
            raise HTTPException(415, f"uploaded file failed to probe as audio: {exc}") from exc
        return {
            "path": str(dest_path.resolve()),
            "duration": info["duration"],
            "sr": info["sr"],
            "channels": info["channels"],
        }

    body = await request.json()
    path_str = body.get("path") if isinstance(body, dict) else None
    if not path_str:
        raise HTTPException(422, "missing 'path'")
    candidate = Path(path_str)
    if not candidate.is_absolute():
        raise HTTPException(422, "'path' must be an absolute path")
    if not candidate.is_file():
        raise HTTPException(404, f"file not found: {candidate}")
    try:
        info = probe_mod.probe_audio_format(candidate, config)
    except Exception as exc:
        raise HTTPException(415, f"file failed to probe as audio: {exc}") from exc
    return {
        "path": str(candidate.resolve()),
        "duration": info["duration"],
        "sr": info["sr"],
        "channels": info["channels"],
    }


# --- episodes ------------------------------------------------------------------


@router.get("/episodes")
def list_episodes(request: Request) -> list[dict]:
    project_root = _project_root(request)
    job_manager = _job_manager(request)
    refs = episodes_mod.discover_manifests(project_root)
    return [episodes_mod.episode_summary(project_root, ref, job_manager) for ref in refs]


class EpisodeUpdate(BaseModel):
    chapters: list[assemble_mod.ChapterEntry] = Field(default_factory=list)
    tags: assemble_mod.TagsConfig = Field(default_factory=assemble_mod.TagsConfig)


@router.post("/episodes")
def create_episode(body: assemble_mod.EpisodeManifest, request: Request) -> dict:
    project_root = _project_root(request)
    episodes_dir = project_root / "episodes"
    slug = f"{_slugify(body.title)}-ep{body.episode:02d}"

    if episodes_mod.find_manifest(project_root, slug) is not None:
        raise HTTPException(409, f"episode already exists: {slug}")

    config = load_config(None)
    _validate_chapters_against_parts(body, episodes_dir, config)

    episodes_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = episodes_dir / f"{slug}.yaml"
    manifest_path.write_text(_dump_manifest_yaml(body), encoding="utf-8")
    return {"id": slug, "path": str(manifest_path.relative_to(project_root))}


@router.put("/episodes/{episode_id}")
def update_episode(episode_id: str, body: EpisodeUpdate, request: Request) -> dict:
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    if ref.example:
        raise HTTPException(400, "cannot edit a bundled example manifest")
    manifest, error = episodes_mod.load_manifest_safe(ref.path)
    if manifest is None:
        raise HTTPException(422, f"manifest invalid: {error}")

    base_dir = ref.path.resolve().parent
    config = load_config(None)
    updated = manifest.model_copy(update={"chapters": body.chapters, "tags": body.tags})
    _validate_chapters_against_parts(updated, base_dir, config)

    ref.path.write_text(_dump_manifest_yaml(updated), encoding="utf-8")
    return {"id": episode_id, "path": str(ref.path.relative_to(project_root))}


@router.get("/episodes/{episode_id}")
def get_episode(episode_id: str, request: Request) -> dict:
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    return episodes_mod.episode_detail(project_root, ref, _job_manager(request))


@router.get("/episodes/{episode_id}/report", response_class=PlainTextResponse)
def get_report(episode_id: str, request: Request) -> str:
    project_root = _project_root(request)
    _ref_or_404(project_root, episode_id)
    _root, report_path, _parts = episodes_mod.episode_paths(project_root, episode_id)
    if not report_path.is_file():
        raise HTTPException(404, "RUN_REPORT.md not found; run the pipeline first")
    return report_path.read_text(encoding="utf-8")


class RunRequest(BaseModel):
    profile: str = "default"
    model: Optional[str] = None
    force: bool = False
    skip: list[str] = []


@router.post("/episodes/{episode_id}/run")
def run_episode(episode_id: str, body: RunRequest, request: Request) -> dict:
    project_root = _project_root(request)
    job_manager = _job_manager(request)
    ref = _ref_or_404(project_root, episode_id)

    if body.model is not None and body.model not in cli_mod.VALID_WHISPER_MODEL_SIZES:
        raise HTTPException(422, f"model must be one of {cli_mod.VALID_WHISPER_MODEL_SIZES}, got {body.model!r}")
    unknown = set(body.skip) - set(run_mod.ALL_STAGES)
    if unknown:
        raise HTTPException(422, f"unknown skip stage(s): {sorted(unknown)}; valid stages are {run_mod.ALL_STAGES}")

    _require_valid_profile_name(body.profile)
    profile_config_path = cli_mod._resolve_profile_config_path(body.profile, base_dir=project_root)
    try:
        config = load_config(profile_config_path)
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError) as exc:
        raise HTTPException(400, f"invalid config for profile {body.profile!r}: {exc}")
    model_size = body.model or config.whisper_model_size

    try:
        job = job_manager.submit(
            episode_id=episode_id,
            episode_yaml=ref.path,
            config=config,
            profile=body.profile,
            profile_config_path=profile_config_path,
            model=model_size,
            out_dir=project_root / "out",
            skip=body.skip,
            force=body.force,
        )
    except EpisodeDeletingError:
        raise HTTPException(409, "cannot start a job: episode is being deleted")
    except EpisodeBusyError:
        raise HTTPException(409, "a job is already running for this episode")
    return job.to_dict()


@router.delete("/episodes/{episode_id}")
def delete_episode(episode_id: str, request: Request) -> dict:
    """Remove an episode's manifest, generated output, and uploaded media."""
    if not media_mod._is_safe_segment(episode_id):
        raise HTTPException(400, f"invalid episode id: {episode_id!r}")
    project_root = _project_root(request)
    job_manager = _job_manager(request)
    ref = _ref_or_404(project_root, episode_id)
    if ref.example:
        raise HTTPException(400, "cannot delete a bundled example manifest")
    if not job_manager.begin_delete(episode_id):
        raise HTTPException(409, "cannot delete an episode while a job is running")

    try:
        ref.path.unlink(missing_ok=True)
        episode_root, _report_path, _parts_dir = episodes_mod.episode_paths(project_root, episode_id)
        if episode_root.is_dir():
            shutil.rmtree(episode_root)
        media_dir = project_root / "media" / episode_id
        if media_dir.is_dir():
            shutil.rmtree(media_dir)
    finally:
        job_manager.end_delete(episode_id)
    return {"ok": True}


@router.delete("/episodes/{episode_id}/parts/{part_id}/clips")
def delete_clips(episode_id: str, part_id: str, request: Request) -> dict:
    """Remove all generated clip candidates and rendered files for a part."""
    project_root = _project_root(request)
    job_manager = _job_manager(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    active_job = job_manager.active_job_for_episode(episode_id)
    if active_job and active_job.kind == "clips" and active_job.part_id == part_id:
        raise HTTPException(409, "cannot delete clips while clip generation is running")
    clips_path = part_dir / "clips.json"
    clips_dir = part_dir / "clips"
    if clips_path.is_file():
        clips_path.unlink()
    if clips_dir.is_dir():
        shutil.rmtree(clips_dir)
    return {"ok": True}


# --- jobs ------------------------------------------------------------------


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request) -> dict:
    job = _job_manager(request).get(job_id)
    if job is None:
        raise HTTPException(404, f"job not found: {job_id}")
    return job.to_dict()


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request) -> dict:
    job_manager = _job_manager(request)
    job = job_manager.get(job_id)
    if job is None:
        raise HTTPException(404, f"job not found: {job_id}")
    job_manager.cancel(job_id)
    return job.to_dict()


def _sse_format(evt) -> str:
    return f"id: {evt.seq}\nevent: {evt.event}\ndata: {json.dumps(evt.to_dict(), ensure_ascii=False)}\n\n"


async def _event_stream(job: Job):
    index = 0
    while True:
        events = job.events_from(index)
        if events:
            for evt in events:
                yield _sse_format(evt)
            index += len(events)
            continue
        if job.is_terminal():
            break
        await run_in_threadpool(job.wait_for_more, index, 1.0)


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request) -> StreamingResponse:
    job = _job_manager(request).get(job_id)
    if job is None:
        raise HTTPException(404, f"job not found: {job_id}")
    return StreamingResponse(_event_stream(job), media_type="text/event-stream")


# --- plan / transcript ------------------------------------------------------------------


@router.get("/episodes/{episode_id}/parts/{part_id}/plan")
def get_plan(episode_id: str, part_id: str, request: Request) -> dict:
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    plan_path = part_dir / "plan.json"
    if not plan_path.is_file():
        raise HTTPException(404, "plan.json not found; run the pipeline first")
    return json.loads(plan_path.read_text(encoding="utf-8"))


class PlanItemFlag(BaseModel):
    id: str
    enabled: bool


@router.put("/episodes/{episode_id}/parts/{part_id}/plan")
@exclusive_edit
def put_plan(episode_id: str, part_id: str, body: list[PlanItemFlag], request: Request):
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    plan_path = part_dir / "plan.json"
    clean_wav = part_dir / f"{part_id}.clean.wav"
    if not plan_path.is_file():
        raise HTTPException(404, "plan.json not found; run the pipeline first")
    if not clean_wav.is_file():
        raise HTTPException(404, "clean audio not found; run the pipeline first")

    plan = plan_mod.load_plan(plan_path)
    flags = {item.id: item.enabled for item in body}
    for item in plan.items:
        if item.id in flags:
            item.enabled = flags[item.id]

    result = audit_mod.audit_plan(plan, clean_wav)
    if not result.ok:
        return JSONResponse(status_code=422, content={"ok": False, "errors": result.errors})

    plan_mod.save_plan(plan, plan_path)
    return {"ok": True, "seconds_removed": result.total_cut_duration, "coverage_ratio": result.coverage_ratio}


class ManualCutRequest(BaseModel):
    start: float
    end: float
    reason: str = "manual"
    mode: str = plan_mod.DEFAULT_ITEM_MODE


def _next_manual_cut_id(items: list[plan_mod.PlanItem]) -> str:
    existing = {item.id for item in items}
    n = 1
    while f"manual-{n:04d}" in existing:
        n += 1
    return f"manual-{n:04d}"


# The carving itself lives in plan.py so autopilot.py can add AI cuts to a
# plan without importing the server package; this stays as the name the
# routes (and their tests) already use.
#
# Deliberately the *non-absorbing* carve (Part E1 decision, docs/API.md
# "AI suggestions never absorb"): absorbing the enabled cuts a new removal
# covers is a human decision taken at the manual-cut endpoint, which calls
# `plan.absorb_for_cut` directly. `_audit_candidates` only asks "would this
# AI candidate be valid on its own?", and it must answer the same way
# `autopilot._merge_ai_suggestions` does when the same suggestion is folded into
# a plan -- it rejects any overlap with an existing cut or fade.
_carve_manual_cut = plan_mod.carve_without_absorbing


@router.post("/episodes/{episode_id}/parts/{part_id}/plan/cuts")
@exclusive_edit
def add_manual_cut(episode_id: str, part_id: str, body: ManualCutRequest, request: Request) -> dict:
    """Add a human-drawn cut to a part's plan -- the only way to remove audio
    that the automatic pause/filler detectors did not flag (e.g. an off-topic
    tangent or a mistake to redo). Validated by the same `audit_plan` gate as
    every other item, so it can never overlap a fade or protected region, or
    push total removal past the profile's `max_removed_fraction`.

    A `cut` absorbs the smaller enabled cuts it covers and trims the ones it
    half-covers (Part E1, `plan.absorb_for_cut`); the absorbed ids come back in
    `absorbed` so the editor can say what the new cut swallowed and undo it in
    one step. A `mute` absorbs nothing: it is defined by leaving the timing
    alone, so an overlap with an enabled cut is still refused by the audit."""
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    plan_path = part_dir / "plan.json"
    clean_wav = part_dir / f"{part_id}.clean.wav"
    if not plan_path.is_file():
        raise HTTPException(404, "plan.json not found; run the pipeline first")
    if not clean_wav.is_file():
        raise HTTPException(404, "clean audio not found; run the pipeline first")
    if not (body.end > body.start):
        raise HTTPException(422, f"end ({body.end}) must be after start ({body.start})")

    plan = plan_mod.load_plan(plan_path)
    mode = body.mode or plan_mod.DEFAULT_ITEM_MODE
    if mode not in audit_mod.ALLOWED_ITEM_MODES:
        raise HTTPException(422, f"unknown mode {mode!r}, allowed: {sorted(audit_mod.ALLOWED_ITEM_MODES)}")
    carved = plan_mod.absorb_for_cut(plan.items, body.start, body.end, mode=mode)
    reason = body.reason or "manual"
    if carved.absorbed:
        reason = f"{reason} (absorbs: {', '.join(carved.absorbed)})"
    new_item = plan_mod.PlanItem(
        id=_next_manual_cut_id(plan.items),
        kind="cut",
        start=body.start,
        end=body.end,
        reason=reason,
        enabled=True,
        mode=mode,
    )
    plan.items = sorted([*carved.items, new_item], key=lambda it: it.start)

    result = audit_mod.audit_plan(plan, clean_wav)
    if not result.ok:
        return JSONResponse(status_code=422, content={"ok": False, "errors": result.errors,
                                                      "refused": carved.refused})

    plan_mod.save_plan(plan, plan_path)
    return {
        "ok": True,
        "id": new_item.id,
        "absorbed": carved.absorbed,
        "trimmed": carved.trimmed,
        "dropped_proposals": carved.dropped_proposals,
        "rules": carved.rules,
        "seconds_removed": result.total_cut_duration,
        "coverage_ratio": result.coverage_ratio,
    }


def _suggestion_archive(part_dir: Path, profile: str) -> tuple[Path, str]:
    plan = plan_mod.load_plan(part_dir / "plan.json")
    return autopilot_mod.suggestion_archive_path(part_dir, profile, plan.source.sha256), plan.source.sha256


@router.get("/episodes/{episode_id}/parts/{part_id}/plan/ai-suggest")
def saved_ai_suggestions(episode_id: str, part_id: str, request: Request, profile: str = "default") -> dict:
    _require_valid_profile_name(profile)
    root = _project_root(request)
    part_dir = _part_dir_or_404(root, episode_id, _ref_or_404(root, episode_id), part_id)
    try:
        path, source_hash = _suggestion_archive(part_dir, profile)
        if not path.exists():
            return {"ok": True, "suggestions": [], "source_hash": source_hash}
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"ok": True, "suggestions": []}
    except (OSError, ValueError):
        raise HTTPException(500, "Could not read saved AI suggestions")


def _audit_candidates(plan, clean_wav: Path, candidates: list[dict]) -> list[dict]:
    """Run every candidate through `audit_plan` against the current plan.

    One candidate at a time and each against the *saved* plan, never against a
    plan already carrying the previous candidate: the human accepts these one
    by one, so "valid" has to mean "valid on its own". Extra keys a caller put
    on the candidate (the editorial pass adds `origin`, `severity` and
    `mark_kind`) are carried through untouched, which is what keeps the
    archived shape a superset of the one the Queue and autopilot already read.

    "Valid" means exactly what `autopilot._merge_ai_suggestions` means by it, down
    to the rule string: a candidate that overlaps an existing cut (enabled or
    not) or fade is refused here, because the fold would refuse it too. A
    suggestion the Review queue calls valid and the autopilot then silently
    drops is worse than one marked invalid up front. Absorption (Part E1) is a
    human decision and stays at the manual-cut endpoint -- see
    `_carve_manual_cut` above and docs/API.md.
    """
    validated: list[dict] = []
    for candidate in candidates:
        start, end = float(candidate["start"]), float(candidate["end"])
        reason = str(candidate.get("reason") or "ai-suggested")
        clashing = [it for it in plan.items
                    if it.kind in ("cut", "fade") and it.start < end and it.end > start]
        if clashing:
            validated.append({**candidate, "start": start, "end": end, "reason": reason,
                              "valid": False, "errors": ["overlaps an existing cut or fade: "
                                                         + ", ".join(it.id for it in clashing)]})
            continue
        carved = _carve_manual_cut(plan.items, start, end)
        candidate_item = plan_mod.PlanItem(
            id=_next_manual_cut_id(plan.items), kind="cut", start=start, end=end, reason=reason, enabled=True
        )
        candidate_plan = plan.model_copy(
            update={"items": sorted([*carved, candidate_item], key=lambda it: it.start)}
        )
        audit = audit_mod.audit_plan(candidate_plan, clean_wav)
        validated.append({**candidate, "start": start, "end": end, "reason": reason,
                          "valid": audit.ok, "errors": [] if audit.ok else audit.errors})
    return validated


def generate_ai_suggestions(part_dir: Path, profile: str, config, plan_path: Path,
                            transcript_path: Path, clean_wav: Path) -> dict:
    """Run the configured proposer + reviewers for one part and archive the result.

    Extracted verbatim from `ai_suggest_cuts` so `editor.run_autopilot` and the
    `autopilot` CLI can request fresh suggestions through exactly the same
    path (prompt, validation, review consensus, provenance, archive) instead of
    a second, drifting copy. Callers do the profile/config validation first;
    everything raised here is already the HTTP status the Review page expects."""
    started_at = datetime.now(timezone.utc).isoformat()
    plan_revision = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    plan = plan_mod.load_plan(plan_path)
    archive_path, source_hash = _suggestion_archive(part_dir, profile)
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    prompt = ai_suggest_mod.build_prompt(transcript.get("segments", []), plan.source.duration)
    try:
        raw_suggestions = ai_suggest_mod.run_ai_suggest(
            config.ai_suggest_command, prompt, timeout_s=config.ai_suggest_timeout_s
        )
    except ai_suggest_mod.AISuggestError as exc:
        raise HTTPException(502, str(exc))

    suggestions = _audit_candidates(plan, clean_wav, [
        {"start": s.start, "end": s.end, "reason": s.reason}
        for s in raw_suggestions
        if s.end > s.start and s.start >= 0 and s.end <= plan.source.duration
    ])
    suggestions = review_candidates(transcript.get("segments", []), suggestions, config.ai_suggest_reviewers, config.ai_suggest_timeout_s)
    if (_suggestion_archive(part_dir, profile)[0] != archive_path
            or hashlib.sha256(plan_path.read_bytes()).hexdigest() != plan_revision):
        raise HTTPException(409, "Audio, transcript or edit plan changed; request suggestions again")
    provenance = {
        "schema": "podcast-autopilot.ai-run/v1",
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "profile": profile,
        "input_fingerprint": archive_path.stem,
        "plan_revision": plan_revision,
        "evidence": "transcript-only",
        "proposer": {"mode": "command", "model": None, "identity_verified": False},
        "reviewers": [{"provider": provider,
                       "mode": "builtin" if command == "builtin" else "command",
                       "model": None, "identity_verified": False}
                      for provider, command in sorted(config.ai_suggest_reviewers.items())],
    }
    # Stamped per candidate as well as on the record: the shared archive holds
    # both families of proposals and only the run that wrote last can be
    # described by the record-level block.
    suggestions = [{**suggestion, "provenance": provenance} for suggestion in suggestions]
    result = {"ok": True, "suggestions": suggestions, "source_hash": source_hash,
              "provenance": provenance}
    try:
        # Merged, not replaced: a plain `save_result` here would delete every
        # editorial candidate archived for this same fingerprint, which the
        # Queue and autopilot read and which no other code path republishes.
        # This run supersedes only the previous quick pass (`origin` unset, or
        # "ai-suggest"), never another producer's work.
        _save_merged_suggestions(archive_path, source_hash, suggestions, provenance,
                                 keep=lambda entry: entry.get("origin") not in (None, "ai-suggest"),
                                 dedupe_within_run=False)
    except OSError:
        raise HTTPException(500, "Could not save AI suggestions; try again")
    except ValueError as exc:
        raise HTTPException(500, str(exc))
    return result


class AISuggestRequest(BaseModel):
    profile: str = "default"


@router.post("/episodes/{episode_id}/parts/{part_id}/plan/ai-suggest")
@exclusive_edit
def ai_suggest_cuts(episode_id: str, part_id: str, body: AISuggestRequest, request: Request) -> dict:
    """Ask a configured AI CLI (see `ai_suggest.command` in the profile) to
    propose additional cuts -- redundant retakes, off-topic tangents -- that
    the automatic pause/filler detectors don't look for. Every candidate is
    validated with the same `audit_plan` gate as a manual cut and returned
    for the human to accept individually. Proposals are archived on disk;
    no candidate is ever applied automatically."""
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    plan_path = part_dir / "plan.json"
    transcript_path = part_dir / "transcript.json"
    clean_wav = part_dir / f"{part_id}.clean.wav"
    if not plan_path.is_file():
        raise HTTPException(404, "plan.json not found; run the pipeline first")
    if not transcript_path.is_file():
        raise HTTPException(404, "transcript.json not found; run the pipeline first")
    if not clean_wav.is_file():
        raise HTTPException(404, "clean audio not found; run the pipeline first")

    _require_valid_profile_name(body.profile)
    profile_config_path = cli_mod._resolve_profile_config_path(body.profile, base_dir=project_root)
    try:
        config = load_config(profile_config_path)
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError) as exc:
        raise HTTPException(400, f"invalid config for profile {body.profile!r}: {exc}")
    if not config.ai_suggest_command:
        raise HTTPException(400, "ai_suggest is not configured for this profile; set ai_suggest.command")

    return generate_ai_suggestions(part_dir, body.profile, config, plan_path, transcript_path, clean_wav)


@router.get("/episodes/{episode_id}/parts/{part_id}/plan/ai-suggest/runs")
def list_ai_runs(episode_id: str, part_id: str, request: Request, profile: str = "default", offset: int = 0) -> dict:
    _require_valid_profile_name(profile)
    if offset < 0:
        raise HTTPException(422, "Offset must be nonnegative")
    root = _project_root(request)
    part_dir = _part_dir_or_404(root, episode_id, _ref_or_404(root, episode_id), part_id)
    try:
        latest, _ = _suggestion_archive(part_dir, profile)
        directory = latest.parent / "runs" / latest.stem
        if latest.parent.is_symlink() or directory.parent.is_symlink() or directory.is_symlink():
            raise ValueError("AI archive links are not supported")
        paths = sorted(directory.glob("*.json"), key=lambda path: path.stat().st_mtime_ns, reverse=True)
        rows = []
        for path in paths[offset:offset + 20]:
            try:
                record = read_run(directory, path.stem)
                rows.append({"id": path.stem, "readable": True,
                             "provenance": record.get("provenance"),
                             "suggestion_count": len(record["suggestions"])})
            except (OSError, ValueError):
                rows.append({"id": path.stem, "readable": False})
        return {"runs": rows, "total": len(paths), "offset": offset}
    except FileNotFoundError:
        return {"runs": [], "total": 0, "offset": offset}
    except (OSError, ValueError):
        raise HTTPException(500, "Could not read AI run history")


@router.get("/episodes/{episode_id}/parts/{part_id}/plan/ai-suggest/runs/{run_id}")
def get_ai_run(episode_id: str, part_id: str, run_id: str, request: Request, profile: str = "default") -> dict:
    _require_valid_profile_name(profile)
    root = _project_root(request)
    part_dir = _part_dir_or_404(root, episode_id, _ref_or_404(root, episode_id), part_id)
    try:
        latest, _ = _suggestion_archive(part_dir, profile)
        if latest.parent.is_symlink() or (latest.parent / "runs").is_symlink():
            raise ValueError("AI archive links are not supported")
        return read_run(latest.parent / "runs" / latest.stem, run_id)
    except FileNotFoundError:
        raise HTTPException(404, "AI run not found for current source, transcript and profile")
    except (OSError, ValueError):
        raise HTTPException(422, "AI run is invalid or unreadable")


def _editorial_provenance(profile: str, proposer: tuple[str, object], style: str,
                          started_at: str, fingerprint: str, plan_revision: str, config) -> dict:
    """Who was asked, when, and about which exact inputs.

    Identical in shape to the ai-run provenance block: the provider label is a
    configuration claim, never verified vendor identity, and the model is
    unknown -- a CLI does not tell us which weights answered.
    """
    mode, target = proposer
    return {
        "schema": "podcast-autopilot.ai-run/v1",
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "profile": profile,
        "style": style,
        "input_fingerprint": fingerprint,
        "plan_revision": plan_revision,
        "evidence": "transcript-only",
        "proposer": {"mode": mode, "provider": target if mode == "builtin" else None,
                     "model": None, "identity_verified": False},
        "reviewers": [{"provider": provider,
                       "mode": "builtin" if command == "builtin" else "command",
                       "model": None, "identity_verified": False}
                      for provider, command in sorted(config.ai_suggest_reviewers.items())],
    }


def _span_key(candidate: dict) -> tuple[float, float] | None:
    try:
        return (round(float(candidate["start"]), 3), round(float(candidate["end"]), 3))
    except (KeyError, TypeError, ValueError):
        return None


def _archived_suggestions(suggestion_path: Path) -> list[dict]:
    """The candidates already in a shared archive; none if it cannot be read."""
    if not suggestion_path.is_file():
        return []
    try:
        record = json.loads(suggestion_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(record, dict) and isinstance(record.get("suggestions"), list):
        return [s for s in record["suggestions"] if isinstance(s, dict)]
    return []


def _save_merged_suggestions(suggestion_path: Path, source_hash: str, candidates: list[dict],
                             provenance: dict, *, keep, dedupe_within_run: bool = True) -> None:
    """Write candidates into the archive the Queue and autopilot read, merged.

    Two producers share one archive per (source, transcript, profile)
    fingerprint -- the quick `ai-suggest` pass and the editorial pass -- and
    neither may delete the other's work: every archived candidate cost a real
    inference call and a human may already be working through it. `keep` says
    which archived entries this run supersedes, so a producer replaces its own
    output and nothing else. A candidate whose span is already archived is
    skipped rather than duplicated -- two identical cuts cannot both reach a
    valid plan anyway. `dedupe_within_run` says whether the same holds inside
    one run's own output: the quick pass deliberately reports two overlapping
    proposals separately and lets the human accept one, so it says no.

    Provenance is stamped per candidate as well as on the record: the
    record-level block can only describe the run that wrote last, so without
    the per-candidate copy the other family would read as having been proposed
    by that run, in its style -- exactly the "who produced this claim" question
    ADR-001 exists to answer.
    """
    archived = [entry for entry in _archived_suggestions(suggestion_path) if keep(entry)]
    seen = {key for key in (_span_key(s) for s in archived) if key is not None}
    merged = list(archived)
    for candidate in candidates:
        key = _span_key(candidate)
        if key is not None and key in seen:
            continue
        if key is not None and dedupe_within_run:
            seen.add(key)
        merged.append(candidate if "provenance" in candidate else {**candidate, "provenance": provenance})
    save_result(suggestion_path, {"ok": True, "suggestions": merged,
                                  "source_hash": source_hash, "provenance": provenance})


# The pad each side of a `tighten` span that the silence detector decodes, so a
# pause straddling the mark's edge is measured as one run.
EDITORIAL_SPAN_PAD_S = 0.5


def _span_silence_detector(clean_wav: Path, config, duration: float):
    """A per-`tighten`-mark silence detector over the decoded span.

    The editorial pass used to run `silencedetect` over the whole 66-minute
    file at a threshold resolved from the whole file's loudness, which is both
    slow and wrong at the scale a `tighten` mark cares about: one loud passage
    raises the file's integrated loudness and every quiet passage's pauses
    then read as speech. This measures each span (padded by
    `EDITORIAL_SPAN_PAD_S`) with the splice engine's own 10 ms frames and the
    same resolved threshold, and reports "no runs" rather than failing when a
    span cannot be decoded -- `convert_marks` then drops the mark with the
    measured pause in its reason.
    """
    def detect(mark: dict, silence_db: float) -> list[tuple[float, float]]:
        try:
            return splice_mod.span_silence_runs(
                clean_wav, float(mark["start"]), float(mark["end"]), silence_db, config,
                pad_s=EDITORIAL_SPAN_PAD_S, duration=duration,
            )
        except (OSError, ValueError, RuntimeError):
            return []

    return detect


def run_editorial_pass(part_dir: Path, profile: str, style: str, config, plan_path: Path,
                       transcript_path: Path, clean_wav: Path) -> dict:
    """The editorial pass for one part: ask, validate, convert, review, archive.

    The same shape as `generate_ai_suggestions` and for the same reason -- the
    endpoint and the `editorial` CLI command must not drift into two policies.
    Nothing here writes `plan.json`: `cut`/`tighten` marks are published as
    candidates through the existing archive and every other mark is stored for
    a human to act on.
    """
    started_at = datetime.now(timezone.utc).isoformat()
    proposer = ai_editorial_mod.resolve_proposer(config)
    if proposer is None:
        raise HTTPException(400, "no editorial proposer is configured for this profile; "
                                 "set ai_suggest.command or ai_suggest.proposer")
    style = ai_editorial_mod.normalize_style(style)
    plan_revision = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    plan = plan_mod.load_plan(plan_path)
    suggestion_path, source_hash = _suggestion_archive(part_dir, profile)
    editorial_path = ai_editorial_mod.editorial_archive_path(part_dir, profile, plan.source.sha256)
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    segments = transcript.get("segments") if isinstance(transcript, dict) else None
    segments = [s for s in segments if isinstance(s, dict)] if isinstance(segments, list) else []
    prompt = ai_editorial_mod.build_prompt(
        {"title": Path(plan.source.path).stem, "part": Path(part_dir).name,
         "language": transcript.get("language") if isinstance(transcript, dict) else None},
        segments,
        plan.source.duration,
        style,
        {"max_removed_fraction": plan.profile.max_removed_fraction,
         "protected": [[item.start, item.end] for item in plan.items
                       if item.kind == "protect" and item.enabled]},
    )
    try:
        payload = ai_editorial_mod.run_editorial(proposer, prompt, config.ai_suggest_timeout_s)
        parsed = ai_editorial_mod.parse_editorial(payload, plan.source.duration)
    except ai_suggest_mod.AISuggestError as exc:
        raise HTTPException(502, str(exc))

    marks = ai_editorial_mod.snap_marks(parsed.marks, ai_editorial_mod.transcript_word_edges(transcript),
                                        duration=plan.source.duration)
    silences = _span_silence_detector(clean_wav, config, plan.source.duration)
    unavailable = None
    silence_db = None
    if any(mark["kind"] == "tighten" for mark in marks):
        try:
            silence_db, _note = splice_mod.silence_threshold(config.splice, clean_wav, config)
        except (OSError, ValueError, RuntimeError):
            # A tighten mark needs the silence detector; without it the mark is
            # dropped with a recorded reason rather than guessed at.
            unavailable = "silence detection is unavailable for this part"
    converted = ai_editorial_mod.convert_marks(
        marks,
        (lambda mark: silences(mark, silence_db)) if silence_db is not None else [],
        tighten_unavailable=unavailable,
        silence_db=silence_db,
        enabled_cuts=[(item.id, item.start, item.end) for item in plan.items
                      if item.enabled and item.kind in ("cut", "filler", "repeat")],
    )
    candidates = _audit_candidates(plan, clean_wav, converted.candidates)
    candidates = review_candidates(segments, candidates, config.ai_suggest_reviewers,
                                   config.ai_suggest_timeout_s)

    if (_suggestion_archive(part_dir, profile)[0] != suggestion_path
            or hashlib.sha256(plan_path.read_bytes()).hexdigest() != plan_revision):
        raise HTTPException(409, "Audio, transcript or edit plan changed; run the editorial pass again")

    provenance = _editorial_provenance(profile, proposer, style, started_at,
                                       editorial_path.stem, plan_revision, config)
    record = {
        "ok": True,
        "schema": ai_editorial_mod.SCHEMA_ID,
        "style": style,
        "summary": parsed.summary,
        "structure": parsed.structure,
        "marks": marks,
        "chapters": converted.chapters,
        "flags": converted.flags,
        "protect": converted.protect,
        "candidates": candidates,
        "dropped": [*parsed.dropped, *converted.dropped],
        "source_hash": source_hash,
        "provenance": provenance,
    }
    try:
        # Inside the try: the digest serializes the whole record with
        # allow_nan=False, so a number the parser could not reject must fail as
        # a controlled 500 rather than escape the handler unhandled.
        run_id = result_digest(record)
        save_result(editorial_path, record, ai_editorial_mod.RUN_KEY)
        # The editorial pass supersedes nothing: it is additive to whatever the
        # quick pass already proposed for this same fingerprint.
        _save_merged_suggestions(suggestion_path, source_hash, candidates, provenance,
                                 keep=lambda entry: True)
    except OSError:
        raise HTTPException(500, "Could not save the editorial run; try again")
    except ValueError as exc:
        raise HTTPException(500, str(exc))
    return {"run_id": run_id, **record}


@router.get("/ai-suggest/status")
def ai_suggest_status(request: Request, profile: str = "default") -> dict:
    """Read-only check of whether `ai_suggest` is usable for a profile: which
    config file (if any) it resolved to, whether `ai_suggest.command` is set
    and well-formed, and whether that command's executable can be located.
    Never shells out to the configured CLI, so this cannot confirm the CLI is
    authenticated or that inference will actually succeed -- only that setup
    looks sane before a transcript is ever sent."""
    _require_valid_profile_name(profile)

    project_root = _project_root(request)
    profile_config_path = cli_mod._resolve_profile_config_path(profile, base_dir=project_root)
    reasons: list[str] = []
    if profile_config_path is None:
        reasons.append(
            f"no profiles/{profile}.yaml or profiles/{profile}.example.yaml found under {project_root}; "
            "reporting built-in defaults, not a saved profile -- check for a typo in the profile name"
        )

    try:
        config = load_config(profile_config_path)
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError) as exc:
        return {
            "profile": profile,
            "profile_config_found": profile_config_path is not None,
            "configured": False,
            "executable_available": False,
            "reasons": [*reasons, f"ai_suggest config is invalid: {exc}"],
        }

    command = config.ai_suggest_command
    configured = command is not None
    if not configured:
        reasons.append("ai_suggest.command is not set for this profile")

    executable_available = False
    if configured:
        executable_available = ai_suggest_mod.command_executable_available(command)
        if not executable_available:
            reasons.append(f"configured command {command[0]!r} was not found on PATH")

    return {
        "profile": profile,
        "profile_config_found": profile_config_path is not None,
        "configured": configured,
        "executable_available": executable_available,
        "reasons": reasons,
    }


@router.get("/episodes/{episode_id}/parts/{part_id}/transcript")
def get_transcript(episode_id: str, part_id: str, request: Request) -> dict:
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    transcript_path = part_dir / "transcript.json"
    if not transcript_path.is_file():
        raise HTTPException(404, "transcript.json not found; run the pipeline first")
    return json.loads(transcript_path.read_text(encoding="utf-8"))


def _part_wav_for_peaks(ref: episodes_mod.ManifestRef, part_dir: Path, part_id: str) -> Optional[Path]:
    wav = part_dir / f"{part_id}.clean.wav"
    if wav.is_file():
        return wav
    manifest, _error = episodes_mod.load_manifest_safe(ref.path)
    if manifest is None:
        return None
    base_dir = ref.path.resolve().parent
    source = next(
        (p for p in manifest.parts if assemble_mod._resolve(p, base_dir).stem == part_id), None
    )
    if source is None:
        return None
    source_path = assemble_mod._resolve(source, base_dir)
    return source_path if source_path.is_file() else None


def _compute_peaks(pcm_bytes: bytes, buckets: int) -> list[list[int]]:
    if not pcm_bytes:
        return [[0, 0] for _ in range(buckets)]
    arr = np.frombuffer(pcm_bytes, dtype="<i2")
    if arr.size == 0:
        return [[0, 0] for _ in range(buckets)]
    peaks: list[list[int]] = []
    for chunk in np.array_split(arr, buckets):
        if chunk.size == 0:
            peaks.append([0, 0])
        else:
            peaks.append([int(chunk.min()), int(chunk.max())])
    return peaks


@router.get("/episodes/{episode_id}/parts/{part_id}/peaks")
def get_peaks(episode_id: str, part_id: str, request: Request, buckets: int = 2000, start: float | None = None, end: float | None = None) -> dict:
    if not 1 <= buckets <= 16000:
        raise HTTPException(422, "buckets must be between 1 and 16000")
    windowed = start is not None or end is not None
    if windowed and (start is None or end is None or not math.isfinite(start) or not math.isfinite(end) or start < 0 or not 0 < end - start <= 120):
        raise HTTPException(422, "waveform window must be finite, non-negative and at most 120 seconds")
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)

    wav = _part_wav_for_peaks(ref, part_dir, part_id)
    if wav is None:
        raise HTTPException(404, "no audio found for part; expected clean audio or the source file")

    config = load_config(None)
    if windowed:
        # Decode the visible interval, not stretched extrema from the overview.
        # No per-position disk caches: scrubbing must not accumulate files.
        audio_duration = probe_mod.probe_audio_format(wav, config)["duration"]
        if end > audio_duration + 0.01:
            raise HTTPException(422, "waveform window exceeds audio duration")
        pcm = ffmpeg_mod.decode_pcm_s16le_mono(wav, config, start=start, duration=end - start)
        return {"buckets": buckets, "peaks": _compute_peaks(pcm, buckets), "start": start, "end": end}
    wav_sha = audit_mod.sha256_of_file(wav)
    cache_path = part_dir / f"peaks.{buckets}.json"
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cached = None
        if cached and cached.get("wav_sha256") == wav_sha and cached.get("buckets") == buckets:
            return cached

    pcm = ffmpeg_mod.decode_pcm_s16le_mono(wav, config)
    peaks = _compute_peaks(pcm, buckets)
    data = {"wav_sha256": wav_sha, "buckets": buckets, "peaks": peaks}
    part_dir.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(data), encoding="utf-8")
    return data


# --- audio qc ---------------------------------------------------------------


def _part_profile_config(project_root: Path, part_dir: Path):
    """The profile config this part was planned with, or the defaults.

    Read-only and defensive: a part whose `plan.json` is missing, damaged or
    names a profile that no longer exists still gets QC, it simply gets it
    against the default targets rather than a 500.
    """
    name = "default"
    plan_path = part_dir / "plan.json"
    try:
        if plan_path.is_file() and not plan_path.is_symlink() and plan_path.stat().st_size <= 64_000_000:
            document = json.loads(plan_path.read_text(encoding="utf-8"))
            candidate = (document.get("profile") or {}).get("name")
            if isinstance(candidate, str) and media_mod._is_safe_segment(candidate):
                name = candidate
    except (OSError, ValueError, AttributeError):
        name = "default"
    try:
        return load_config(cli_mod._resolve_profile_config_path(name, base_dir=project_root))
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError, LoudnessConfigError, OSError, ValueError):
        return load_config(None)


def _qc_targets(config, wav: Path, target_loudness_lufs: float | None,
                max_true_peak_dbtp: float | None) -> dict:
    """The loudness targets this check measures against, and where they came from.

    A mono file is measured by `ebur128` as if it were dual-mono, so the target
    reported (and compared against) is the compensated one -- the same number
    `clean` rendered this part to, which is the voice chain's pair (a profile
    may point the chain somewhere other than the episode master). An explicit
    query parameter is taken exactly as given and switches compensation off:
    the caller already named the number it wants.
    """
    policy = getattr(config, "loudness", None)
    part_target_i, part_target_tp = part_loudness_targets(config)
    channels = None
    try:
        channels = probe_mod.probe_audio_format(wav, config)["channels"]
    except Exception:  # pragma: no cover - an unprobeable file still gets QC
        channels = None
    if target_loudness_lufs is None:
        effective, compensated = effective_loudness_target_i(
            part_target_i, channels=channels,
            dual_mono_compensation=bool(policy.dual_mono_compensation) if policy else False,
        )
    else:
        effective, compensated = float(target_loudness_lufs), False
    return {
        "target_loudness_lufs": effective,
        "max_true_peak_dbtp": float(max_true_peak_dbtp) if max_true_peak_dbtp is not None
        else part_target_tp,
        "loudness_preset": policy.preset if policy else None,
        "dual_mono_compensated": compensated,
    }


def _loudness_target_fields(targets: dict) -> dict:
    """The target line the meter's chart draws, from a `_qc_targets` result.

    The profile's delivery target (dual-mono compensated), never `ebur128`'s
    own -23 LUFS reference. Kept in one place because these four keys are
    written both into the cached payload and back over a cache hit.
    """
    return {
        "target_i": targets["target_loudness_lufs"],
        "target_tp": targets["max_true_peak_dbtp"],
        "loudness_preset": targets["loudness_preset"],
        "dual_mono_compensated": targets["dual_mono_compensated"],
    }


@router.get("/episodes/{episode_id}/parts/{part_id}/qc")
def get_part_qc(
    episode_id: str,
    part_id: str,
    request: Request,
    min_silence_sec: float = 3.0,
    target_loudness_lufs: float | None = None,
    max_true_peak_dbtp: float | None = None,
    variant: str = "source",
) -> dict:
    """Measure loudness/peak/silence for one part's source or export.

    Read-only, and deliberately not `@exclusive_edit`: a full analysis is two
    ffmpeg passes plus a whole-file PCM scan, and holding the episode edit
    lock for that long would 409 every concurrent save or preview. The
    before/after digest comparison below is the consistency guarantee instead.
    """
    if variant not in ("source", "edited"):
        raise HTTPException(422, "QC variant must be source or edited")
    if (not all(math.isfinite(value) for value in
                (min_silence_sec, *(v for v in (target_loudness_lufs, max_true_peak_dbtp) if v is not None)))
            or min_silence_sec <= 0):
        raise HTTPException(422, "QC settings must be finite and minimum silence duration must be positive")
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)

    wav = part_dir / f"{part_id}.edited.wav" if variant == "edited" else _part_wav_for_peaks(ref, part_dir, part_id)
    if variant == "edited" and not wav.is_file():
        raise HTTPException(404, "Edited WAV not found; render the part before checking export QC")
    if wav is None:
        raise HTTPException(404, "no audio found for part; expected clean audio or the source file")

    config = _part_profile_config(project_root, part_dir)
    # Targets come from the part's own profile unless the caller overrode them,
    # so the QC tab checks the episode against the delivery target it was
    # rendered for (preset + true-peak rule) rather than a hardcoded pair.
    targets = _qc_targets(config, wav, target_loudness_lufs, max_true_peak_dbtp)
    try:
        source_hash = audit_mod.sha256_of_file(wav)
        report = qc_mod.measure_qc(
            wav,
            config,
            min_silence_sec=min_silence_sec,
            target_loudness_lufs=targets["target_loudness_lufs"],
            max_true_peak_dbtp=targets["max_true_peak_dbtp"],
        )
        if audit_mod.sha256_of_file(wav) != source_hash:
            raise HTTPException(409, "Audio changed during QC; run the check again")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"QC analysis failed: {exc}") from exc

    result = {**report.to_dict(), **targets,
              "analyzed_audio": {"variant": variant, "filename": wav.name, "sha256": source_hash}}
    if variant == "edited":
        from ..export_freshness import check_export_receipt
        result["render_receipt"] = check_export_receipt(part_dir, part_id, source_hash)
    return result


# --- loudness meter ---------------------------------------------------------


@router.get("/episodes/{episode_id}/parts/{part_id}/loudness")
def get_part_loudness(episode_id: str, part_id: str, request: Request, variant: str = "source") -> dict:
    """EBU R128 loudness over time for one part's source or export (D4).

    One `ebur128` pass, downsampled to at most `loudness.MAX_POINTS` points and
    cached beside the part as `loudness-<variant>.json`, keyed by the sha256 of
    the file it measured: a re-render invalidates it by definition, and nothing
    else can. Read-only and deliberately not `@exclusive_edit`, like the QC and
    joins endpoints -- a whole-file pass must not 409 every concurrent save.
    """
    if variant not in ("source", "edited"):
        raise HTTPException(422, "Loudness variant must be source or edited")
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)

    wav = part_dir / f"{part_id}.edited.wav" if variant == "edited" else _part_wav_for_peaks(ref, part_dir, part_id)
    if variant == "edited" and not wav.is_file():
        raise HTTPException(404, "Edited WAV not found; render the part before measuring its loudness")
    if wav is None:
        raise HTTPException(404, "no audio found for part; expected clean audio or the source file")
    # Symlinks are refused here for the same reason every other reader refuses
    # them: the path is derived from a URL segment, and a link inside the
    # project would let it measure (and cache) a file outside it.
    if wav.is_symlink() or part_dir.is_symlink():
        raise HTTPException(400, "Part audio must not be a symbolic link")

    sha = audit_mod.sha256_of_file(wav)
    cache_path = part_dir / f"loudness-{variant}.json"
    cached = None
    if cache_path.is_file() and not cache_path.is_symlink():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
        if not (isinstance(cached, dict) and cached.get("sha256") == sha
                and cached.get("variant") == variant):
            cached = None

    config = _part_profile_config(project_root, part_dir)
    if cached is not None:
        # The measurement is a property of the file and keyed by its sha; the
        # target line is a property of the *profile*, which can change without
        # the audio changing. Re-resolve it on every answer so a profile edit
        # is not hidden behind a cache hit (the measurement itself is reused).
        return {**cached, **_loudness_target_fields(_qc_targets(config, wav, None, None))}
    try:
        series = loudness_mod.measure_loudness_series(wav, config)
    except (ffmpeg_mod.FFmpegError, OSError, ValueError) as exc:
        raise HTTPException(500, f"Loudness measurement failed: {exc}") from None
    if audit_mod.sha256_of_file(wav) != sha:
        raise HTTPException(409, "Audio changed during the loudness pass; run the check again")

    payload = {
        **series.to_dict(),
        "variant": variant,
        "filename": wav.name,
        "sha256": sha,
        **_loudness_target_fields(_qc_targets(config, wav, None, None)),
    }
    try:
        cache_path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:  # pragma: no cover - a read-only project still gets its answer
        pass
    return payload


# --- splice joins -----------------------------------------------------------


@router.get("/episodes/{episode_id}/parts/{part_id}/joins")
def get_part_joins(episode_id: str, part_id: str, request: Request) -> dict:
    """The joins the last render recorded, with their measured scores.

    Read-only and deliberately not `@exclusive_edit`, like the QC endpoint:
    the editor's QC tab fetches it on mount and must not block a running job.
    Source of truth is `receipt.json`, so what this returns is what was
    actually rendered and measured, never a fresh analysis of the draft --
    use `POST .../editor/joins` for that.
    """
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    receipt_path = part_dir / "receipt.json"
    if not receipt_path.is_file() or receipt_path.is_symlink():
        raise HTTPException(404, "No render receipt for this part yet; render it before reading its joins")
    try:
        if receipt_path.stat().st_size > 8_000_000:
            raise HTTPException(422, "Receipt is too large to read")
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except HTTPException:
        raise
    except (OSError, ValueError):
        raise HTTPException(422, "Receipt cannot be read") from None
    if not isinstance(receipt, dict) or not isinstance(receipt.get("joins"), list):
        raise HTTPException(404, "The last render of this part recorded no joins")
    joins = [entry for entry in receipt["joins"] if isinstance(entry, dict)]
    splice = receipt.get("splice") if isinstance(receipt.get("splice"), dict) else {}
    return {
        "joins": joins,
        "splice": splice,
        "listen": [entry.get("cut_id") for entry in joins
                   if entry.get("flags") or (isinstance(entry.get("score"), (int, float)) and entry["score"] < 0.6)],
        "created": receipt.get("created"),
    }


# --- cut list ---------------------------------------------------------------


@router.get("/episodes/{episode_id}/parts/{part_id}/cutlist")
def get_part_cutlist(episode_id: str, part_id: str, request: Request, format: str = "json"):
    """The enabled removals of this part, as JSON rows or a CMX3600 EDL.

    Read-only and deliberately not `@exclusive_edit`, like QC and Joins: it
    reads `plan.json` once and analyses the joins the way a render would, so
    holding the episode lock for the length of that analysis would 409 every
    concurrent save for no benefit. What it reports is the *saved* plan, never
    an unsaved draft -- a cut list a human hands to another tool has to name a
    revision that exists on disk.
    """
    if format not in ("json", "edl"):
        raise HTTPException(422, "cut list format must be json or edl")
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    plan_path = part_dir / "plan.json"
    if not plan_path.is_file():
        raise HTTPException(404, "plan.json not found; run the pipeline first")
    try:
        plan = plan_mod.load_plan(plan_path)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, f"plan.json cannot be read: {exc}") from None

    audio = part_dir / f"{part_id}.clean.wav"
    profile = plan.profile.name or "default"
    _require_valid_profile_name(profile)
    try:
        config = load_config(cli_mod._resolve_profile_config_path(profile, base_dir=project_root))
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError) as exc:
        raise HTTPException(400, f"invalid config for profile {profile!r}: {exc}") from None

    transcript = None
    transcript_path = part_dir / "transcript.json"
    if transcript_path.is_file() and not transcript_path.is_symlink() and transcript_path.stat().st_size <= 64_000_000:
        try:
            transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            transcript = None

    rows = cutlist_mod.cutlist_rows(plan, audio if audio.is_file() else None, transcript, config)
    filename = f"{part_id}.cutlist.{'edl' if format == 'edl' else 'json'}"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"}
    if format == "edl":
        return PlainTextResponse(cutlist_mod.render_edl(plan, rows, part_id), headers=headers)
    return JSONResponse({"part": part_id, "revision": audit_mod.sha256_of_file(plan_path),
                         "fps": cutlist_mod.EDL_FPS, "cuts": rows}, headers=headers)


# --- clips ------------------------------------------------------------------


@router.get("/episodes/{episode_id}/parts/{part_id}/clips")
def get_clips(episode_id: str, part_id: str, request: Request) -> dict:
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)
    clips_path = part_dir / "clips.json"
    if not clips_path.is_file():
        raise HTTPException(404, "clips.json not found; run clips first")
    data = json.loads(clips_path.read_text(encoding="utf-8"))
    clips_dir = part_dir / "clips"
    for candidate in data.get("candidates", []):
        raw_id = str(candidate.get("id", ""))
        match = re.search(r"(?:clip-)?0*(\d+)$", raw_id)
        rank = match.group(1) if match else raw_id
        mp3 = clips_dir / f"{rank}.mp3"
        srt = clips_dir / f"{rank}.srt"
        candidate["rendered"] = {
            "mp3": media_mod.to_media_url(project_root, mp3) if mp3.is_file() else None,
            "srt": media_mod.to_media_url(project_root, srt) if srt.is_file() else None,
        }
    return data


class ClipsRequest(BaseModel):
    render: bool = False


@router.post("/episodes/{episode_id}/parts/{part_id}/clips")
def post_clips(episode_id: str, part_id: str, body: ClipsRequest, request: Request) -> dict:
    project_root = _project_root(request)
    job_manager = _job_manager(request)
    ref = _ref_or_404(project_root, episode_id)
    part_dir = _part_dir_or_404(project_root, episode_id, ref, part_id)

    transcript_path = part_dir / "transcript.json"
    if not transcript_path.is_file():
        raise HTTPException(404, "transcript.json not found; run the pipeline first")

    audio_path = _part_wav_for_peaks(ref, part_dir, part_id)

    config = load_config(None)
    try:
        job = job_manager.submit_clips(
            episode_id=episode_id,
            part_id=part_id,
            part_dir=part_dir,
            config=config,
            out_dir=project_root / "out",
            render=body.render,
            audio_path=audio_path,
        )
    except EpisodeDeletingError:
        raise HTTPException(409, "cannot start clip generation: episode is being deleted")
    except EpisodeBusyError:
        raise HTTPException(409, "a job is already running for this episode")
    return job.to_dict()


# --- deliverables ------------------------------------------------------------------


@router.get("/episodes/{episode_id}/deliverables")
def get_deliverables(episode_id: str, request: Request) -> dict:
    project_root = _project_root(request)
    ref = _ref_or_404(project_root, episode_id)
    manifest, error = episodes_mod.load_manifest_safe(ref.path)
    if manifest is None:
        raise HTTPException(422, f"manifest invalid: {error}")

    episode_root, _report_path, parts_dir = episodes_mod.episode_paths(project_root, episode_id)
    stem = f"ep{manifest.episode:02d}"
    ep_dir = episode_root / stem
    base_dir = ref.path.resolve().parent

    def url(path: Path) -> Optional[str]:
        return media_mod.to_media_url(project_root, path) if path.is_file() else None

    parts_out = []
    split_parts = []
    for part_str in manifest.parts:
        part_stem = assemble_mod._resolve(part_str, base_dir).stem
        part_dir = parts_dir / part_stem
        edited = part_dir / f"{part_stem}.edited.wav"
        split_parts.append(run_mod.read_part_splits(part_dir, edited))
        clips_dir = part_dir / "clips"
        clip_files = []
        if clips_dir.is_dir():
            for mp3 in sorted(clips_dir.glob("*.mp3")):
                srt = mp3.with_suffix(".srt")
                clip_files.append({"mp3": url(mp3), "srt": url(srt)})
        parts_out.append({"part": part_stem, "edited_wav": url(edited), "clips": clip_files})

    episodes_out = []
    for episode in run_mod.episode_ranges(manifest, split_parts):
        episode_stem = f"ep{episode.episode:02d}"
        episode_dir = episode_root / episode_stem
        receipt_path = episode_dir / "receipt.json"
        duration: Optional[float] = None
        if receipt_path.is_file():
            try:
                duration = json.loads(receipt_path.read_text(encoding="utf-8")).get("duration")
            except (OSError, ValueError):
                duration = None
        episodes_out.append({
            "episode": episode.episode,
            "title": episode.title,
            "mp3": url(episode_dir / f"{episode_stem}.mp3"),
            "receipt": url(receipt_path),
            "chapters_json": url(episode_dir / "chapters.json"),
            "duration": duration,
        })

    # `final_mp3` stays the first episode's MP3: a manifest without splits
    # produces exactly the one file it always did, and a reader that predates
    # Part E2 keeps working against a split project too.
    first = episodes_out[0] if episodes_out else None
    return {
        "final_mp3": (first["mp3"] if first else None) or url(ep_dir / f"{stem}.mp3"),
        "chapters_json": (first["chapters_json"] if first else None) or url(ep_dir / "chapters.json"),
        "receipt": (first["receipt"] if first else None) or url(ep_dir / "receipt.json"),
        "episodes": episodes_out,
        "parts": parts_out,
    }


# --- media ------------------------------------------------------------------


@router.get("/media/{episode_id}/{rel_path:path}")
def get_media(episode_id: str, rel_path: str, request: Request):
    project_root = _project_root(request)
    target = media_mod.resolve_media_path(project_root, episode_id, rel_path)
    if target is None:
        raise HTTPException(404, "file not found")

    file_size = target.stat().st_size
    content_type = media_mod.guess_content_type(target)
    byte_range = media_mod.parse_range_header(request.headers.get("range"), file_size)

    if byte_range is None:
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(file_size)}
        return StreamingResponse(media_mod.iter_file_range(target, 0, file_size - 1), media_type=content_type, headers=headers)

    start, end = byte_range
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Content-Length": str(end - start + 1),
    }
    return StreamingResponse(
        media_mod.iter_file_range(target, start, end), status_code=206, media_type=content_type, headers=headers,
    )
