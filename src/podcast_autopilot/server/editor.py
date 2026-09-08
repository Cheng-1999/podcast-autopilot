"""Revision-checked editing and isolated previews using the production renderer."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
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


@router.put("")
@exclusive_edit
def save_editor(episode_id: str, part_id: str, body: Draft, request: Request):
    path, audio = _paths(request, episode_id, part_id)
    plan = _candidate(path, audio, body)
    raw = plan.model_dump_json(by_alias=True, indent=2).encode("utf-8")
    # Save the previous revision before atomically replacing the working plan.
    history = path.parent / "editor-history"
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
