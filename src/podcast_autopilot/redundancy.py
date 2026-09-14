from __future__ import annotations

from .plan import PlanItem
from .transcribe import Segment

REPEAT_MATCH_TOLERANCE_S = 0.001
_NGRAM_SIZE = 4


def _char_ngrams(text: str, n: int = _NGRAM_SIZE) -> set[str]:
    if len(text) < n:
        return {text} if text else set()
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    if union == 0:
        return 0.0
    return len(a & b) / union


def detect_repeats(
    segments: list[Segment],
    min_similarity: float = 0.6,
    window_s: float = 120.0,
    min_chars: int = 6,
) -> list[dict]:
    """Flag near-duplicate segments (likely retakes) close together in time.

    Every pair of segments whose start times fall within `window_s` of each
    other is compared by character 4-gram Jaccard similarity; a pair only
    counts when both segments' stripped text is at least `min_chars` long
    (short emphasis repeats like "對對對" are never flagged). Matches are
    grouped transitively into clusters (A~B and B~C groups A, B and C even
    if A and C alone fall below `min_similarity`); for each cluster with more
    than one member, every member except the last one by start time is
    emitted as a candidate -- the last is the presumed keeper.
    """
    n = len(segments)
    stripped = [seg.text.strip() for seg in segments]
    grams = [_char_ngrams(t) for t in stripped]

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    best_similarity = [0.0] * n

    for i in range(n):
        if len(stripped[i]) < min_chars:
            continue
        for j in range(i + 1, n):
            if len(stripped[j]) < min_chars:
                continue
            if abs(segments[j].start - segments[i].start) > window_s:
                continue
            sim = _jaccard(grams[i], grams[j])
            if sim >= min_similarity:
                union(i, j)
                if sim > best_similarity[i]:
                    best_similarity[i] = sim
                if sim > best_similarity[j]:
                    best_similarity[j] = sim

    clusters: dict[int, list[int]] = {}
    for i in range(n):
        if best_similarity[i] <= 0.0:
            continue
        clusters.setdefault(find(i), []).append(i)

    candidates: list[dict] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda idx: segments[idx].start)
        for idx in ordered[:-1]:
            seg = segments[idx]
            candidates.append(
                {
                    "start": seg.start,
                    "end": seg.end,
                    "text": stripped[idx],
                    "similarity": round(best_similarity[idx], 3),
                }
            )

    candidates.sort(key=lambda c: c["start"])
    return candidates


def _repeat_index(item_id: str) -> int:
    try:
        return int(item_id.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0


def _find_matching_repeat(
    candidate: dict,
    existing_repeats: list[PlanItem],
    matched_ids: set[str],
) -> PlanItem | None:
    """Find the existing repeat item corresponding to `candidate`.

    Matches either an exact boundary match within REPEAT_MATCH_TOLERANCE_S,
    or the best-overlapping span when re-detection shifted the boundaries
    slightly (mirrors `transcribe._find_matching_filler`).
    """
    for it in existing_repeats:
        if it.id in matched_ids:
            continue
        if (
            abs(it.start - candidate["start"]) <= REPEAT_MATCH_TOLERANCE_S
            and abs(it.end - candidate["end"]) <= REPEAT_MATCH_TOLERANCE_S
        ):
            return it

    cand_start = candidate["start"]
    cand_end = candidate["end"]

    best_match: PlanItem | None = None
    best_score = -1.0
    for it in existing_repeats:
        if it.id in matched_ids:
            continue
        overlap = min(it.end, cand_end) - max(it.start, cand_start)
        if overlap > 0 and overlap > best_score:
            best_score = overlap
            best_match = it

    return best_match


def merge_repeat_items(
    existing_items: list[PlanItem],
    candidates: list[dict],
) -> list[PlanItem]:
    """Return the plan's item list with repeat proposals replaced by `candidates`, idempotently.

    Same re-run stability contract as `transcribe.merge_filler_items`: a
    candidate matching an existing repeat item (exact or overlapping after a
    small boundary shift) updates that item's span/reason while preserving
    its id and any `enabled=true` a human already set; unmatched disabled
    proposals are dropped, unmatched enabled items are kept, and remaining
    candidates become new disabled proposals numbered after the highest
    surviving repeat index.
    """
    non_repeat = [it for it in existing_items if it.kind != "repeat"]
    existing_repeats = [it for it in existing_items if it.kind == "repeat"]

    kept: list[PlanItem] = []
    unmatched: list[dict] = []
    matched_ids: set[str] = set()
    for c in candidates:
        match = _find_matching_repeat(c, existing_repeats, matched_ids)
        if match is not None:
            matched_ids.add(match.id)
            # `model_copy`, never a fresh `PlanItem`: see
            # `transcribe.merge_filler_items` -- rebuilding drops `mode`,
            # `gain_db`, the fade fields, `splice` and `provenance`, so a
            # muted repeat came back as a real removal (Part F review H3).
            kept.append(match.model_copy(update={
                "start": c["start"],
                "end": c["end"],
                "reason": f"repeat:{c['similarity']:.2f}",
                "confidence": float(c["similarity"]),
            }))
        else:
            unmatched.append(c)

    for it in existing_repeats:
        if it.id not in matched_ids and it.enabled:
            kept.append(it)

    next_index = max((_repeat_index(it.id) for it in kept), default=0) + 1
    new_items = repeat_plan_items(unmatched, start_index=next_index)
    return sorted(non_repeat + kept + new_items, key=lambda it: it.start)


def repeat_plan_items(candidates: list[dict], start_index: int = 1) -> list[PlanItem]:
    """Build disabled 'repeat' PlanItems (proposals only) from detect_repeats() output."""
    items = []
    for offset, c in enumerate(candidates):
        idx = start_index + offset
        items.append(
            PlanItem(
                id=f"repeat-{idx:04d}",
                kind="repeat",
                start=round(c["start"], 3),
                end=round(c["end"], 3),
                reason=f"repeat:{c['similarity']:.2f}",
                enabled=False,
                confidence=float(c["similarity"]),
            )
        )
    return items
