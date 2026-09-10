"""Revision-checked editing and isolated previews using the production renderer."""
from __future__ import annotations

import hashlib
import os
import tempfile
import re
import math
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import autopilot as autopilot_mod
from ..apply import apply_plan
from ..audit import audit_plan, sha256_of_file
from ..cli import _resolve_profile_config_path
from ..config import AISuggestConfigError, AutopilotConfigError, load_config
from ..ffmpeg import run_ffmpeg
from ..plan import EditPlan, PlanItem, RenderSettings, plan_document, save_plan_with_history
from .edit_guard import exclusive_edit
from .media import _is_safe_segment
from .routes import _part_dir_or_404, _ref_or_404, _require_valid_profile_name, generate_ai_suggestions

router = APIRouter(prefix="/api/episodes/{episode_id}/parts/{part_id}/editor")


class Draft(BaseModel):
    revision: str
    items: list[PlanItem] = Field(max_length=20000)
    render: RenderSettings | None = None


class SplicePreviewRequest(BaseModel):
    revision: str
    cut_id: str | None = None
    start: float | None = None
    end: float | None = None
    pre_roll_s: float = Field(default=1.5, ge=0.1, le=5, allow_inf_nan=False)
    post_roll_s: float = Field(default=1.5, ge=0.1, le=5, allow_inf_nan=False)
    mode: Literal["cut", "original"] = "cut"
    crossfade_ms: int | None = Field(default=None, ge=0)
    crossfade_curve: Literal["tri", "qsin", "esin", "log", "hsin"] = "tri"
    items: list[PlanItem] | None = Field(default=None, max_length=20000)


class AutopilotRequest(BaseModel):
    revision: str
    profile: str = "default"
    run_ai: bool = False


class DeclinedRequest(BaseModel):
    revision: str
    declined: list[str] = Field(max_length=autopilot_mod.MAX_DECLINED)


# Auditioning is the editor's main loop, and the source WAV of a one-hour part
# runs to hundreds of megabytes: re-hashing it on every A/B press (inside the
# episode edit lock) would dominate the request. (path, mtime, size) is the
# same triple every build system trusts, and any write to the file changes it.
_DIGEST_CACHE_LIMIT = 64
_DIGEST_CACHE: OrderedDict[tuple[str, int, int], str] = OrderedDict()


def _source_digest(path: Path) -> str:
    """`sha256_of_file`, memoized on (path, mtime_ns, size)."""
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    digest = _DIGEST_CACHE.get(key)
    if digest is None:
        digest = sha256_of_file(path)
        _DIGEST_CACHE[key] = digest
        while len(_DIGEST_CACHE) > _DIGEST_CACHE_LIMIT:
            _DIGEST_CACHE.popitem(last=False)
    else:
        _DIGEST_CACHE.move_to_end(key)
    return digest


def _paths(request: Request, episode_id: str, part_id: str):
    if not all(_is_safe_segment(value) for value in (episode_id, part_id)):
        raise HTTPException(400, "Unsafe episode or part identifier")
    root = request.app.state.project_root
    ref = _ref_or_404(root, episode_id)
    directory = _part_dir_or_404(root, episode_id, ref, part_id)
    plan_path = directory / "plan.json"
    audio_path = directory / f"{part_id}.clean.wav"
    if not plan_path.is_file() or not audio_path.is_file():
        raise HTTPException(404, "Run the episode first to prepare its audio and edit plan.")
    return plan_path, audio_path


def _read(path: Path):
    raw = path.read_bytes()
    return EditPlan.model_validate_json(raw), hashlib.sha256(raw).hexdigest()


def _candidate(path: Path, audio: Path, body: Draft):
    plan, revision = _read(path)
    if body.revision != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before saving; your draft has not been saved.")
    if len({item.id for item in body.items}) != len(body.items):
        raise HTTPException(422, "Edit identifiers must be unique.")
    plan.items = body.items
    if body.render is not None:
        plan.render = body.render
    result = audit_plan(plan, audio)
    if not result.ok:
        raise HTTPException(422, result.errors)
    return plan


