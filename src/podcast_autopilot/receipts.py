from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .audit import sha256_of_file
from .config import AppConfig
from .ffmpeg import ffmpeg_version, measure_loudness
from .plan import EditPlan
from .splice import splice_receipt_block

RECEIPT_SCHEMA_ID = "podcast-autopilot.receipt/v1"


def write_receipt(
    plan: EditPlan,
    source_path: Path,
    plan_path: Path,
    output_path: Path,
    out_dir: Path,
    config: AppConfig | None = None,
    joins: list | None = None,
    plan_sha256: str | None = None,
    segments: list[dict] | None = None,
) -> Path:
    """Write `<out_dir>/receipt.json` for one rendered part.

    `joins` are the splice engine's per-join decisions and measured scores
    (see splice.py). They are additive: the receipt schema id is unchanged,
    and a caller that renders without the splice engine writes exactly the
    receipt it wrote before.

    `segments` is the render's source->output map (apply.segment_map), the
    one record of where each kept span landed in the edited file. Episode
    splitting reads it back to turn a split's source time into the output
    offset to cut at. Additive and omitted when None, so a caller that renders
    without it writes exactly the receipt it wrote before.

    `plan_sha256` is the digest of the plan bytes that were actually rendered.
    It exists for the dashboard's export job, where the human may save the plan
    during the minutes a render takes: hashing `plan_path` afterwards would
    make the receipt claim a plan this file was never rendered from, and the
    freshness check would call a stale export current. Callers that hold the
    plan file still (the pipeline) leave it None and the file is hashed.
    """
    source_path = Path(source_path)
    plan_path = Path(plan_path)
    output_path = Path(output_path)

    loudness = measure_loudness(output_path, config)

    def finite_measurement(key: str) -> float | None:
        value = float(loudness.get(key, "nan"))
        return value if math.isfinite(value) else None

    receipt = {
        "schema": RECEIPT_SCHEMA_ID,
        "created": datetime.now(timezone.utc).isoformat(),
        "source": {
            "path": str(source_path),
            "sha256": sha256_of_file(source_path),
        },
        "plan": {
            "path": str(plan_path),
            "sha256": plan_sha256 or sha256_of_file(plan_path),
        },
        "output": {
            "path": str(output_path),
            "sha256": sha256_of_file(output_path),
        },
        "edit": {
            "seconds_removed": sum(
                item.end - item.start
                for item in plan.items
                if item.enabled and item.kind in ("cut", "filler")
            ),
            "predicted_duration": plan.predicted_duration,
        },
        "ffmpeg_version": ffmpeg_version(config),
        "loudness": {
            "input_i": finite_measurement("input_i"),
            "input_tp": finite_measurement("input_tp"),
            "input_lra": finite_measurement("input_lra"),
            "input_thresh": finite_measurement("input_thresh"),
        },
    }

    if segments is not None:
        receipt["segments"] = [dict(segment) for segment in segments]

    if joins is not None:
        receipt["joins"] = [join.to_dict() if hasattr(join, "to_dict") else dict(join) for join in joins]
        receipt["splice"] = splice_receipt_block(config)

    receipt_path = Path(out_dir) / "receipt.json"
    data = json.dumps(receipt, indent=2, allow_nan=False)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=receipt_path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, receipt_path)
        temporary = None  # os.replace moved it; there is nothing left to clean up.
    finally:
        # Only reached when the write or the replace failed, so the temporary
        # file really is still there: unlink without missing_ok, which would
        # otherwise hide a genuine cleanup failure behind a no-op.
        if temporary is not None:
            temporary.unlink()
    return receipt_path
