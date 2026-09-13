from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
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


class SplitPoint(BaseModel):
    """Where one recording is published as more than one episode.

    `at` is *source* time on the part this plan belongs to, exactly like a
    PlanItem's start/end: the human marks the boundary on the waveform they
    edited, and the renderer maps it into edited time through the receipt's
    segment map. `episode` is the number the new episode gets (the manifest's
    own number belongs to the first episode, which needs no split); None means
    "one more than the episode before it". `extra=forbid` so a typo in the
    editor is a 422 instead of a setting that silently does nothing. Ranges,
    ordering and spacing are checked by audit.py next to every other plan
    check, not here -- a plan.json on disk must still *load* so the editor can
    show and repair it.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    at: float
    title: str = ""
    episode: int | None = None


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
    # Episode boundaries inside this part (Part E2). Optional and omitted from
    # the document when empty, for the same byte-identity reason as the
    # optional item fields above: a plan written before splits existed must
    # survive a load-and-save unchanged, or every project on disk silently
    # invalidates its editor revision and its render cache.
    splits: list[SplitPoint] = Field(default_factory=list)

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
    if not data.get("splits"):
        data.pop("splits", None)
    else:
        for split in data["splits"]:
            if split.get("episode") is None:
                split.pop("episode", None)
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


# A cut left shorter than this by an absorbing removal is absorbed instead:
# a 3 ms remnant is not an edit anyone wants to see in the cut list, and it
# would splice two samples of audio back into the middle of a removed span.
MIN_CUT_REMNANT_S = 0.010


@dataclass
class CarveResult:
    """What `absorb_for_cut` did, so the caller can say it out loud.

    `items` is the new item list (without the new removal itself -- the caller
    still owns its id and reason). `absorbed` and `trimmed` name the enabled
    cuts the new removal swallowed whole and the ones it pushed aside;
    `dropped_proposals` names filler/repeat annotations that had no audio left
    to point at. `refused` is set when nothing was absorbed because the range
    is not absorbable at all ("protected", "overlap", "mute"); the items are
    then carved exactly as they were before absorption existed and `audit_plan`
    is left to produce the refusal, so one gate decides what is legal.
    """

    items: list[PlanItem]
    absorbed: list[str] = field(default_factory=list)
    trimmed: list[str] = field(default_factory=list)
    dropped_proposals: list[str] = field(default_factory=list)
    refused: str | None = None
    rules: list[str] = field(default_factory=list)


def _overlaps(item: PlanItem, start: float, end: float) -> bool:
    return item.start < end and item.end > start


def absorb_for_cut(items: list[PlanItem], start: float, end: float, *, mode: str = DEFAULT_ITEM_MODE) -> CarveResult:
    """Make room for a new removal [start, end), absorbing the cuts it covers.

    Part E1. On a real part nearly every 30 s span already contains a pause
    cut, so a larger removal that refused to overlap one would be impossible
    to draw without first restoring every small cut inside it. The rule, shared
    with the editor's `draft.absorbCut`:

    - an enabled `protect` region in the way -> refused; nothing is absorbed.
    - a `fade` in the way -> refused; a fade is not a removal, so there is
      nothing to supersede.
    - a `mute` new item -> refused when it overlaps an enabled cut: a mute is
      defined by keeping the timing, and muting inside a removed span is
      meaningless.
    - an enabled `cut` fully inside -> removed; the new cut supersedes it.
    - an enabled `cut` partially overlapping -> trimmed to the part outside;
      a remnant shorter than MIN_CUT_REMNANT_S is absorbed instead.
    - a disabled cut inside -> removed, its audio is covered either way.
    - `keep`/`filler`/`repeat` items -> carved as always (see `carve_for_cut`);
      a proposal with no audio left is dropped and named in `dropped_proposals`.

    Refusals are *not* raised here: the carved items are handed back unchanged
    and `audit_plan` rejects the plan, so the audit stays the single gate.
    """
    protecting = [it for it in items if it.kind == "protect" and it.enabled and _overlaps(it, start, end)]
    fading = [it for it in items if it.kind == "fade" and _overlaps(it, start, end)]
    # A mute is refused over *any* cut, enabled or not: the spec's rule is "a
    # mute never absorbs anything", and a disabled cut is a restorable
    # decision the user would otherwise lose to an edit that removes no audio.
    overlapping_cuts = [it for it in items if it.kind == "cut" and _overlaps(it, start, end)]
    live_cuts = [it for it in overlapping_cuts if it.enabled]
    refused: str | None = None
    if protecting:
        refused = "protected"
    elif fading:
        refused = "overlap"
    elif mode == "mute" and overlapping_cuts:
        refused = "overlap"
    if refused is not None:
        blamed = protecting or fading or (live_cuts or overlapping_cuts)
        # A refused mute leaves every cut untouched, including the disabled
        # ones `_carve` would otherwise dissolve: the overlap has to survive
        # into the candidate plan so `audit_plan` -- the one gate -- rejects it.
        carved = _carve(items, start, end, carve_disabled_cuts=mode != "mute")
        return CarveResult(items=carved, refused=refused,
                           rules=[f"{refused}: {', '.join(it.id for it in blamed)}"])

    # Remnant ids are allocated against every id already in the plan (and every
    # one handed out during this carve): splitting the same cut twice used to
    # emit `<id>-b` a second time, and a plan with two items sharing an id can
    # never be saved from the editor again.
    taken = {it.id for it in items}

    result: list[PlanItem] = []
    absorbed: list[str] = []
    trimmed: list[str] = []
    dropped: list[str] = []
    rules: list[str] = []
    for item in items:
        if item.kind in ("keep", "filler", "repeat"):
            pieces = _carve_one(item, start, end)
            if not pieces and item.kind != "keep":
                dropped.append(item.id)
                rules.append(f"{item.kind} {item.id} dropped: its audio is inside the new removal")
            result.extend(pieces)
            continue
        if item.kind != "cut" or not _overlaps(item, start, end):
            result.append(item)
            continue
        # Enabled and disabled cuts are trimmed the same way: a disabled cut
        # inside the new removal has no audio left to restore, and one that
        # only half-overlaps still describes real audio outside it.
        head = start - item.start
        tail = item.end - end
        if head < MIN_CUT_REMNANT_S and tail < MIN_CUT_REMNANT_S:
            absorbed.append(item.id)
            continue
        if head >= MIN_CUT_REMNANT_S:
            result.append(item.model_copy(update={"end": min(item.end, start)}))
        if tail >= MIN_CUT_REMNANT_S:
            piece = item.model_copy(update={"start": max(item.start, end)})
            if head >= MIN_CUT_REMNANT_S:
                # Both ends survive: the new removal sits inside an older,
                # longer cut, so the second remnant needs its own *free* id.
                remnant = _free_remnant_id(item.id, taken)
                taken.add(remnant)
                piece = piece.model_copy(update={"id": remnant})
            result.append(piece)
        trimmed.append(item.id)
    return CarveResult(items=sorted(result, key=lambda it: it.start), absorbed=absorbed,
                       trimmed=trimmed, dropped_proposals=dropped, rules=rules)


def _free_remnant_id(base: str, taken: set[str]) -> str:
    """`<base>-b`, or the first `<base>-b<n>` nobody has claimed.

    Splitting the same cut twice used to hand out `<base>-b` a second time.
    `audit_plan` now rejects duplicate item ids, so this is belt and braces --
    but the belt is what keeps the second split working at all.
    """
    candidate = f"{base}-b"
    n = 2
    while candidate in taken:
        candidate = f"{base}-b{n}"
        n += 1
    return candidate


def _carve_one(item: PlanItem, start: float, end: float) -> list[PlanItem]:
    """The original carve of one keep/filler/repeat item against [start, end)."""
    if item.end <= start or item.start >= end:
        return [item]
    pieces: list[PlanItem] = []
    if item.start < start:
        pieces.append(item.model_copy(update={"id": f"{item.id}-a", "end": start}))
    if item.end > end:
        pieces.append(item.model_copy(update={"id": f"{item.id}-b", "start": end}))
    return pieces


def _carve(items: list[PlanItem], start: float, end: float, *, carve_disabled_cuts: bool = True) -> list[PlanItem]:
    """Carving without absorption: what every render did before Part E1."""
    result: list[PlanItem] = []
    for item in items:
        carveable = item.kind in ("keep", "filler", "repeat") or (
            carve_disabled_cuts and item.kind == "cut" and not item.enabled
        )
        if not carveable or item.end <= start or item.start >= end:
            result.append(item)
            continue
        result.extend(_carve_one(item, start, end))
    return result


def carve_without_absorbing(items: list[PlanItem], start: float, end: float) -> list[PlanItem]:
    """The pre-Part-E1 carve, kept for the callers that must *not* absorb.

    Part E1 gave `carve_for_cut` the power to delete the enabled cuts a new,
    larger removal covers. That is a decision only a human drawing a cut in
    the editor may take, so the AI-suggestion validator (`routes._audit_candidates`)
    and anything else that merely asks "would this candidate be valid?" uses
    this instead: an enabled cut in the way survives into the candidate plan
    and `audit_plan` reports the overlap, which is exactly what
    `autopilot._merge_ai_suggestions` does when the same suggestion is folded in.
    See docs/API.md, "AI suggestions never absorb".
    """
    return _carve(items, start, end)


def resolve_episode_numbers(first_episode: int | None, splits: Sequence["SplitPoint"]) -> list[int | None]:
    """The episode number each split claims, in order.

    `None` on a split means "one more than the episode before it", so the
    numbers depend on the whole chain -- and two of them landing on the same
    value means two episodes rendering to the same `ep<NN>/ep<NN>.mp3`. The
    rule lives here so `audit.split_errors` (the gate) and `run.episode_ranges`
    (the renderer) can never drift apart. `first_episode` is the manifest's own
    number; pass None when it is not known and unnumbered splits stay None.
    """
    numbers: list[int | None] = []
    previous = first_episode
    for split in splits:
        if split.episode is not None:
            resolved: int | None = int(split.episode)
        elif previous is not None:
            resolved = int(previous) + 1
        else:
            resolved = None
        numbers.append(resolved)
        if resolved is not None:
            previous = resolved
    return numbers


def carve_for_cut(items: list[PlanItem], start: float, end: float, *, mode: str = DEFAULT_ITEM_MODE) -> list[PlanItem]:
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

    A `fade` in the way is left untouched and reported as a genuine conflict
    by `audit_plan`, rather than silently resolved here. An enabled `cut` in
    the way is absorbed or trimmed (Part E1, see `absorb_for_cut`): the new,
    larger removal supersedes the small ones it covers. Callers that need to
    *name* the cuts that were absorbed call `absorb_for_cut` directly; this
    is the same operation with the report dropped."""
    return absorb_for_cut(items, start, end, mode=mode).items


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
