from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import splice as splice_mod
from .audit import ALLOWED_CROSSFADE_CURVES
from .config import AppConfig
from .ffmpeg import run_ffmpeg
from .plan import EditPlan, PlanItem
from .splice import Join

FILLER_CROSSFADE_SECONDS = 0.015


@dataclass
class _RenderSegment:
    start: float
    end: float
    # True when this segment's start boundary was created by carving an
    # enabled filler/repeat cut out of a keep item, rather than being an
    # original plan boundary; the join before it then uses
    # FILLER_CROSSFADE_SECONDS instead of the plan's configured crossfade.
    fade_before: bool = False
    gain_db: float | None = None
    fade_in_s: float | None = None
    fade_out_s: float | None = None
    # Per-join splice decisions (splice.refine_segments), all describing the
    # join *before* this segment. None means "use the plan's own crossfade",
    # which is what every render did before the splice engine existed.
    crossfade_s: float | None = None
    curve: str | None = None
    gap_s: float = 0.0
    room_tone_start: float | None = None


def _carve_filler_cuts(
    keep_items: list[PlanItem],
    filler_items: list[PlanItem],
    padding_start_s: float = 0.0,
    padding_end_s: float = 0.0,
    unpadded_items: list[PlanItem] | None = None,
) -> list[_RenderSegment]:
    """Cut enabled nested-proposal items (filler, repeat, ...) out of the keep items that contain them.

    `filler_items` get `padding_start_s`/`padding_end_s` applied when carving;
    `unpadded_items` (e.g. repeat items, whose spans come straight from exact
    transcript segment boundaries) are carved as-is. Containment
    (`item.start >= keep.start and item.end <= keep.end`) is always checked
    against each item's *original*, unpadded start/end -- padding is applied
    only to the cut extent afterwards and clamped to (cursor, keep.end), so a
    filler near a keep boundary is never dropped just because padding alone
    would push its cut past that boundary.

    Only looks at start/end/enabled, not kind, so it works for any item kind
    that audit.py guarantees nests fully inside some keep item and doesn't
    overlap another item of the same kind -- cross-kind overlap (e.g. a
    filler and a repeat covering the same span) is still handled correctly
    by the cursor-clamped subtraction below, which never emits a negative
    length or duplicate segment.
    """
    # Sort by the *padded* cut start (item.start - pad_start), not the raw
    # plan start: containment is judged on original bounds, but the order in
    # which cuts are carved must reflect where they'll actually land once
    # padding is applied. Otherwise a later-starting filler whose padding
    # pulls its cut earlier than an already-processed item's cut can retain
    # audio between the two that was supposed to be removed (T-0023-P2-F2
    # review finding): keep [0,10], repeat [2,2.1], filler [2.15,2.3] with
    # start padding 0.2 -- sorting by raw start processes the repeat first
    # and locks in a [0,2) segment before the filler's padded start (1.95)
    # is even considered.
    enabled = sorted(
        [(f, padding_start_s, padding_end_s) for f in filler_items if f.enabled]
        + [(u, 0.0, 0.0) for u in (unpadded_items or []) if u.enabled],
        key=lambda pair: pair[0].start - pair[1],
    )
    segments: list[_RenderSegment] = []
    for keep in sorted(keep_items, key=lambda it: it.start):
        cursor = keep.start
        fade_before = False
        inside = [pair for pair in enabled if pair[0].start >= keep.start and pair[0].end <= keep.end]
        first_index = len(segments)
        for item, pad_start, pad_end in inside:
            cut_start = max(cursor, item.start - pad_start)
            cut_end = min(keep.end, item.end + pad_end)
            if cut_start > cursor:
                segments.append(_RenderSegment(cursor, cut_start, fade_before=fade_before, gain_db=keep.gain_db))
                fade_before = True
            cursor = max(cursor, cut_end)
        if keep.end > cursor:
            segments.append(_RenderSegment(cursor, keep.end, fade_before=fade_before, gain_db=keep.gain_db))
        # A keep's clip fades belong to the clip, not to each fragment carving
        # leaves behind: copying them onto every sub-segment fades the signal
        # to silence at every filler splice instead of once at the clip edges.
        # gain_db is per-sample and does belong on all of them.
        if len(segments) > first_index:
            segments[first_index].fade_in_s = keep.fade_in_s
            segments[-1].fade_out_s = keep.fade_out_s
    return segments


