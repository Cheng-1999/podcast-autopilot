from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_ID = "podcast-autopilot.edit-plan/v1"
# Emitted only when it differs: adding a key with its own default value to
# every plan on disk would change each file's sha256 -- the editor revision,
# the apply stage's cache key and export freshness all read that digest.
DEFAULT_CROSSFADE_CURVE = "tri"
# How a removable item is rendered. "cut" takes the span out; "mute" keeps its
# duration and replaces the audio with room tone. Same byte-identity rule as
# the curve above: the default is omitted on disk.
DEFAULT_ITEM_MODE = "cut"
_REVISION = re.compile(r"[0-9a-f]{64}")


class SourceInfo(BaseModel):
    path: str
    sha256: str
    duration: float
    sr: int
    channels: int


class ProfileInfo(BaseModel):
    name: str
    sha256: str | None = None
    max_removed_fraction: float = 0.25


class SpliceOverride(BaseModel):
    """Per-item override of the profile's `splice:` policy.

    Every field is optional and means "use the profile value"; `extra=forbid`
    so a typo in the editor is a 422 instead of a setting that silently does
    nothing. Ranges are validated by audit.py, next to every other plan
    range check, not here -- a plan.json on disk must still *load* so the
    editor can show and repair it.
    """

    model_config = ConfigDict(extra="forbid")

    snap: bool | None = None
    gap_ms: float | None = None
    crossfade_ms: float | None = None
    breath: str | None = None


class PlanItem(BaseModel):
    """One edit-plan entry.

    `kind` is a plain string, not a closed enum: later tasks add filler,
    denoise, chapter and clip kinds without touching this schema. audit.py
    is the fail-closed gate that rejects kinds it doesn't recognize yet.
    """

    id: str
    kind: str
    start: float
    end: float
    reason: str = ""
    enabled: bool = True
    gain_db: float | None = None
    fade_in_s: float | None = None
    fade_out_s: float | None = None
    # Detector confidence (filler word probability, repeat similarity) kept so
    # autopilot.py does not have to parse it back out of `reason`. Optional and
    # stripped when None, exactly like gain_db: plans written before this field
    # existed stay byte-identical and still load.
    confidence: float | None = None
    # Render-time splice policy for the join this item creates (splice.py).
    # Stripped when None for the same byte-identity reason as the fields above.
    splice: SpliceOverride | None = None
    # "cut" (remove the span) or "mute" (keep its duration, replace its audio
    # with room tone). Only meaningful on cut/filler/repeat items; audit.py is
    # the gate that rejects it anywhere else and rejects unknown values.
    # Stripped when it still holds the default, so a plan written before mute
    # mode existed survives a load-and-save byte-identically.
    mode: str = DEFAULT_ITEM_MODE


class RenderSettings(BaseModel):
    crossfade_ms: int = 20
    crossfade_curve: str = "tri"
    sample_rate: int | None = None
    loudness_target_i: float = -16.0
    loudness_target_tp: float = -1.5


