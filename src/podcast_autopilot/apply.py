from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .audit import ALLOWED_CROSSFADE_CURVES
from .config import AppConfig
from .ffmpeg import run_ffmpeg
from .plan import EditPlan, PlanItem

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


def _build_filter_complex(segments: list[_RenderSegment], crossfade_seconds: float, curve: str = "tri") -> tuple[str, str]:
    # `curve` is interpolated straight into -filter_complex. audit_plan rejects
    # an unknown curve, but apply_plan is also reachable from paths that never
    # audited (a hand-edited plan.json), so the boundary refuses it too rather
    # than letting "tri[x];amovie=..." become a filtergraph.
    if curve not in ALLOWED_CROSSFADE_CURVES:
        raise ValueError(f"unknown crossfade curve {curve!r}, allowed: {sorted(ALLOWED_CROSSFADE_CURVES)}")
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
        base_d = FILLER_CROSSFADE_SECONDS if segments[idx].fade_before else crossfade_seconds
        min_seg_duration = min(segments[idx - 1].end - segments[idx - 1].start, segments[idx].end - segments[idx].start)
        d = max(0.001, min(base_d, min_seg_duration / 2))
        out_label = f"xf{idx}"
        if base_d == 0:
            parts.append(f"[{current}][{labels[idx]}]concat=n=2:v=0:a=1[{out_label}]")
        else:
            parts.append(f"[{current}][{labels[idx]}]acrossfade=d={d:.6f}:c1={curve}:c2={curve}[{out_label}]")
        current = out_label
    return ";".join(parts), current


def apply_plan(plan: EditPlan, audio_path: Path, out_dir: Path, config: AppConfig | None = None) -> Path:
    """Render the plan's enabled 'keep' segments to <out_dir>/<stem>/<stem>.edited.wav.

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
    return output_path