def _derive_keeps(spans: list[tuple[float, float]], source_keeps: list[PlanItem]) -> list[PlanItem]:
    """Rebuild keep items over `spans` (the complement of the enabled cuts),
    carrying clip gain/fade across from the original keep item covering each span.

    The editor's normal plan shape is one identity keep(0, duration) plus N
    cut items, so without this the user's gain_db/fade_in_s/fade_out_s -- which
    only ever live on keep items -- would be dropped on every plan that has a
    cut. Ownership is decided by longest overlap, so a span straddling two
    keeps inherits from the one that contributes most of its audio.

    A source keep's fade_in_s lands on the first span it owns and its
    fade_out_s on the last: splitting a clip with cuts must not multiply one
    pair of clip fades into a fade at every splice.
    """
    owners: list[PlanItem | None] = []
    items: list[PlanItem] = []
    for idx, (start, end) in enumerate(spans):
        owner: PlanItem | None = None
        best_overlap = 0.0
        for keep in source_keeps:
            overlap = min(end, keep.end) - max(start, keep.start)
            if overlap > best_overlap:
                best_overlap = overlap
                owner = keep
        owners.append(owner)
        items.append(
            PlanItem(
                id=f"derived-{idx}",
                kind="keep",
                start=start,
                end=end,
                gain_db=owner.gain_db if owner is not None else None,
            )
        )
    for idx, owner in enumerate(owners):
        if owner is None:
            continue
        owned = [pos for pos, other in enumerate(owners) if other is owner]
        items[idx] = items[idx].model_copy(
            update={
                "fade_in_s": owner.fade_in_s if idx == owned[0] else None,
                "fade_out_s": owner.fade_out_s if idx == owned[-1] else None,
            }
        )
    return items


def _join_plan(segments: list[_RenderSegment], idx: int, crossfade_seconds: float) -> tuple[float, float, float, float]:
    """`(base_d, d_left, d_right, gap_s)` for the join before `segments[idx]`.

    One place decides join geometry, so the filtergraph and the output
    positions recorded on each Join cannot drift apart.
    """
    previous, segment = segments[idx - 1], segments[idx]
    base_d = splice_mod.join_crossfade(segment, crossfade_seconds, FILLER_CROSSFADE_SECONDS)
    previous_duration = previous.end - previous.start
    duration = segment.end - segment.start
    gap = segment.gap_s if (segment.gap_s > 0 and segment.room_tone_start is not None) else 0.0
    if base_d == 0:
        return 0.0, 0.0, 0.0, gap
    if gap > 0:
        return base_d, max(0.001, min(base_d, previous_duration / 2, gap / 2)), max(0.001, min(base_d, gap / 2, duration / 2)), gap
    return base_d, max(0.001, min(base_d, previous_duration / 2, duration / 2)), 0.0, 0.0


def _join_output_times(segments: list[_RenderSegment], crossfade_seconds: float) -> dict[int, float]:
    """Where each join lands in the rendered file, for `measure_joins`."""
    if not segments:
        return {}
    positions: dict[int, float] = {}
    total = segments[0].end - segments[0].start
    for idx in range(1, len(segments)):
        _base_d, d_left, d_right, gap = _join_plan(segments, idx, crossfade_seconds)
        positions[idx] = total - d_left / 2.0
        total += gap - d_left
        total += (segments[idx].end - segments[idx].start) - d_right
    return positions


def _build_filter_complex(segments: list[_RenderSegment], crossfade_seconds: float, curve: str = "tri") -> tuple[str, str]:
    # `curve` is interpolated straight into -filter_complex. audit_plan rejects
    # an unknown curve, but apply_plan is also reachable from paths that never
    # audited (a hand-edited plan.json), so the boundary refuses it too rather
    # than letting "tri[x];amovie=..." become a filtergraph.
    if curve not in ALLOWED_CROSSFADE_CURVES:
        raise ValueError(f"unknown crossfade curve {curve!r}, allowed: {sorted(ALLOWED_CROSSFADE_CURVES)}")
    for segment in segments:
        if segment.curve is not None and segment.curve not in ALLOWED_CROSSFADE_CURVES:
            raise ValueError(f"unknown crossfade curve {segment.curve!r}, allowed: {sorted(ALLOWED_CROSSFADE_CURVES)}")
    parts: list[str] = []
    labels: list[str] = []
    for idx, seg in enumerate(segments):
        label = f"seg{idx}"
        filters = [f"atrim=start={seg.start:.6f}:end={seg.end:.6f}", "asetpts=PTS-STARTPTS"]
        if seg.gain_db is not None and abs(seg.gain_db) > 1e-4:
            filters.append(f"volume={seg.gain_db:.2f}dB")
        if seg.fade_in_s is not None and seg.fade_in_s > 0:
            filters.append(f"afade=t=in:st=0:d={seg.fade_in_s:.4f}:curve={curve}")
        if seg.fade_out_s is not None and seg.fade_out_s > 0:
            dur = max(0.0, seg.end - seg.start)
            st = max(0.0, dur - seg.fade_out_s)
            filters.append(f"afade=t=out:st={st:.4f}:d={seg.fade_out_s:.4f}:curve={curve}")
        parts.append(f"[0:a]{','.join(filters)}[{label}]")
        labels.append(label)

    if len(labels) == 1:
        return ";".join(parts), labels[0]

    current = labels[0]
    for idx in range(1, len(labels)):
        segment = segments[idx]
        base_d, d_left, d_right, gap = _join_plan(segments, idx, crossfade_seconds)
        join_curve = segment.curve or curve
        if gap > 0:
            # Room tone copied from the quietest part of the source, so a join
            # that needs a pause gets the room's own noise floor rather than
            # digital silence.
            tone = f"gap{idx}"
            start = float(segment.room_tone_start or 0.0)
            parts.append(f"[0:a]atrim=start={start:.6f}:end={start + gap:.6f},asetpts=PTS-STARTPTS[{tone}]")
            current = _append_join(parts, current, tone, base_d, d_left, join_curve, f"xg{idx}")
            current = _append_join(parts, current, labels[idx], base_d, d_right, join_curve, f"xf{idx}")
            continue
        current = _append_join(parts, current, labels[idx], base_d, d_left, join_curve, f"xf{idx}")
    return ";".join(parts), current


