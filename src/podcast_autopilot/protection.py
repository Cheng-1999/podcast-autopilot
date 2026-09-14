"""Carry human no-cut constraints across same-source automated replanning.

Superseded in the `plan-pauses` stage by `plan.merge_replan` (Part F1), which
carries protected regions over along with every *other* human decision in the
plan rather than protections alone. Kept as the narrow, well-tested rule for
any caller that only has the two plans and only cares about protections.
"""
from .plan import EditPlan


def carry_protections(previous: EditPlan, proposed: EditPlan) -> EditPlan:
    regions = [item for item in previous.items if item.kind == "protect"]
    if not regions:
        return proposed
    if previous.source.sha256 != proposed.source.sha256:
        if not any(region.enabled for region in regions):
            # Disabled annotations refer to old source coordinates, not the new audio.
            return proposed
        raise ValueError("Source audio changed; protected regions require explicit review before replanning")
    items = [item.model_copy(deep=True) for item in proposed.items if item.kind != "protect"]
    for item in items:
        if item.kind in ("cut", "filler", "repeat") and any(region.enabled and item.start < region.end and item.end > region.start for region in regions):
            item.enabled = False
    return proposed.model_copy(update={"items": sorted([*items, *regions], key=lambda item: item.start)})
