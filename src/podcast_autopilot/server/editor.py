"""Revision-checked editing and isolated previews using the production renderer."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import re
import math
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from ..apply import apply_plan
from ..audit import audit_plan
from ..cli import _resolve_profile_config_path
from ..config import load_config
from ..plan import EditPlan, PlanItem
from .edit_guard import exclusive_edit
from .media import _is_safe_segment
from .routes import _part_dir_or_404, _ref_or_404

router = APIRouter(prefix="/api/episodes/{episode_id}/parts/{part_id}/editor")


class Draft(BaseModel):
    revision: str
    items: list[PlanItem] = Field(max_length=20000)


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
    result = audit_plan(plan, audio)
    if not result.ok:
        raise HTTPException(422, result.errors)
    return plan


@router.get("")
@exclusive_edit
def get_editor(episode_id: str, part_id: str, request: Request):
    path, _audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    return {"plan": plan.model_dump(by_alias=True), "revision": revision}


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
    return {"items": [item.model_dump() for item in candidate.items], "revision": actual}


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


@router.put("")
@exclusive_edit
def save_editor(episode_id: str, part_id: str, body: Draft, request: Request):
    path, audio = _paths(request, episode_id, part_id)
    plan = _candidate(path, audio, body)
    raw = plan.model_dump_json(by_alias=True, indent=2).encode("utf-8")
    # Save the previous revision before atomically replacing the working plan.
    history = path.parent / "editor-history"
    if history.is_symlink():
        raise HTTPException(400, "History directory must not be a symbolic link")
    history.mkdir(exist_ok=True)
    previous = history / f"{body.revision}.json"
    if not previous.exists():
        previous.write_bytes(path.read_bytes())
    fd, name = tempfile.mkstemp(prefix=".editor-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return {"plan": json.loads(raw), "revision": hashlib.sha256(raw).hexdigest()}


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
