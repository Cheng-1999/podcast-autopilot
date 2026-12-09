"""Cut-list export: what this plan removes, as JSON or a CMX3600 EDL.

The editor, the receipt and the rendered WAV all answer "what did we do to
this part" in their own shape; an EDL answers it in the one shape every other
editing tool can read, so a human can take the machine's decisions into
Resolve, Premiere or Reaper and finish the job by hand.

Two rules hold throughout:

1. What is exported is what would be *rendered*, not what the human typed: a
   refined span (splice.py) is reported alongside the requested one, and the
   EDL's source timecodes are the refined ones, because that is where the
   audio is actually taken from.
2. A muted span is not a removal. It keeps its duration in the output, so it
   never splits an EDL event; it is reported as a comment on the event that
   contains it, and the JSON row carries `mode: "mute"`.
"""
from __future__ import annotations

import math
from pathlib import Path

from . import splice as splice_mod
from .plan import EditPlan, is_mute

EDL_FPS = 25
REMOVABLE_KINDS = ("cut", "filler", "repeat")


def seconds_to_timecode(seconds: float, fps: int = EDL_FPS) -> str:
    """`HH:MM:SS:FF` at `fps`, truncating rather than rounding.

    Truncation is what an NLE does when it maps a sample position onto a frame
    boundary: 100.5 s at 25 fps is frame 2512 (`00:01:40:12`), not 2513. A
    rounded timecode would put the cut one frame past the audio it names.
    """
    if not math.isfinite(seconds) or seconds < 0:
        seconds = 0.0
    frames = int(seconds * fps)
    whole, frame = divmod(frames, fps)
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}:{frame:02d}"


def _refined_by_id(plan: EditPlan, audio_path: Path | None, transcript: dict | None, config) -> dict[str, tuple[float, float]]:
    """`{item id: refined span}` from the splice engine, or `{}` without one.

    A cut list must describe the render, and with `splice.enabled` the render
    does not use the requested span. Analysis failures degrade to the
    requested spans rather than failing the download: a cut list of the
    approved decisions is still useful, a 500 is not.
    """
    if audio_path is None or not Path(audio_path).is_file():
        return {}
    try:
        joins = splice_mod.analyze_joins(plan, Path(audio_path), transcript, config)
    except (OSError, ValueError):
        return {}
    return {
        join.cut_id: (float(join.refined[0]), float(join.refined[1]))
        for join in joins
        if join.cut_id and join.gap_source != "mute"
    }


def _rows(plan: EditPlan, refined: dict[str, tuple[float, float]]) -> list[dict]:
    rows: list[dict] = []
    for item in sorted((it for it in plan.items if it.enabled and it.kind in REMOVABLE_KINDS),
                       key=lambda it: (it.start, it.end)):
        span = refined.get(item.id, (float(item.start), float(item.end)))
        rows.append({
            "id": item.id,
            "kind": item.kind,
            "mode": "mute" if is_mute(item) else "cut",
            "source_in": round(float(item.start), 6),
            "source_out": round(float(item.end), 6),
            "refined_in": round(span[0], 6),
            "refined_out": round(span[1], 6),
            "reason": item.reason or "",
        })
    return rows


def cutlist_rows(plan: EditPlan, audio_path: Path | None = None, transcript: dict | None = None,
                 config=None) -> list[dict]:
    """The enabled removals and mutes of `plan`, requested and refined."""
    return _rows(plan, _refined_by_id(plan, audio_path, transcript, config))


def _kept_spans(plan: EditPlan, rows: list[dict]) -> list[tuple[float, float]]:
    """Complement of the *removed* spans (mutes keep their time, so they stay)."""
    duration = float(plan.source.duration)
    removals = sorted((row["refined_in"], row["refined_out"]) for row in rows if row["mode"] != "mute")
    spans: list[tuple[float, float]] = []
    cursor = 0.0
    for start, end in removals:
        start, end = max(0.0, min(start, duration)), max(0.0, min(end, duration))
        if start > cursor:
            spans.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < duration:
        spans.append((cursor, duration))
    return [span for span in spans if span[1] - span[0] > 1e-9]


def render_edl(plan: EditPlan, rows: list[dict], title: str, fps: int = EDL_FPS) -> str:
    """A CMX3600 EDL: one event per kept segment, comments carrying the ids.

    Record timecode is cumulative over the kept segments, so the EDL describes
    the edited timeline; source timecode is where each segment comes from in
    the original part. Muted spans are not events -- they never interrupt a
    kept segment -- so they ride along as `M2`-style lines on the event that
    contains them, which is the CMX convention for "this event is not played
    straight" and is what an NLE ignores gracefully if it does not read them.
    """
    mutes = [row for row in rows if row["mode"] == "mute"]
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    record = 0.0
    for index, (start, end) in enumerate(_kept_spans(plan, rows), start=1):
        length = end - start
        lines.append(
            f"{index:03d}  AX       AA     C        "
            f"{seconds_to_timecode(start, fps)} {seconds_to_timecode(end, fps)} "
            f"{seconds_to_timecode(record, fps)} {seconds_to_timecode(record + length, fps)}"
        )
        lines.append(f"* FROM CLIP NAME: {title}")
        for row in rows:
            if row["mode"] == "mute":
                continue
            if abs(row["refined_in"] - end) < 1e-6:
                lines.append(f"* CUT: {row['id']} {row['kind']} "
                             f"{row['refined_in']:.3f}-{row['refined_out']:.3f}"
                             + (f" {row['reason']}" if row["reason"] else ""))
        for row in mutes:
            if row["source_in"] >= start - 1e-9 and row["source_in"] < end:
                offset = record + (row["source_in"] - start)
                lines.append(f"M2   AX             MUTE        {seconds_to_timecode(offset, fps)}")
                lines.append(f"* MUTE: {row['id']} {row['kind']} "
                             f"{row['source_in']:.3f}-{row['source_out']:.3f}"
                             + (f" {row['reason']}" if row["reason"] else ""))
        lines.append("")
        record += length
    return "\n".join(lines).rstrip("\n") + "\n"
