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

RECEIPT_SCHEMA_ID = "podcast-autopilot.receipt/v1"


def write_receipt(
    plan: EditPlan,
    source_path: Path,
    plan_path: Path,
    output_path: Path,
    out_dir: Path,
    config: AppConfig | None = None,
) -> Path:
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
            "sha256": sha256_of_file(plan_path),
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
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return receipt_path
