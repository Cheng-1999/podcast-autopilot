from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCHEMA_ID = "podcast-autopilot.edit-plan/v1"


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


def save_plan(plan: EditPlan, path: Path) -> None:
    path = Path(path)
    if path.is_file():
        previous = load_plan(path)
        protected_ids = {item.id for item in previous.items if item.kind == "protect" and item.enabled}
        if not protected_ids.issubset({item.id for item in plan.items if item.kind == "protect"}):
            raise ValueError("Refusing to discard protected regions; review or disable them in the editor first")
    data = plan.model_dump(by_alias=True, mode="json")
    for item in data.get("items", []):
        for key in ("gain_db", "fade_in_s", "fade_out_s", "confidence"):
            if item.get(key) is None:
                item.pop(key, None)
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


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