def _dump_items(items: list[PlanItem]) -> list[dict]:
    data = [item.model_dump(mode="json") for item in items]
    for item in data:
        for key in ("gain_db", "fade_in_s", "fade_out_s", "confidence"):
            if item.get(key) is None:
                item.pop(key, None)
    return data


def _dump_plan(plan: EditPlan) -> dict:
    return plan_document(plan)


@router.get("")
@exclusive_edit
def get_editor(episode_id: str, part_id: str, request: Request):
    path, _audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    return {"plan": _dump_plan(plan), "revision": revision}


def _history_plan(path: Path, revision: str) -> EditPlan:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise HTTPException(404, "Saved version not found")
    if path.stat().st_size > 4_000_000:
        raise HTTPException(422, "Saved version is too large")
    try:
        plan, actual = _read(path)
    except (ValueError, OSError):
        raise HTTPException(422, "Saved version cannot be read") from None
    if actual != revision:
        raise HTTPException(422, "Saved version failed its integrity check")
    return plan


@router.get("/history")
@exclusive_edit
def list_history(episode_id: str, part_id: str, request: Request, offset: int = Query(0, ge=0), drafts: bool = False):
    path, _audio = _paths(request, episode_id, part_id)
    current, revision = _read(path)
    folder = path.parent / ("editor-drafts" if drafts else "editor-history")
    if folder.is_symlink():
        raise HTTPException(400, "History directory must not be a symbolic link")
    entries = sorted((entry for entry in folder.glob("*.json")
                      if re.fullmatch(r"[0-9a-f]{64}", entry.stem) and entry.is_file() and not entry.is_symlink()),
                     key=lambda entry: (entry.stat().st_mtime_ns, entry.name), reverse=True)
    versions = []
    for entry in entries[offset:offset + 20]:
        info = {"revision": entry.stem, "archived_at": datetime.fromtimestamp(entry.stat().st_mtime, timezone.utc).isoformat(),
                "compatible": False, "readable": False, "edits": None}
        try:
            plan = _history_plan(entry, entry.stem)
            info.update(readable=True, compatible=plan.source.sha256 == current.source.sha256,
                        edits=sum(item.enabled and item.kind in ("cut", "filler", "repeat") for item in plan.items))
        except HTTPException:
            pass  # One damaged archive must not hide other recoverable versions.
        versions.append(info)
    return {"revision": revision, "versions": versions, "has_more": offset + 20 < len(entries)}


@router.get("/history/{version}")
@exclusive_edit
def load_history(episode_id: str, part_id: str, version: str, revision: str, request: Request, drafts: bool = False):
    if not re.fullmatch(r"[0-9a-f]{64}", version):
        raise HTTPException(400, "Invalid saved version identifier")
    path, audio = _paths(request, episode_id, part_id)
    current, actual = _read(path)
    if actual != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before restoring a version.")
    archived = _history_plan(path.parent / ("editor-drafts" if drafts else "editor-history") / f"{version}.json", version)
    if archived.source.sha256 != current.source.sha256:
        raise HTTPException(409, "Saved version belongs to different source audio")
    # Restore decisions only; keep current source, profile and render settings.
    # A draft may deliberately be incomplete or exceed the removal budget.
    # Preserve it for repair; normal preview/save will still perform the audit.
    candidate = archived if drafts else _candidate(path, audio, Draft(revision=revision, items=archived.items))
    return {"items": _dump_items(candidate.items), "revision": actual}


