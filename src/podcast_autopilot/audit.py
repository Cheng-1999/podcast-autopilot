from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .plan import EditPlan, is_mute, resolve_episode_numbers

ALLOWED_KINDS = {"keep", "cut", "fade", "filler", "repeat", "clip", "protect"}
# Kinds a human can remove, and therefore the only kinds that may carry a
# render `mode`. A "mute" keeps the span's duration and replaces its audio
# with room tone, so it never shortens the output.
REMOVABLE_KINDS = ("cut", "filler", "repeat")
ALLOWED_ITEM_MODES = {"cut", "mute"}
ALLOWED_CROSSFADE_CURVES = {"tri", "qsin", "esin", "log", "hsin"}
# Per-item splice overrides (plan.SpliceOverride). The ceilings are sanity
# bounds, not policy: a 10 s "gap" or a 2 s crossfade at one join is a typo,
# and both reach a filtergraph.
ALLOWED_BREATH_MODES = {"keep_one", "keep_left", "keep_right", "ignore"}
MAX_SPLICE_GAP_MS = 5000.0
MAX_SPLICE_CROSSFADE_MS = 1000.0

# "filler" and "repeat" items are proposal annotations nested inside a "keep"
# span (a human flips enabled=true to turn one into an actual cut at apply
# time); they are exempt from the partition-style ordering/overlap check
# below, which only makes sense for kinds that tile the timeline. "clip"
# items are read-only social-cut candidates from clips.py (always
# enabled=false): they never affect the render, so they are exempt from the
# same ordering/overlap check and never count toward the keep/cut totals
# below. An enabled "repeat" counts toward max_removed_fraction exactly like
# an enabled "filler" -- both are rendered as a cut by apply.py once a human
# turns them on, so both must be charged against the removal budget.
PARTITION_KINDS = {"keep", "cut", "fade"}

# A pre-computed digest handed to audit_plan must look like one; see audit_plan.
_SHA256 = re.compile(r"[0-9a-f]{64}")

# Kinds that nest proposals inside a keep span (see comment above); the
# containment and same-kind-overlap checks below run once per kind here.
NESTED_PROPOSAL_KINDS = ("filler", "repeat")

# The shortest episode a split may carve out (Part E2). Two boundaries closer
# than this are a mis-drag, not two episodes, and the rule is on the audit --
# the one gate -- so the CLI, the HTTP editor and a hand-edited plan.json are
# all held to it.
MIN_SPLIT_GAP_S = 30.0


def split_errors(plan: EditPlan, *, episode: int | None = None) -> list[str]:
    """Every reason this plan's `splits` are not publishable, each naming one split.

    Strictly increasing, inside (0, duration), at least MIN_SPLIT_GAP_S apart,
    and never inside audio the render removes (an enabled cut or mute) or
    inside an enabled protected region: an episode that begins in a span that
    is not in the output has no first sample.

    Two splits may also not claim the same episode number, and none may claim
    the manifest's own (`episode`, when the caller knows it): every episode is
    written to `out/<ep>/ep<NN>/ep<NN>.mp3`, so a collision means the second
    render silently overwrites the first and the run report points two rows at
    one file. `episode` is optional because the editor's plan gate does not
    always have the manifest in hand; the collisions that do not need it
    (split vs split) are checked either way, and `run.episode_number_errors`
    catches the cross-part case before anything is rendered.
    """
    errors: list[str] = []
    splits = list(getattr(plan, "splits", []) or [])
    if not splits:
        return errors
    duration = plan.source.duration
    seen: set[str] = set()
    removed = [it for it in plan.items if it.enabled and it.kind in REMOVABLE_KINDS]
    protected = [it for it in plan.items if it.kind == "protect" and it.enabled]
    previous: float | None = None
    for split in splits:
        if split.id in seen:
            errors.append(f"split {split.id}: duplicate split id")
        seen.add(split.id)
        at = float(split.at)
        if not math.isfinite(at):
            errors.append(f"split {split.id}: 'at' must be finite, got {split.at}")
            continue
        if at <= 0 or at >= duration:
            errors.append(f"split {split.id}: at {at:g}s is outside the recording (0, {duration:g})")
        if split.episode is not None and split.episode < 0:
            errors.append(f"split {split.id}: episode number must not be negative, got {split.episode}")
        if previous is not None:
            if at <= previous:
                errors.append(f"split {split.id}: at {at:g}s is not after the previous split ({previous:g}s)")
            elif at - previous < MIN_SPLIT_GAP_S:
                errors.append(
                    f"split {split.id}: at {at:g}s is only {at - previous:g}s after the previous split; "
                    f"episodes must be at least {MIN_SPLIT_GAP_S:g}s long"
                )
        previous = at if previous is None or at > previous else previous
        inside = next((it for it in removed if it.start <= at < it.end), None)
        if inside is not None:
            what = "muted" if is_mute(inside) else "removed"
            errors.append(f"split {split.id}: at {at:g}s is inside {what} item {inside.id}")
        region = next((it for it in protected if it.start <= at < it.end), None)
        if region is not None:
            errors.append(f"split {split.id}: at {at:g}s is inside protected region {region.id}")

    owner: dict[int, str] = {}
    if episode is not None:
        owner[int(episode)] = "the manifest"
    for split, number in zip(splits, resolve_episode_numbers(episode, splits)):
        if number is None:
            continue
        if number in owner:
            errors.append(
                f"split {split.id}: episode number {number} is already taken by {owner[number]}; "
                f"two episodes cannot both be written to ep{number:02d}"
            )
            continue
        owner[number] = f"split {split.id}"
    return errors


