"""Revision-checked editing and isolated previews using the production renderer."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import re
import math
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import ai_editorial as ai_editorial_mod
from .. import autopilot as autopilot_mod
from .. import splice as splice_mod
from ..apply import apply_plan
from ..audit import audit_plan, sha256_of_file
from ..cli import _resolve_profile_config_path
from ..config import AISuggestConfigError, AutopilotConfigError, SpliceConfigError, load_config
from ..ffmpeg import run_ffmpeg
from ..plan import (
    EditPlan,
    MigrationError,
    PlanItem,
    RenderSettings,
    SplitPoint,
    migrate_plan,
    plan_document,
    save_plan_with_history,
    strip_optional_item_fields,
)
from ..run import source_info_for
from ..transcribe import load_transcript
from .edit_guard import exclusive_edit
from .jobs import EpisodeBusyError, EpisodeDeletingError, RenderBusyError
from .media import _is_safe_segment
from . import episodes as episodes_mod
from .routes import (
    _part_dir_or_404,
    _ref_or_404,
    _require_valid_profile_name,
    generate_ai_suggestions,
    run_editorial_pass,
)
from .suggestion_runs import read_run

router = APIRouter(prefix="/api/episodes/{episode_id}/parts/{part_id}/editor")


# Cross-session undo (D3). The editor's in-memory undo stack is deeper than
# this; what a project backup carries is the part of it worth surviving a
# reload, bounded so one draft cannot grow without limit inside the existing
# 4 MB snapshot. Newest wins on both sides: `past[-1]` is the next Undo and
# `future[0]` the next Redo.
DRAFT_HISTORY_PAST = 30
DRAFT_HISTORY_FUTURE = 10
# What the *parser* will look at before the bounds above are applied. A client
# that sends more simply has the surplus dropped; this only stops an unbounded
# document from being materialised on its way to being truncated.
DRAFT_HISTORY_PARSE_LIMIT = 200
# And how long any one snapshot may be: the same cap `Draft.items` carries. A
# stack of 200 unbounded snapshots would be materialised as pydantic models --
# hundreds of MB -- on its way to the 4 MB body check in `backup_draft`, which
# only runs once the whole document has been parsed and re-serialised.
DRAFT_HISTORY_ITEM_LIMIT = 20000
_Snapshot = Annotated[list[PlanItem], Field(max_length=DRAFT_HISTORY_ITEM_LIMIT)]
# The backup snapshot's own ceiling, checked twice: once on the declared body
# size before anything is materialised, and once on the bytes actually written.
DRAFT_BACKUP_MAX_BYTES = 4_000_000


def _refuse_oversized_backup(request: Request) -> None:
    """413 on the declared size, before the body is validated into models.

    The size check inside the handler runs on the serialised snapshot, which is
    only reachable once every item and history snapshot has been validated: a
    client that sends a 200-snapshot history would be refused *after* paying
    for it. `content-length` states the same limit ahead of that cost. (The
    JSON itself is still decoded by the framework first; the bound that matters
    is `DRAFT_HISTORY_ITEM_LIMIT` plus this one, not the raw parse.)
    """
    declared = request.headers.get("content-length")
    try:
        length = int(declared) if declared is not None else 0
    except ValueError:
        length = 0
    if length > DRAFT_BACKUP_MAX_BYTES:
        raise HTTPException(413, "Draft exceeds the 4 MB backup limit")


class DraftHistory(BaseModel):
    """An editor undo stack, as snapshots of the item list.

    Deliberately the same `PlanItem` shape as the draft itself: a restored
    snapshot has to be assignable straight back into the editor, and a history
    entry in some other shape could not be audited or previewed.
    """

    past: list[_Snapshot] = Field(default_factory=list, max_length=DRAFT_HISTORY_PARSE_LIMIT)
    future: list[_Snapshot] = Field(default_factory=list, max_length=DRAFT_HISTORY_PARSE_LIMIT)


class Draft(BaseModel):
    revision: str
    items: list[PlanItem] = Field(max_length=20000)
    render: RenderSettings | None = None
    # Episode boundaries (Part E2). `None` means "the draft is not carrying
    # splits" and leaves the saved plan's own splits alone; an empty list
    # clears them. A client that predates splitting therefore never loses the
    # splits another session added.
    splits: list[SplitPoint] | None = Field(default=None, max_length=2000)
    history: DraftHistory | None = None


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


class EditorialRequest(BaseModel):
    revision: str
    profile: str = "default"
    style: Literal["minimal", "natural", "tight"] = ai_editorial_mod.DEFAULT_STYLE


class ExportRequest(BaseModel):
    revision: str


class MigrateRequest(BaseModel):
    """Which saved plan to carry onto the current clean WAV (Part F3).

    `revision` is optional because migration is a repair for a part whose plan
    and audio have already drifted apart, and a caller reaching for it may
    never have been able to open the plan in the editor. When it *is* sent it
    is enforced like every other write: a mismatch is a 409 and nothing is
    written, so `{"from_revision": <something older>}` can no longer quietly
    replace a save the caller has not seen (Part F review M4).
    """

    from_revision: str | None = None
    revision: str | None = None
    profile: str = "default"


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


def _manifest_episode(request: Request, episode_id: str) -> int | None:
    """The manifest's own episode number, or None when it cannot be read.

    `audit_plan` uses it to refuse a split that claims a number already taken
    (the manifest's or another split's) -- two episodes writing to one
    `ep<NN>/ep<NN>.mp3`. A manifest that will not parse is not this endpoint's
    error to raise (the plan gate must stay usable while a manifest is being
    repaired), so the check simply degrades to the split-vs-split half and
    `run.episode_number_errors` still refuses the render.
    """
    try:
        ref = _ref_or_404(request.app.state.project_root, episode_id)
    except HTTPException:
        return None
    manifest, _error = episodes_mod.load_manifest_safe(ref.path)
    return None if manifest is None else int(manifest.episode)


def _read(path: Path):
    raw = path.read_bytes()
    return EditPlan.model_validate_json(raw), hashlib.sha256(raw).hexdigest()


def _candidate(path: Path, audio: Path, body: Draft, *, episode: int | None = None):
    plan, revision = _read(path)
    if body.revision != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before saving; your draft has not been saved.")
    if len({item.id for item in body.items}) != len(body.items):
        raise HTTPException(422, "Edit identifiers must be unique.")
    plan.items = body.items
    if body.render is not None:
        plan.render = body.render
    if body.splits is not None:
        if len({split.id for split in body.splits}) != len(body.splits):
            raise HTTPException(422, "Split identifiers must be unique.")
        plan.splits = body.splits
    # `audit_plan` checks the splits too (order, spacing, bounds, and never
    # inside removed or protected audio), so a 422 here names the split.
    result = audit_plan(plan, audio, episode=episode)
    if not result.ok:
        raise HTTPException(422, result.errors)
    return plan


def _dump_items(items: list[PlanItem]) -> list[dict]:
    return [strip_optional_item_fields(item.model_dump(mode="json")) for item in items]


def _dump_plan(plan: EditPlan) -> dict:
    return plan_document(plan)


def _profile_config(request: Request, profile: str):
    """Load a profile, mapping every fail-closed config error to 400.

    The splice block joins the AI and autopilot blocks here: a typo in a
    profile must be a readable rejection, not a 500 from deep inside a render.
    """
    try:
        return load_config(_resolve_profile_config_path(profile, base_dir=request.app.state.project_root))
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError) as exc:
        raise HTTPException(400, f"invalid config for profile {profile!r}: {exc}") from None


def _transcript_for(plan_path: Path) -> dict | None:
    """The part's transcript, when there is a readable one.

    The splice word guard (rule 1) is an refinement of the silence detector,
    never a precondition: a missing or damaged transcript degrades the splice
    to detector-only rather than failing the request.
    """
    path = plan_path.parent / "transcript.json"
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 64_000_000:
        return None
    try:
        return load_transcript(path)
    except (OSError, ValueError):
        return None


@router.post("/joins")
@exclusive_edit
def editor_joins(episode_id: str, part_id: str, body: Draft, request: Request):
    """What the splice engine would do to this draft's cuts, without rendering.

    Same gate as preview -- stale revision 409, failed audit 422 -- so the
    inspector can never show join decisions for a draft that could not be
    rendered. Scores are null: they are measured on a rendered file, and
    nothing is rendered here.
    """
    path, audio = _paths(request, episode_id, part_id)
    plan = _candidate(path, audio, body, episode=_manifest_episode(request, episode_id))
    config = _profile_config(request, plan.profile.name)
    try:
        joins = splice_mod.analyze_joins(plan, audio, _transcript_for(path), config)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, f"Joins could not be analyzed: {exc}") from None
    return {
        "joins": [join.to_dict() for join in joins],
        "splice": splice_mod.splice_receipt_block(config),
    }


@router.get("")
@exclusive_edit
def get_editor(episode_id: str, part_id: str, request: Request):
    path, _audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    return {"plan": _dump_plan(plan), "revision": revision}


def _history_document(path: Path, revision: str) -> tuple[EditPlan, dict]:
    """The archived plan *and* the raw document it was stored as.

    A draft snapshot may carry an `history` key alongside the plan (D3); it is
    content-addressed with everything else in the file, so it is read back from
    the same bytes the digest covers rather than from a second file.
    """
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise HTTPException(404, "Saved version not found")
    if path.stat().st_size > 4_000_000:
        raise HTTPException(422, "Saved version is too large")
    try:
        plan, actual = _read(path)
        document = json.loads(path.read_bytes())
    except (ValueError, OSError):
        raise HTTPException(422, "Saved version cannot be read") from None
    if actual != revision:
        raise HTTPException(422, "Saved version failed its integrity check")
    return plan, document if isinstance(document, dict) else {}


def _history_plan(path: Path, revision: str) -> EditPlan:
    return _history_document(path, revision)[0]


def _bounded_history(history: DraftHistory | None) -> dict | None:
    """The newest `DRAFT_HISTORY_PAST`/`_FUTURE` snapshots, as plain JSON.

    Truncation rather than refusal: a browser that has been open all afternoon
    legitimately has a deeper stack than a project backup should carry, and
    losing the oldest undo steps is a far better outcome than losing the
    backup.
    """
    if history is None:
        return None
    return {
        "past": [_dump_items(items) for items in history.past[-DRAFT_HISTORY_PAST:]],
        "future": [_dump_items(items) for items in history.future[:DRAFT_HISTORY_FUTURE]],
    }


def _stored_history(document: dict) -> dict | None:
    """The bounded history of a draft snapshot on disk, or None.

    Defensive on the way out as well as in: a snapshot written by another
    version (or edited by hand) must not be able to hand the editor a stack it
    cannot use, so it is re-validated and re-bounded exactly like a fresh one.
    """
    raw = document.get("history")
    if not isinstance(raw, dict):
        return None
    try:
        return _bounded_history(DraftHistory.model_validate(raw))
    except ValueError:
        return None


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
    folder = path.parent / ("editor-drafts" if drafts else "editor-history")
    archived, document = _history_document(folder / f"{version}.json", version)
    if archived.source.sha256 != current.source.sha256:
        raise HTTPException(409, "Saved version belongs to different source audio")
    # Restore decisions only; keep current source, profile and render settings.
    # A draft may deliberately be incomplete or exceed the removal budget.
    # Preserve it for repair; normal preview/save will still perform the audit.
    # The archived version's *own* splits, never the live plan's: handing back
    # today's boundaries would quietly re-apply them to yesterday's items, and
    # auditing yesterday's items against today's splits fails with a 422 naming
    # a split the user is not restoring.
    candidate = archived if drafts else _candidate(
        path, audio, Draft(revision=revision, items=archived.items, splits=list(archived.splits)),
        episode=_manifest_episode(request, episode_id),
    )
    response = {"items": _dump_items(candidate.items), "revision": actual}
    # Splits ride along with the items they were saved beside: restoring a
    # version that predates an episode boundary has to restore the boundary
    # too -- including restoring it to *none*, which is why the key is always
    # present and `[]` is a real answer rather than "the endpoint said nothing".
    response["splits"] = [split.model_dump(mode="json") for split in getattr(candidate, "splits", [])]
    # Only a project draft carries an undo stack, and only when one was backed
    # up with it: restoring a draft into a browser that then cannot undo the
    # restore is the whole problem D3 exists to fix.
    history = _stored_history(document) if drafts else None
    if history is not None:
        response["history"] = history
    return response


@router.put("/draft-backups", dependencies=[Depends(_refuse_oversized_backup)])
@exclusive_edit
def backup_draft(episode_id: str, part_id: str, body: Draft, request: Request):
    path, _audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    if revision != body.revision:
        raise HTTPException(409, "The saved plan changed; the local draft is preserved but was not backed up to the project")
    if len({item.id for item in body.items}) != len(body.items) or any(not math.isfinite(value) for item in body.items for value in (item.start, item.end)):
        raise HTTPException(422, "Draft requires unique edit identifiers and finite timestamps")
    plan.items = body.items
    if body.splits is not None:
        plan.splits = body.splits
    raw = plan.model_dump_json(by_alias=True).encode("utf-8")
    history = _bounded_history(body.history)
    if history is not None:
        # Inside the same content-addressed snapshot, never a second file: the
        # history has to be exactly as fresh as the items it belongs to, and a
        # sidecar could be lost, stale or restored on its own. A draft without
        # history still serialises byte-identically to before.
        document = json.loads(raw)
        document["history"] = history
        raw = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > DRAFT_BACKUP_MAX_BYTES:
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
    plan = _candidate(path, audio, body, episode=_manifest_episode(request, episode_id))
    data, revision = _write_plan(path, body.revision, plan)
    return {"plan": data, "revision": revision}


@router.post("/migrate")
@exclusive_edit
def migrate_editor(episode_id: str, part_id: str, body: MigrateRequest, request: Request):
    """Carry a saved plan onto this part's current clean WAV (Part F3).

    The HTTP twin of `python -m podcast_autopilot plan migrate`. Re-running
    `clean` can produce a byte-different WAV of the same programme, which
    strands every plan made against the old render; this updates the plan's
    `source` in place, keeping every item and split and stamping each item
    with `provenance: migrated_from:<old digest>`. `from_revision` names an
    `editor-history/` version to migrate (the fix for a plan that was already
    replaced); omit it to migrate the plan currently on disk.

    The plan being replaced is archived like any other save, and a plan whose
    duration does not match the audio is a 422 -- never a silent reinterpretation
    of every timestamp in it.
    """
    path, audio = _paths(request, episode_id, part_id)
    current, revision = _read(path)
    if body.revision is not None and body.revision != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before migrating; nothing was saved.")
    source_plan = current
    if body.from_revision is not None:
        if not re.fullmatch(r"[0-9a-f]{64}", body.from_revision):
            raise HTTPException(422, "from_revision must be a 64-character lowercase hex digest")
        source_plan = _history_plan(path.parent / "editor-history" / f"{body.from_revision}.json",
                                    body.from_revision)
    _require_valid_profile_name(body.profile)
    config = _profile_config(request, body.profile)
    try:
        new_source = source_info_for(audio, config)
    except Exception:  # noqa: BLE001 - an unreadable WAV is not a migration the server can do
        raise HTTPException(422, "Could not read the cleaned audio for this part") from None
    # Already on this digest and no version being restored: writing would stamp
    # `provenance` on every item and invalidate audit/apply/assemble for a plan
    # that did not change (Part F review L5).
    if body.from_revision is None and source_plan.source.sha256 == new_source.sha256:
        return {"plan": plan_document(current), "revision": revision,
                "migrated_from": None, "archived": None, "no_op": True}
    try:
        migrated = migrate_plan(source_plan, new_source, audio)
    except MigrationError as exc:
        raise HTTPException(422, str(exc)) from None
    data, new_revision = _write_plan(path, revision, migrated)
    evidence = autopilot_mod.migrate_ai_evidence(
        path.parent, body.profile, source_plan.source.sha256, new_source.sha256)
    return {
        "plan": data,
        "revision": new_revision,
        "migrated_from": source_plan.source.sha256,
        "archived": revision,
        "evidence": evidence,
    }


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
    config = _profile_config(request, body.profile)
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
        result = autopilot_mod.run_autopilot(plan, audio, config, suggestions, declined=declined,
                                             transcript=_transcript_for(path))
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


# --- editorial pass ---------------------------------------------------------


def _editorial_latest(request: Request, episode_id: str, part_id: str, profile: str) -> Path:
    """The latest-run pointer for this part, profile and transcript.

    Reading it needs `transcript.json` (it is part of the fingerprint), so a
    part that was never transcribed has no editorial history by definition
    rather than by error.
    """
    _require_valid_profile_name(profile)
    path, _audio = _paths(request, episode_id, part_id)
    plan, _revision = _read(path)
    try:
        return ai_editorial_mod.editorial_archive_path(path.parent, profile, plan.source.sha256)
    except OSError:
        raise HTTPException(404, "No editorial run for this part yet") from None


@router.post("/editorial")
@exclusive_edit
def run_editorial(episode_id: str, part_id: str, body: EditorialRequest, request: Request):
    """Ask the configured proposer to read the whole part and mark it up.

    Under the episode edit lock and behind the same revision check as every
    other editor write, because the candidates it derives are audited against
    the plan on disk. Nothing is applied: `cut`/`tighten` marks become
    reviewed candidates in the existing archive, `keep` marks become disabled
    protect proposals, and chapters/flags/structure are stored for a human.
    `plan.json` is never written here, on success or on failure.
    """
    path, audio = _paths(request, episode_id, part_id)
    _plan, revision = _read(path)
    if body.revision != revision:
        raise HTTPException(409, "The plan changed in another session. Reload before running the editorial pass; nothing was saved.")
    _require_valid_profile_name(body.profile)
    config = _profile_config(request, body.profile)
    transcript_path = path.parent / "transcript.json"
    if not transcript_path.is_file():
        raise HTTPException(404, "transcript.json not found; run the pipeline first")
    return run_editorial_pass(path.parent, body.profile, body.style, config, path, transcript_path, audio)


@router.get("/editorial")
def get_editorial(episode_id: str, part_id: str, request: Request, profile: str = "default"):
    """The latest editorial run for the current inputs, or 404.

    Read-only and deliberately not `@exclusive_edit`, like `GET /autopilot`:
    the Queue tab fetches it on mount and must not take the episode lock.
    """
    latest = _editorial_latest(request, episode_id, part_id, profile)
    if not latest.is_file() or latest.is_symlink():
        raise HTTPException(404, "No editorial run for this part yet")
    try:
        return json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(422, "The saved editorial run is invalid or unreadable") from None


@router.get("/editorial/runs")
def list_editorial_runs(episode_id: str, part_id: str, request: Request,
                        profile: str = "default", offset: int = Query(0, ge=0)):
    """Immutable run history for the current input fingerprint, newest first."""
    latest = _editorial_latest(request, episode_id, part_id, profile)
    directory = latest.parent / "runs" / latest.stem
    if latest.parent.is_symlink() or directory.parent.is_symlink() or directory.is_symlink():
        raise HTTPException(500, "Editorial archive links are not supported")
    try:
        paths = sorted(directory.glob("*.json"), key=lambda entry: entry.stat().st_mtime_ns, reverse=True)
    except OSError:
        return {"runs": [], "total": 0, "offset": offset}
    rows = []
    for entry in paths[offset:offset + 20]:
        try:
            record = read_run(directory, entry.stem, ai_editorial_mod.RUN_KEY)
            rows.append({"id": entry.stem, "readable": True,
                         "provenance": record.get("provenance"),
                         "style": record.get("style"),
                         "mark_count": len(record["marks"]),
                         "candidate_count": len(record.get("candidates") or [])})
        except (OSError, ValueError):
            rows.append({"id": entry.stem, "readable": False})
    return {"runs": rows, "total": len(paths), "offset": offset}


@router.get("/editorial/runs/{run_id}")
def get_editorial_run(episode_id: str, part_id: str, run_id: str, request: Request, profile: str = "default"):
    """One archived run, verified against the content hash that names it."""
    latest = _editorial_latest(request, episode_id, part_id, profile)
    if latest.parent.is_symlink() or (latest.parent / "runs").is_symlink():
        raise HTTPException(500, "Editorial archive links are not supported")
    try:
        return read_run(latest.parent / "runs" / latest.stem, run_id, ai_editorial_mod.RUN_KEY)
    except FileNotFoundError:
        raise HTTPException(404, "Editorial run not found for current source, transcript and profile") from None
    except (OSError, ValueError):
        raise HTTPException(422, "Editorial run is invalid or unreadable") from None


def _submit_render(request: Request, episode_id: str, part_id: str, plan_path: Path, audio: Path,
                   plan: EditPlan, config, *, mode: str, revision: str, items=None, render=None,
                   measure: bool = False):
    """Start a render job for this part, mapping every refusal to a status.

    A render does not take the episode edit lock (see
    `JobManager._episode_busy_locked`), so the human keeps editing while a
    66-minute part renders; what it still cannot share is the episode with a
    `run`/`clips` job, or the part with another render.
    """
    root = request.app.state.project_root
    try:
        job = request.app.state.job_manager.submit_render(
            episode_id=episode_id,
            part_id=part_id,
            part_dir=plan_path.parent,
            config=config,
            mode=mode,
            items=items,
            render=render,
            revision=revision,
            out_dir=Path(root) / "out",
            profile_config_path=_resolve_profile_config_path(plan.profile.name, base_dir=root),
            audio_path=audio,
            measure=measure,
        )
    except RenderBusyError as exc:
        raise HTTPException(409, f"This part is already rendering (job {exc.job_id}); cancel it or wait.") from None
    except EpisodeDeletingError:
        raise HTTPException(409, "cannot start a render: episode is being deleted") from None
    except EpisodeBusyError:
        raise HTTPException(409, "a job is already running for this episode") from None
    return JSONResponse({"job_id": job.id, "job": job.to_dict()}, status_code=202)


@router.post("/preview")
@exclusive_edit
def preview_editor(episode_id: str, part_id: str, body: Draft, request: Request,
                   measure: bool = False):
    """Render the draft. `Prefer: respond-async` returns a job, not a blob.

    The synchronous form stays for the CLI-ish callers and the existing tests:
    it renders inside the request and streams the WAV back, which is fine for
    a two-minute part and unusable for a 66-minute one. With the header the
    same audit runs up front -- so a stale revision is still a 409 and a bad
    draft still a 422, before any work starts -- and the render moves to a
    cancellable job whose output the browser plays over Range.

    `?measure=true` adds the post-render join QC (splice rule 8). It is off by
    default because an audition is not an export: scoring every join decodes a
    window around each one, and the preview player shows none of it. The job
    result says which it was (`measured`).
    """
    path, audio = _paths(request, episode_id, part_id)
    plan = _candidate(path, audio, body, episode=_manifest_episode(request, episode_id))
    config = _profile_config(request, plan.profile.name)
    if "respond-async" in request.headers.get("prefer", "").lower():
        return _submit_render(request, episode_id, part_id, path, audio, plan, config,
                              mode="preview", revision=body.revision,
                              items=list(body.items), render=body.render, measure=measure)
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


@router.post("/export")
@exclusive_edit
def export_editor(episode_id: str, part_id: str, body: ExportRequest, request: Request):
    """Render `<part>.edited.wav` and its receipt from the *saved* plan.

    Deliberately not the draft: an export is the file the assemble stage and
    every QC check read, so it must correspond to something on disk with a
    revision. An unsaved draft is a 409 telling the human to save first, and a
    saved plan that no longer audits is a 422 rather than a render that would
    fail minutes later.
    """
    path, audio = _paths(request, episode_id, part_id)
    plan, revision = _read(path)
    if body.revision != revision:
        raise HTTPException(409, "Save the plan before exporting; this draft does not match the saved revision.")
    result = audit_plan(plan, audio)
    if not result.ok:
        raise HTTPException(422, result.errors)
    config = _profile_config(request, plan.profile.name)
    return _submit_render(request, episode_id, part_id, path, audio, plan, config,
                          mode="export", revision=revision)


def _preview_join(plan: EditPlan, audio: Path, plan_path: Path, config, body: "SplicePreviewRequest", start: float, end: float):
    """The one `Join` the audition is about, analysed exactly like the export.

    The item being auditioned is forced `enabled` for the analysis (a human
    auditions a proposal *before* turning it on) and the rest of the draft is
    kept, so the removal budget the refinement respects is the real one.
    """
    splice_cfg = splice_mod.splice_config(config)
    if splice_cfg is None or not splice_cfg.enabled:
        return None
    items = list(body.items if body.items is not None else plan.items)
    if body.cut_id:
        target = body.cut_id
        items = [
            item.model_copy(update={"enabled": True}) if item.id == target else item
            for item in items
        ]
    else:
        target = "__splice-preview__"
        items = [
            *(item for item in items if item.kind == "protect"),
            PlanItem(id="__splice-preview-keep__", kind="keep", start=0.0, end=plan.source.duration),
            PlanItem(id=target, kind="cut", start=start, end=end),
        ]
    try:
        found = splice_mod.analyze_joins(
            plan.model_copy(update={"items": items}), audio, _transcript_for(plan_path), config,
            only_ids={target},
        )
    except (OSError, ValueError):
        return None
    return found[0] if found else None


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

    config = _profile_config(request, plan.profile.name)
    # A/B audition must equal export: the cut is auditioned through exactly the
    # refinement apply_plan will render (same span, same gap, same crossfade).
    join = _preview_join(plan, audio, path, config, body, start, end) if body.mode == "cut" else None
    refined_start, refined_end = (join.refined if join else (start, end))

    pre_roll = body.pre_roll_s
    post_roll = body.post_roll_s
    window_start = max(0.0, refined_start - pre_roll)
    window_end = min(plan.source.duration, refined_end + post_roll)

    if window_end <= window_start:
        raise HTTPException(422, "Audition window duration must be greater than zero")

    temporary = tempfile.TemporaryDirectory(prefix="podcast-splice-")
    output_path = Path(temporary.name) / f"{part_id}-splice.wav"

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
            left_dur = refined_start - window_start
            right_dur = window_end - refined_end
            if left_dur < 0.005 and right_dur < 0.005:
                raise HTTPException(422, "Cut occupies the entire audition window")
            elif left_dur < 0.005:
                dur = max(0.001, window_end - refined_end)
                args = [
                    "-ss", f"{refined_end:.6f}",
                    "-t", f"{dur:.6f}",
                    "-i", str(audio),
                    "-c:a", "pcm_s16le",
                    str(output_path),
                ]
                run_ffmpeg(args, config)
            elif right_dur < 0.005:
                dur = max(0.001, refined_start - window_start)
                args = [
                    "-ss", f"{window_start:.6f}",
                    "-t", f"{dur:.6f}",
                    "-i", str(audio),
                    "-c:a", "pcm_s16le",
                    str(output_path),
                ]
                run_ffmpeg(args, config)
            else:
                if body.crossfade_ms is not None:
                    xf_ms = float(body.crossfade_ms)
                    curve = body.crossfade_curve
                elif join is not None:
                    xf_ms = join.crossfade_ms
                    curve = join.curve
                else:
                    xf_ms = float(plan.render.crossfade_ms)
                    curve = body.crossfade_curve
                xf_s = xf_ms / 1000.0
                d = max(0.001, min(xf_s, left_dur / 2, right_dur / 2))
                left = f"[0:a]atrim=start={window_start:.6f}:end={refined_start:.6f},asetpts=PTS-STARTPTS[left]"
                right = f"[0:a]atrim=start={refined_end:.6f}:end={window_end:.6f},asetpts=PTS-STARTPTS[right]"
                gap_s = (join.gap_ms / 1000.0) if (join and join.gap_source == "room_tone" and join.room_tone_start is not None) else 0.0
                if gap_s > 0:
                    tone_start = float(join.room_tone_start)
                    tone = f"[0:a]atrim=start={tone_start:.6f}:end={tone_start + gap_s:.6f},asetpts=PTS-STARTPTS[tone]"
                    if xf_ms == 0:
                        mix = "[left][tone]concat=n=2:v=0:a=1[lt];[lt][right]concat=n=2:v=0:a=1[out]"
                    else:
                        dt = max(0.001, min(xf_s, left_dur / 2, gap_s / 2))
                        dr = max(0.001, min(xf_s, gap_s / 2, right_dur / 2))
                        mix = (
                            f"[left][tone]acrossfade=d={dt:.6f}:c1={curve}:c2={curve}[lt];"
                            f"[lt][right]acrossfade=d={dr:.6f}:c1={curve}:c2={curve}[out]"
                        )
                    filtergraph = f"{left};{right};{tone};{mix}"
                elif xf_ms == 0:
                    filtergraph = f"{left};{right};[left][right]concat=n=2:v=0:a=1[out]"
                else:
                    filtergraph = f"{left};{right};[left][right]acrossfade=d={d:.6f}:c1={curve}:c2={curve}[out]"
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
            # What the export will do at this join; identical to the matching
            # entry from POST .../editor/joins.
            "X-Splice-Refined-Start": f"{refined_start:.3f}",
            "X-Splice-Refined-End": f"{refined_end:.3f}",
            "X-Splice-Gap-Ms": f"{(join.gap_ms if join else 0.0):.0f}",
            "X-Splice-Crossfade-Ms": f"{(join.crossfade_ms if join else float(plan.render.crossfade_ms)):.0f}",
        },
        background=BackgroundTask(temporary.cleanup),
    )