def _append_join(parts: list[str], left: str, right: str, base_d: float, d: float, curve: str, out_label: str) -> str:
    if base_d == 0:
        parts.append(f"[{left}][{right}]concat=n=2:v=0:a=1[{out_label}]")
    else:
        parts.append(f"[{left}][{right}]acrossfade=d={d:.6f}:c1={curve}:c2={curve}[{out_label}]")
    return out_label


def apply_plan(plan: EditPlan, audio_path: Path, out_dir: Path, config: AppConfig | None = None) -> Path:
    """Render the plan's enabled 'keep' segments to <out_dir>/<stem>/<stem>.edited.wav.

    A thin wrapper over `apply_plan_with_joins` that drops the join report and
    skips post-render measurement: the editor's preview renders on every
    keystroke-ish interaction and must not pay for QC it never shows.

    Segments are joined with a short acrossfade (plan.render.crossfade_ms) at
    each join. Assumes audit_plan() has already passed for this plan.

    Clip gain/fade (gain_db, fade_in_s, fade_out_s) is honoured on `keep` items
    only, including the keeps this function derives from the cut complement
    (see _derive_keeps). The same fields on a `cut`, `filler` or `repeat` item
    are deliberately **ignored**: those spans are removed from the output by
    definition, so there is no audio left to gain or fade. audit_plan() permits
    them there -- the editor writes gain/fade onto whichever item the inspector
    has selected, which is usually a cut -- so a plan carrying them is valid,
    it simply renders as if they were absent.
    """
    return apply_plan_with_joins(plan, audio_path, out_dir, config, measure=False)[0]


