"""Content-addressed AI evidence. Latest-result pointers remain backward compatible."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
MAX_RUNS = 1000
MAX_TOTAL_BYTES = 256 * 1024 * 1024


def _atomic_write(path: Path, data: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_run(directory: Path, run_id: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{64}", run_id):
        raise ValueError("Invalid AI run identifier")
    path = directory / f"{run_id}.json"
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("AI run links are not supported")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("AI run exceeds size limit")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != run_id:
        raise ValueError("AI run content hash mismatch")
    record = json.loads(data)
    if not isinstance(record, dict) or not isinstance(record.get("suggestions"), list):
        raise ValueError("Invalid AI run record")
    return record


def save_result(latest: Path, result: dict) -> None:
    directory = latest.parent / "runs" / latest.stem
    if latest.parent.is_symlink() or (latest.parent / "runs").is_symlink() or directory.is_symlink() or latest.is_symlink():
        raise ValueError("AI archive links are not supported")
    directory.mkdir(parents=True, exist_ok=True)
    data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    # Preserve the prior format too: upgrade must not erase the last legacy run.
    records = [data]
    if latest.is_file():
        if latest.stat().st_size > MAX_BYTES:
            raise ValueError("Existing AI archive exceeds size limit")
        records.insert(0, latest.read_bytes())
    pending = {}
    for record in records:
        if len(record) > MAX_BYTES:
            raise ValueError("AI run exceeds size limit")
        digest = hashlib.sha256(record).hexdigest()
        path = directory / f"{digest}.json"
        if path.exists():
            read_run(directory, digest)
        else:
            pending[path] = record
    existing = list(directory.glob("*.json"))
    if (len(existing) + len(pending) > MAX_RUNS
            or sum(path.stat().st_size for path in existing) + sum(map(len, pending.values())) > MAX_TOTAL_BYTES):
        raise ValueError("AI run archive is full; back up and manage old records before retrying")
    for path, record in pending.items():
        _atomic_write(path, record)
    # Only publish after durable evidence exists. Failure leaves old latest intact.
    _atomic_write(latest, data)