@router.put("/draft-backups")
@exclusive_edit
def backup_draft(episode_id: str, part_id: str, body: Draft, request: Request):
    path, _audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    if revision != body.revision:
        raise HTTPException(409, "The saved plan changed; the local draft is preserved but was not backed up to the project")
    if len({item.id for item in body.items}) != len(body.items) or any(not math.isfinite(value) for item in body.items for value in (item.start, item.end)):
        raise HTTPException(422, "Draft requires unique edit identifiers and finite timestamps")
    plan.items = body.items
    raw = plan.model_dump_json(by_alias=True).encode("utf-8")
    if len(raw) > 4_000_000:
        raise HTTPException(413, "Draft exceeds the 4 MB backup limit")
    folder = path.parent / "editor-drafts"
    if folder.is_symlink():
        raise HTTPException(400, "Draft directory must not be a symbolic link")
    folder.mkdir(exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    destination = folder / f"{digest}.json"
    if destination.exists():
        _history_plan(destination, digest)
        return {"revision": digest}
    existing = [file for file in folder.glob("*.json") if file.is_file()]
    if len(existing) >= 1000 or sum(file.stat().st_size for file in existing) + len(raw) > 256_000_000:
        raise HTTPException(507, "Project draft backups reached their 1000-version/256 MB limit; archive old backups before continuing")
    fd, name = tempfile.mkstemp(prefix=".draft-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, destination)
    except OSError:
        raise HTTPException(500, "Could not write project draft backup; keep the local draft and retry") from None
    finally:
        Path(name).unlink(missing_ok=True)
    return {"revision": digest}


def _write_plan(path: Path, previous_revision: str, plan: EditPlan) -> tuple[dict, str]:
    """`plan.save_plan_with_history` with its refusals mapped to HTTP status.

    The write itself lives in `plan.py` so the CLI's `autopilot` command
    leaves the same undo point without importing the server.
    """
    try:
        return save_plan_with_history(path, previous_revision, plan)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.put("")
@exclusive_edit
def save_editor(episode_id: str, part_id: str, body: Draft, request: Request):
    path, audio = _paths(request, episode_id, part_id)
    plan = _candidate(path, audio, body)
    data, revision = _write_plan(path, body.revision, plan)
    return {"plan": data, "revision": revision}


@router.post("/autopilot")
@exclusive_edit
def run_autopilot_endpoint(episode_id: str, part_id: str, body: AutopilotRequest, request: Request):
    """Tier this part's proposals and save the result in one revision-checked step.

    `run_ai` false (the default) reuses the archived suggestions for the
    current source/transcript/profile fingerprint, so the button never spends
    an AI call; true runs the proposer and reviewers through exactly the
    Review page's path. Nothing is written unless `run_autopilot` produced a
    plan that passes `audit_plan`."""
    path, audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    if body.revision != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before running autopilot; nothing was saved.")

    _require_valid_profile_name(body.profile)
    part_dir = path.parent
    try:
        config = load_config(_resolve_profile_config_path(body.profile, base_dir=request.app.state.project_root))
    except (AISuggestConfigError, AutopilotConfigError) as exc:
        raise HTTPException(400, f"invalid config for profile {body.profile!r}: {exc}")
    if config.autopilot.mode == "off":
        raise HTTPException(400, "autopilot is off for this profile; set autopilot.mode to review, assist or full")

    transcript_path = part_dir / "transcript.json"
    if body.run_ai:
        if not config.ai_suggest_command:
            raise HTTPException(400, "ai_suggest is not configured for this profile; set ai_suggest.command")
        if not transcript_path.is_file():
            raise HTTPException(404, "transcript.json not found; run the pipeline first")
        suggestions = generate_ai_suggestions(part_dir, body.profile, config, path, transcript_path, audio)["suggestions"]
    else:
        suggestions = autopilot_mod.load_archived_suggestions(part_dir, body.profile, plan.source.sha256)

    # A skipped candidate stays skipped: the declined set of the previous
    # record is an input to every later run, not something a rerun clears.
    declined = set(autopilot_mod.record_declined(autopilot_mod.read_record(part_dir)))
    try:
        result = autopilot_mod.run_autopilot(plan, audio, config, suggestions, declined=declined)
    except autopilot_mod.AutopilotError as exc:
        raise HTTPException(422, str(exc))

    data, new_revision = _write_plan(path, revision, result.plan)
    try:
        autopilot_mod.write_record(part_dir, result.record)
    except OSError:
        raise HTTPException(500, "Plan was saved but the autopilot record could not be written") from None
    return {"plan": data, "revision": new_revision, "autopilot": result.record}


@router.get("/autopilot")
def get_autopilot(episode_id: str, part_id: str, request: Request):
    """Read-only, and deliberately *not* `@exclusive_edit`: the Queue tab
    fetches this on mount, and taking the episode edit lock would 409 for the
    whole duration of any running job. `read_record` is already defensive."""
    path, _audio = _paths(request, episode_id, part_id)
    record = autopilot_mod.read_record(path.parent)
    if record is None:
        raise HTTPException(404, "No autopilot run recorded for this part yet")
    return record


@router.patch("/autopilot/declined")
@exclusive_edit
def patch_autopilot_declined(episode_id: str, part_id: str, body: DeclinedRequest, request: Request):
    """Persist the queue's declined set for this part.

    "Skip" has to outlive the browser session: a pipeline rerun that re-tiers
    the same proposal must not quietly re-enable something the human refused.
    Only the record changes -- plan.json is never touched here -- so declining
    is safe while a draft is unsaved, and the revision check only guards
    against writing a decline against a plan the human is no longer looking at.
    """
    path, _audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    if body.revision != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before skipping; nothing was saved.")
    invalid = [key for key in body.declined if not autopilot_mod.is_declined_key(key)]
    if invalid:
        raise HTTPException(422, f"Declined entries must be plan item ids or ai:<start>-<end> ranges: {invalid[:5]}")

    part_dir = path.parent
    record = autopilot_mod.read_record(part_dir) or autopilot_mod.empty_record(plan.source.sha256)
    record["declined"] = autopilot_mod.normalize_declined(body.declined)
    try:
        autopilot_mod.write_record(part_dir, record)
    except OSError:
        raise HTTPException(500, "The declined list could not be written") from None
    return record


@router.post("/preview")
@exclusive_edit
def preview_editor(episode_id: str, part_id: str, body: Draft, request: Request):
    path, audio = _paths(request, episode_id, part_id)
    plan = _candidate(path, audio, body)
    config = load_config(_resolve_profile_config_path(plan.profile.name, base_dir=request.app.state.project_root))
    temporary = tempfile.TemporaryDirectory(prefix="podcast-preview-")
    try:
        rendered = apply_plan(plan, audio, Path(temporary.name), config)
    except Exception:
        temporary.cleanup()
        raise
    return FileResponse(
        rendered, media_type="audio/wav", filename=f"{part_id}-preview.wav",
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(temporary.cleanup),
    )


@router.post("/splice-preview")
@exclusive_edit
def preview_splice(episode_id: str, part_id: str, body: SplicePreviewRequest, request: Request):
    path, audio = _paths(request, episode_id, part_id)
    plan, current_rev = _read(path)
    if body.revision != current_rev:
        raise HTTPException(409, "The plan changed in another session. Reload before auditioning; your draft has not been saved.")
    if _source_digest(audio) != plan.source.sha256:
        raise HTTPException(409, "Source audio changed since this plan was created; review the source before auditioning")

    if body.cut_id:
        items = body.items if body.items is not None else plan.items
        item = next((it for it in items if it.id == body.cut_id), None)
        if not item:
            raise HTTPException(404, f"Cut {body.cut_id!r} not found in plan")
        start, end = item.start, item.end
    elif body.start is not None and body.end is not None:
        start, end = float(body.start), float(body.end)
    else:
        raise HTTPException(422, "Either cut_id or both start and end must be specified")

    if not (math.isfinite(start) and math.isfinite(end)):
        raise HTTPException(422, "start and end must be finite numbers")
    if start < 0 or end > plan.source.duration or end < start:
        raise HTTPException(422, f"Range [{start}, {end}] is out of bounds [0, {plan.source.duration}]")

    pre_roll = body.pre_roll_s
    post_roll = body.post_roll_s
    window_start = max(0.0, start - pre_roll)
    window_end = min(plan.source.duration, end + post_roll)

    if window_end <= window_start:
        raise HTTPException(422, "Audition window duration must be greater than zero")

    temporary = tempfile.TemporaryDirectory(prefix="podcast-splice-")
    output_path = Path(temporary.name) / f"{part_id}-splice.wav"
    config = load_config(_resolve_profile_config_path(plan.profile.name, base_dir=request.app.state.project_root))

    try:
        if body.mode == "original":
            dur = max(0.001, window_end - window_start)
            args = [
                "-ss", f"{window_start:.6f}",
                "-t", f"{dur:.6f}",
                "-i", str(audio),
                "-c:a", "pcm_s16le",
                str(output_path),
            ]
            run_ffmpeg(args, config)
        else:
            left_dur = start - window_start
            right_dur = window_end - end
            if left_dur < 0.005 and right_dur < 0.005:
                raise HTTPException(422, "Cut occupies the entire audition window")
            elif left_dur < 0.005:
                dur = max(0.001, window_end - end)
                args = [
                    "-ss", f"{end:.6f}",
                    "-t", f"{dur:.6f}",
                    "-i", str(audio),
                    "-c:a", "pcm_s16le",
                    str(output_path),
                ]
                run_ffmpeg(args, config)
            elif right_dur < 0.005:
                dur = max(0.001, start - window_start)
                args = [
                    "-ss", f"{window_start:.6f}",
                    "-t", f"{dur:.6f}",
                    "-i", str(audio),
                    "-c:a", "pcm_s16le",
                    str(output_path),
                ]
                run_ffmpeg(args, config)
            else:
                xf_ms = body.crossfade_ms if body.crossfade_ms is not None else plan.render.crossfade_ms
                xf_s = xf_ms / 1000.0
                d = max(0.001, min(xf_s, left_dur / 2, right_dur / 2))
                curve = body.crossfade_curve
                if xf_ms == 0:
                    filtergraph = (
                        f"[0:a]atrim=start={window_start:.6f}:end={start:.6f},asetpts=PTS-STARTPTS[left];"
                        f"[0:a]atrim=start={end:.6f}:end={window_end:.6f},asetpts=PTS-STARTPTS[right];"
                        f"[left][right]concat=n=2:v=0:a=1[out]"
                    )
                else:
                    filtergraph = (
                        f"[0:a]atrim=start={window_start:.6f}:end={start:.6f},asetpts=PTS-STARTPTS[left];"
                        f"[0:a]atrim=start={end:.6f}:end={window_end:.6f},asetpts=PTS-STARTPTS[right];"
                        f"[left][right]acrossfade=d={d:.6f}:c1={curve}:c2={curve}[out]"
                    )
                args = [
                    "-i", str(audio),
                    "-filter_complex", filtergraph,
                    "-map", "[out]",
                    "-c:a", "pcm_s16le",
                    str(output_path),
                ]
                run_ffmpeg(args, config)
    except Exception:
        temporary.cleanup()
        raise

    return FileResponse(
        output_path,
        media_type="audio/wav",
        filename=f"{part_id}-splice-{body.mode}.wav",
        headers={
            "Cache-Control": "no-store",
            "X-Audition-Mode": body.mode,
            "X-Audition-Window-Start": f"{window_start:.3f}",
            "X-Audition-Window-End": f"{window_end:.3f}",
        },
        background=BackgroundTask(temporary.cleanup),
    )