def apply_plan_with_joins(
    plan: EditPlan,
    audio_path: Path,
    out_dir: Path,
    config: AppConfig | None = None,
    *,
    transcript: dict | None = None,
    measure: bool = True,
) -> tuple[Path, list[Join]]:
    """`apply_plan`, plus the splice engine's report for every join it rendered.

    With `config.splice.enabled` the approved spans are refined at render time
    (see splice.py); without a splice block -- `config=None`, or a config that
    predates it -- this renders byte-identically to the original `apply_plan`.
    `measure` runs the post-render join QC (rule 8) and fills in each join's
    score and flags.
    """
    audio_path = Path(audio_path)
    stem = audio_path.stem
    target_dir = Path(out_dir) / stem
    target_dir.mkdir(parents=True, exist_ok=True)
    output_path = target_dir / f"{stem}.edited.wav"

    cuts = sorted((item for item in plan.items if item.enabled and item.kind == "cut"), key=lambda it: it.start)
    if cuts:
        spans: list[tuple[float, float]] = []
        cursor = 0.0
        for cut in cuts:
            if cut.start > cursor:
                spans.append((cursor, cut.start))
            cursor = cut.end
        if cursor < plan.source.duration:
            spans.append((cursor, plan.source.duration))
        # Synthesising the keeps from the cut complement discards the user's
        # own keep items, so their clip gain/fade has to be carried over
        # explicitly -- see _derive_keeps.
        keep_items = _derive_keeps(
            spans,
            sorted((item for item in plan.items if item.enabled and item.kind == "keep"), key=lambda it: it.start),
        )
    else:
        keep_items = sorted((item for item in plan.items if item.enabled and item.kind == "keep"), key=lambda it: it.start)
        # With explicit keeps, disabling the final cut must fill its carved gap.
        # Cut-only plans already fall back to the whole source below.
        if keep_items:
            keep_items = sorted([*keep_items, *(
                item.model_copy(update={"kind": "keep", "enabled": True})
                for item in plan.items if item.kind == "cut" and not item.enabled
            )], key=lambda it: it.start)
        if not keep_items:
            keep_items = [PlanItem(id="derived-0", kind="keep", start=0.0, end=plan.source.duration)]

    # Restoring an edit is not a splice: adjacent source ranges must remain
    # sample-contiguous rather than acquire another crossfade/time reduction.
    merged_keeps: list[PlanItem] = []
    for item in keep_items:
        if merged_keeps and abs(merged_keeps[-1].end - item.start) < 1e-9:
            merged_keeps[-1] = merged_keeps[-1].model_copy(update={"end": item.end})
        else:
            merged_keeps.append(item)
    keep_items = merged_keeps

    # _carve_filler_cuts doesn't look at `.kind`, only start/end/enabled, so a
    # "repeat" item -- audit-guaranteed to nest in a keep span exactly like a
    # filler -- can be carved the same way. Repeat spans come straight from
    # exact transcript segment boundaries (no onset-timing slop to correct
    # for), so only filler items get the configured padding; padding is
    # applied inside _carve_filler_cuts (after the containment check, clamped
    # to the containing keep span) rather than baked into each filler's
    # start/end up front, so a filler whose padded cut would extend past a
    # keep boundary is still recognized as contained and carved, not dropped.
    filler_items = [item for item in plan.items if item.kind == "filler"]
    repeat_items = [item for item in plan.items if item.kind == "repeat"]
    padding_start = getattr(config, "filler_carve_padding_start_s", 0.0) if config else 0.0
    padding_end = getattr(config, "filler_carve_padding_end_s", 0.0) if config else 0.0
    segments = _carve_filler_cuts(
        keep_items,
        filler_items,
        padding_start_s=padding_start,
        padding_end_s=padding_end,
        unpadded_items=repeat_items,
    )
    if not segments:
        raise ValueError("plan has no audio left to render after filler/repeat cuts")

    # Splice refinement runs between carving and rendering: it only ever moves
    # a boundary into silence or a breath, and the protected-region check below
    # is deliberately applied to the *refined* segments, so a refinement that
    # somehow reached into protected audio fails the render instead of shipping.
    joins: list[Join] = []
    splice_cfg = splice_mod.splice_config(config)
    splice_silence_db: float | None = None
    if splice_cfg is not None and splice_cfg.enabled:
        # Resolved once for the source: a relative `silence_db` otherwise costs
        # one loudness pass here and another on the rendered file, and the
        # scorer would judge the join against a different threshold than the
        # refinement did.
        splice_silence_db, _ = splice_mod.silence_threshold(splice_cfg, audio_path, config)
        joins = splice_mod.analyze_joins(plan, audio_path, transcript, config)
        if joins:
            segments = splice_mod.refine_segments(segments, joins)
            if not segments:
                raise ValueError("plan has no audio left to render after splice refinement")

    for region in (item for item in plan.items if item.kind == "protect" and item.enabled):
        if not any(segment.start <= region.start and segment.end >= region.end for segment in segments):
            raise ValueError(f"Protected audio {region.id} would be removed, including configured cut padding")

    configured_d = plan.render.crossfade_ms / 1000.0
    curve = getattr(plan.render, "crossfade_curve", "tri") or "tri"
    filter_complex, out_label = _build_filter_complex(segments, configured_d, curve=curve)

    args = [
        "-i", str(audio_path),
        "-filter_complex", filter_complex,
        "-map", f"[{out_label}]",
        str(output_path),
    ]
    run_ffmpeg(args, config)

    if joins:
        _record_output_times(segments, joins, configured_d)
        if measure:
            splice_mod.measure_joins(output_path, joins, config, silence_db=splice_silence_db)
    return output_path, joins


def _record_output_times(segments: list[_RenderSegment], joins: list[Join], crossfade_seconds: float) -> None:
    """Map each join to its position in the rendered file.

    A cut at the very start or end of a part leaves one segment edge and no
    join in the output; those joins keep `output_time = None` and are simply
    not measured.
    """
    positions = _join_output_times(segments, crossfade_seconds)
    for idx, time in positions.items():
        boundary = segments[idx].start
        match = min(
            (join for join in joins if join.output_time is None),
            key=lambda join: abs(join.refined[1] - boundary),
            default=None,
        )
        if match is not None and abs(match.refined[1] - boundary) <= 1e-3:
            match.output_time = time