@dataclass
class AuditResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    total_keep_duration: float = 0.0
    total_cut_duration: float = 0.0
    # Enabled mute spans: audio replaced with room tone, duration untouched.
    # Reported separately because it is never part of total_cut_duration.
    total_muted_duration: float = 0.0
    coverage_ratio: float = 0.0


def sha256_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _effective_keep_spans(plan: EditPlan) -> list[tuple[float, float]]:
    """Spans a filler item may live in, mirroring how apply.py picks what to render.

    Explicit "keep" items win when present. A cut-only plan (the pause
    planner's output) has no keep items: apply.py derives the kept audio as
    the complement of the cuts, so the same complement is used here. All cut
    items count, enabled or not, so that toggling a cut can never make a
    previously valid filler proposal invalid (fail closed).
    """
    keeps = [(it.start, it.end) for it in plan.items if it.kind == "keep"]
    if keeps:
        return keeps
    spans: list[tuple[float, float]] = []
    cursor = 0.0
    for cut in sorted((it for it in plan.items if it.kind == "cut"), key=lambda it: it.start):
        if cut.start > cursor:
            spans.append((cursor, cut.start))
        cursor = max(cursor, cut.end)
    if cursor < plan.source.duration:
        spans.append((cursor, plan.source.duration))
    return spans


