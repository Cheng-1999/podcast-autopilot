"""Verify receipt fingerprints against known project paths, never receipt paths."""
import json
from pathlib import Path

from .audit import sha256_of_file
from .receipts import RECEIPT_SCHEMA_ID


def check_export_receipt(part_dir: Path, part_id: str, output_hash: str) -> dict:
    receipt_path = part_dir / "receipt.json"
    try:
        if receipt_path.is_symlink() or receipt_path.stat().st_size > 1024 * 1024:
            return {"status": "unverified", "reason": "Receipt is unsupported or oversized"}
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA_ID:
            return {"status": "unverified", "reason": "Unknown receipt format"}
        actual = {
            "output": output_hash,
            "plan": sha256_of_file(part_dir / "plan.json"),
            "source": sha256_of_file(part_dir / f"{part_id}.clean.wav"),
        }
        for key in actual:
            entry = receipt.get(key)
            if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
                return {"status": "unverified", "reason": "Receipt fingerprints are incomplete"}
        mismatches = [key for key, digest in actual.items() if receipt[key]["sha256"] != digest]
        return {"status": "stale" if mismatches else "current", "mismatches": mismatches}
    except (OSError, ValueError):
        return {"status": "unverified", "reason": "Receipt or saved input files are missing or unreadable"}