class EditPlan(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    # Required and pinned: a plan missing "schema" or carrying any other id
    # (future v2, typo, foreign tool) is rejected at load time, fail closed.
    schema_id: str = Field(alias="schema")
    created: str
    source: SourceInfo
    profile: ProfileInfo
    items: list[PlanItem]
    render: RenderSettings = Field(default_factory=RenderSettings)
    predicted_duration: float | None = None

    @field_validator("schema_id")
    @classmethod
    def _check_schema_id(cls, value: str) -> str:
        if value != SCHEMA_ID:
            raise ValueError(f"unsupported edit-plan schema {value!r}; expected {SCHEMA_ID!r}")
        return value


def load_plan(path: Path) -> EditPlan:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return EditPlan.model_validate(data)


OPTIONAL_ITEM_FIELDS = ("gain_db", "fade_in_s", "fade_out_s", "confidence", "splice")
# Item fields written only when they differ from their default, for the same
# byte-identity reason as OPTIONAL_ITEM_FIELDS: a plan saved before the field
# existed must round-trip unchanged.
DEFAULT_ITEM_FIELDS = {"mode": DEFAULT_ITEM_MODE}


def strip_optional_item_fields(item: dict) -> dict:
    """Drop item fields that are None, in place.

    A plan written before one of these fields existed must survive a
    load-and-save byte-identically, or every project on disk silently
    invalidates its editor revision and its render cache.
    """
    for key in OPTIONAL_ITEM_FIELDS:
        if item.get(key) is None:
            item.pop(key, None)
    for key, default in DEFAULT_ITEM_FIELDS.items():
        if item.get(key) == default:
            item.pop(key, None)
    # A splice override carrying only None fields is the same as no override.
    override = item.get("splice")
    if isinstance(override, dict):
        for key in [key for key, value in override.items() if value is None]:
            override.pop(key)
        if not override:
            item.pop("splice", None)
    return item


def plan_document(plan: EditPlan) -> dict:
    """The canonical on-disk JSON shape of a plan.

    Optional item fields that are None, and a `render.crossfade_curve` still
    at its default, are omitted: a plan written before those fields existed
    must survive a load-and-save byte-identically, or every project on disk
    silently invalidates its editor revision and its render cache.
    """
    data = plan.model_dump(by_alias=True, mode="json")
    for item in data.get("items", []):
        strip_optional_item_fields(item)
    render = data.get("render")
    if isinstance(render, dict) and render.get("crossfade_curve") == DEFAULT_CROSSFADE_CURVE:
        render.pop("crossfade_curve", None)
    return data


def save_plan(plan: EditPlan, path: Path) -> None:
    path = Path(path)
    if path.is_file():
        previous = load_plan(path)
        protected_ids = {item.id for item in previous.items if item.kind == "protect" and item.enabled}
        if not protected_ids.issubset({item.id for item in plan.items if item.kind == "protect"}):
            raise ValueError("Refusing to discard protected regions; review or disable them in the editor first")
    Path(path).write_text(json.dumps(plan_document(plan), indent=2), encoding="utf-8")


def save_plan_with_history(path: Path, previous_revision: str, plan: EditPlan) -> tuple[dict, str]:
    """Archive the revision being replaced, then atomically publish `plan`.

    The one write path for a working plan.json that has an undo point: every
    caller (a human save in the editor, an autopilot run from the endpoint or
    the CLI) leaves the same recoverable `editor-history/<revision>.json`
    behind, and a failure leaves the file on disk untouched. Returns the
    document written and its new revision (the sha256 of the bytes).

    `previous_revision` must be the digest of the file being replaced; it
    names a file, so anything but a lowercase hex digest is refused.
    """
    path = Path(path)
    if not _REVISION.fullmatch(previous_revision or ""):
        raise ValueError("previous_revision must be a 64-character lowercase hex digest of the plan being replaced")
    raw = json.dumps(plan_document(plan), indent=2).encode("utf-8")
    history = path.parent / "editor-history"
    if history.is_symlink():
        raise ValueError("History directory must not be a symbolic link")
    history.mkdir(exist_ok=True)
    previous = history / f"{previous_revision}.json"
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
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def carve_for_cut(items: list[PlanItem], start: float, end: float) -> list[PlanItem]:
    """Trim (or split) any "keep" item the new [start, end) cut overlaps, so
    the partition of keep/cut/fade items stays non-overlapping -- the same
    shape `audit_plan` requires of every plan, and how the pause planner
    already represents a removed span (a gap between two keep items).

    "filler" and "repeat" items are trimmed/split the same way: they are proposal
    annotations that must sit fully inside a keep span (see
    audit.ALLOWED_KINDS / PARTITION_KINDS), so a manual or AI-suggested cut
    that overlaps one would otherwise leave it pointing at audio the new cut
    just removed, which `audit_plan` rejects as "not inside any keep span".
    Splitting a filler at the same boundaries used for the keep item it
    lives in keeps both pieces inside the resulting keep spans.

    A cut or fade item in the way is left untouched and reported as a
    genuine conflict by `audit_plan` below, rather than silently resolved
    here."""
    result: list[PlanItem] = []
    for item in items:
        carveable = item.kind in ("keep", "filler", "repeat") or (item.kind == "cut" and not item.enabled)
        if not carveable or item.end <= start or item.start >= end:
            result.append(item)
            continue
        if item.start < start:
            result.append(item.model_copy(update={"id": f"{item.id}-a", "end": start}))
        if item.end > end:
            result.append(item.model_copy(update={"id": f"{item.id}-b", "start": end}))
    return result


def make_identity_keep_plan(source: SourceInfo, profile: ProfileInfo, created: str) -> EditPlan:
    """A single 'keep' item spanning the whole source, used by selftest."""
    item = PlanItem(id="item-0001", kind="keep", start=0.0, end=source.duration, reason="identity", enabled=True)
    return EditPlan(schema=SCHEMA_ID, created=created, source=source, profile=profile, items=[item])


def is_mute(item: PlanItem) -> bool:
    """True when this item is rendered as a mute rather than a removal.

    One predicate for every caller (audit, apply, splice, autopilot, the cut
    list) so "does this span still exist in the output?" is answered the same
    way everywhere. `getattr` because plans assembled in code by older tests
    hand in objects without the field.
    """
    return getattr(item, "mode", DEFAULT_ITEM_MODE) == "mute"


def removes_time(item: PlanItem) -> bool:
    """True when an enabled `item` shortens the output (a real removal)."""
    return item.kind in ("cut", "filler", "repeat") and not is_mute(item)