def audit_plan(plan: EditPlan, audio_path: Path, *, source_sha256: str | None = None,
               episode: int | None = None) -> AuditResult:
    """Fail-closed validation of an edit plan against the audio file on disk.

    Any single problem (bad hash, unknown kind, out-of-range item, overlap,
    unsorted items) makes the whole plan unusable: ok=False and no partial
    coverage numbers.

    `source_sha256` is keyword-only and must be the digest of `audio_path`
    itself; it only exists so a caller that audits the same file many times in
    a row (autopilot.py runs one audit per candidate edit) does not re-read a
    gigabyte of WAV for every one of them. Anything that is not a 64-character
    lowercase hex digest is a caller bug, not a plan problem, so it raises
    instead of silently turning the only integrity check in the system into a
    no-op. Omit it and the digest is measured here, as always.

    `episode` is the manifest's own episode number, when the caller knows it;
    it only feeds the split episode-number collision check (see `split_errors`).
    """
    errors: list[str] = []
    audio_path = Path(audio_path)
    if source_sha256 is not None and not _SHA256.fullmatch(source_sha256 if isinstance(source_sha256, str) else ""):
        raise ValueError("source_sha256 must be a 64-character lowercase hex digest of audio_path")

    if not audio_path.is_file():
        return AuditResult(ok=False, errors=[f"source audio not found: {audio_path}"])

    actual_sha256 = source_sha256 if source_sha256 is not None else sha256_of_file(audio_path)
    if actual_sha256 != plan.source.sha256:
        errors.append(
            f"source sha256 mismatch: plan has {plan.source.sha256}, file on disk is {actual_sha256}"
        )

    duration = plan.source.duration

    # Item ids address everything downstream: the editor refuses to save a
    # draft whose ids are not unique, undo steps name ids, and `absorbs: <ids>`
    # reasons point at them. A plan that reaches disk with a duplicate locks
    # the part out of the editor until a human hand-edits plan.json, so the
    # gate is here -- fail closed -- and not only in the HTTP layer.
    seen_ids: set[str] = set()
    for item in plan.items:
        if item.id in seen_ids:
            errors.append(f"item {item.id}: duplicate item id")
        seen_ids.add(item.id)

    for item in plan.items:
        if item.kind not in ALLOWED_KINDS:
            errors.append(f"item {item.id}: unknown kind '{item.kind}'")
        if not (math.isfinite(item.start) and math.isfinite(item.end)):
            # NaN/inf compare False against everything, so the range and
            # ordering checks below would silently pass a malformed item;
            # catch it here instead of falling through fail-open.
            errors.append(f"item {item.id}: start/end must be finite, got [{item.start}, {item.end}]")
            continue
        if item.end <= item.start:
            errors.append(f"item {item.id}: end ({item.end}) <= start ({item.start})")
        if item.start < 0 or item.end > duration:
            errors.append(
                f"item {item.id}: range [{item.start}, {item.end}] out of bounds [0, {duration}]"
            )
        if item.gain_db is not None:
            if not math.isfinite(item.gain_db):
                errors.append(f"item {item.id}: gain_db must be finite, got {item.gain_db}")
            elif not (-30.0 <= item.gain_db <= 30.0):
                errors.append(f"item {item.id}: gain_db out of range [-30, 30] dB, got {item.gain_db}")
        if item.fade_in_s is not None:
            if not math.isfinite(item.fade_in_s) or item.fade_in_s < 0:
                errors.append(f"item {item.id}: fade_in_s must be non-negative, got {item.fade_in_s}")
        if item.fade_out_s is not None:
            if not math.isfinite(item.fade_out_s) or item.fade_out_s < 0:
                errors.append(f"item {item.id}: fade_out_s must be non-negative, got {item.fade_out_s}")
        # Fades longer than the clip they sit on render as an afade that never
        # finishes plus an afade=t=out starting at 0: the clip comes out
        # near-silent instead of merely softened at its edges.
        fade_in = item.fade_in_s if item.fade_in_s is not None and math.isfinite(item.fade_in_s) and item.fade_in_s > 0 else 0.0
        fade_out = item.fade_out_s if item.fade_out_s is not None and math.isfinite(item.fade_out_s) and item.fade_out_s > 0 else 0.0
        mode = getattr(item, "mode", "cut")
        if mode not in ALLOWED_ITEM_MODES:
            errors.append(f"item {item.id}: unknown mode '{mode}', allowed: {sorted(ALLOWED_ITEM_MODES)}")
        elif mode != "cut" and item.kind not in REMOVABLE_KINDS:
            errors.append(f"item {item.id}: mode '{mode}' is only valid on {list(REMOVABLE_KINDS)} items, not '{item.kind}'")
        override = getattr(item, "splice", None)
        if override is not None:
            if override.breath is not None and override.breath not in ALLOWED_BREATH_MODES:
                errors.append(
                    f"item {item.id}: splice.breath must be one of {sorted(ALLOWED_BREATH_MODES)}, "
                    f"got '{override.breath}'"
                )
            for name, limit in (("gap_ms", MAX_SPLICE_GAP_MS), ("crossfade_ms", MAX_SPLICE_CROSSFADE_MS)):
                value = getattr(override, name)
                if value is None:
                    continue
                if not math.isfinite(value) or value < 0 or value > limit:
                    errors.append(f"item {item.id}: splice.{name} must be between 0 and {limit:g} ms, got {value}")
        if fade_in + fade_out > (item.end - item.start) + 1e-9:
            errors.append(
                f"item {item.id}: fade_in_s + fade_out_s ({fade_in + fade_out:g}s) "
                f"exceeds the item's duration ({item.end - item.start:g}s)"
            )

    curve = getattr(plan.render, "crossfade_curve", "tri")
    if curve not in ALLOWED_CROSSFADE_CURVES:
        errors.append(f"render.crossfade_curve: unknown curve '{curve}', allowed: {sorted(ALLOWED_CROSSFADE_CURVES)}")

    # Ordering and overlap are contract-level properties of the whole plan:
    # disabled items must still be sorted and non-overlapping so that
    # toggling `enabled` can never turn a valid plan into an invalid one.
    # Only partition kinds (keep/cut/fade) are checked here; filler and repeat
    # items intentionally nest inside a keep item's span (see PARTITION_KINDS).
    partition_items = [it for it in plan.items if it.kind in PARTITION_KINDS]
    sorted_items = sorted(partition_items, key=lambda it: it.start)
    if [it.id for it in partition_items] != [it.id for it in sorted_items]:
        errors.append("items are not sorted by start time")

    for prev, curr in zip(sorted_items, sorted_items[1:]):
        if curr.start < prev.end:
            errors.append(
                f"items {prev.id} and {curr.id} overlap: "
                f"[{prev.start}, {prev.end}) vs [{curr.start}, {curr.end})"
            )

    # Filler and repeat proposals may not overlap another proposal of the same
    # kind, and each one must fall fully inside some "keep" item: a proposal
    # cut can only trim audio that would otherwise be kept, never expand what
    # a "cut" item already removes.
    keep_spans = _effective_keep_spans(plan)
    for kind in NESTED_PROPOSAL_KINDS:
        kind_items = [it for it in plan.items if it.kind == kind]
        sorted_kind_items = sorted(kind_items, key=lambda it: it.start)
        for prev, curr in zip(sorted_kind_items, sorted_kind_items[1:]):
            if curr.start < prev.end:
                errors.append(
                    f"{kind} items {prev.id} and {curr.id} overlap: "
                    f"[{prev.start}, {prev.end}) vs [{curr.start}, {curr.end})"
                )

        for item in kind_items:
            if not any(ks <= item.start and item.end <= ke for ks, ke in keep_spans):
                errors.append(f"{kind} item {item.id}: [{item.start}, {item.end}] is not inside any keep span")

    protected = [item for item in plan.items if item.kind == "protect" and item.enabled]
    for item in plan.items:
        if item.enabled and item.kind in ("cut", "filler", "repeat"):
            if any(item.start < region.end and item.end > region.start for region in protected):
                errors.append(f"item {item.id}: cut overlaps protected audio")

    # Episode boundaries are part of the plan, so they are gated here with
    # everything else: a plan whose splits are unrenderable is not a valid plan.
    errors.extend(split_errors(plan, episode=episode))

    if errors:
        return AuditResult(ok=False, errors=errors)

    enabled_items = [item for item in plan.items if item.enabled]
    total_keep = sum(it.end - it.start for it in enabled_items if it.kind == "keep")
    # An enabled filler or repeat is rendered as a cut by apply.py, so it must
    # count toward the removal budget exactly like a "cut" item; otherwise a
    # plan could pass audit and still remove more audio than max_removed_fraction.
    # A mute leaves the span's duration in the output, so it buys no time and
    # must not be charged against the removal budget; it gets its own cap
    # below instead.
    total_cut = sum(it.end - it.start for it in enabled_items
                    if it.kind in REMOVABLE_KINDS and not is_mute(it))
    total_muted = sum(it.end - it.start for it in enabled_items
                      if it.kind in REMOVABLE_KINDS and is_mute(it))
    enabled_keeps = [it for it in enabled_items if it.kind == "keep"]
    if enabled_keeps:
        # Disabled partition cuts restore the gaps carved out of explicit keeps.
        total_keep += sum(it.end - it.start for it in plan.items if it.kind == "cut" and not it.enabled)
    total_keep -= sum(
        f.end - f.start
        for f in enabled_items
        if f.kind in NESTED_PROPOSAL_KINDS and not is_mute(f)
        and any(k.start <= f.start and f.end <= k.end for k in enabled_keeps)
    )
    # A muted `cut` keeps its audio in the output, but the editor carved the
    # enclosing keep around it when the cut was made, so the span sits in
    # neither total_keep nor total_cut and coverage would report it as gone.
    total_keep += sum(
        it.end - it.start
        for it in enabled_items
        if it.kind == "cut" and is_mute(it)
        and not any(k.start <= it.start and it.end <= k.end for k in enabled_keeps)
    )
    max_fraction = plan.profile.max_removed_fraction
    if not math.isfinite(max_fraction) or max_fraction < 0 or max_fraction > 1:
        return AuditResult(ok=False, errors=[f"profile max_removed_fraction is invalid: {max_fraction}"])
    if duration <= 0 or (total_cut > 0 and total_cut / duration >= max_fraction):
        return AuditResult(
            ok=False,
            errors=[f"enabled cuts remove {total_cut / duration:.1%} of source; limit is < {max_fraction:.1%}"],
        )
    # Separate ceiling, separate wording: muting half an episode removes no
    # time at all, so the removal message above would read as a lie.
    if total_muted > 0 and total_muted / duration >= max_fraction:
        return AuditResult(
            ok=False,
            errors=[f"enabled mutes silence {total_muted / duration:.1%} of source; limit is < {max_fraction:.1%}"],
        )
    coverage_ratio = total_keep / duration if duration > 0 else 0.0

    return AuditResult(
        ok=True,
        errors=[],
        total_keep_duration=total_keep,
        total_cut_duration=total_cut,
        total_muted_duration=total_muted,
        coverage_ratio=coverage_ratio,
    )
