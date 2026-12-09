import hashlib
import json

import pytest

from podcast_autopilot.server import suggestion_runs as runs


def result(reason):
    return {"ok": True, "suggestions": [{"reason": reason}], "source_hash": "source"}


def test_legacy_and_new_results_survive_replacement(tmp_path):
    latest = tmp_path / "fingerprint.json"
    legacy = json.dumps(result("legacy")).encode()
    latest.write_bytes(legacy)
    runs.save_result(latest, result("new"))
    directory = tmp_path / "runs" / "fingerprint"
    assert len(list(directory.glob("*.json"))) == 2
    assert runs.read_run(directory, hashlib.sha256(legacy).hexdigest()) == result("legacy")
    runs.save_result(latest, result("new"))
    assert len(list(directory.glob("*.json"))) == 2


def test_failed_latest_publish_preserves_previous_and_completed_run(tmp_path, monkeypatch):
    latest = tmp_path / "fingerprint.json"
    runs.save_result(latest, result("previous"))
    replace = runs.os.replace

    def fail_latest(source, destination):
        if destination == latest:
            raise OSError("disk error")
        replace(source, destination)

    monkeypatch.setattr(runs.os, "replace", fail_latest)
    with pytest.raises(OSError):
        runs.save_result(latest, result("completed"))
    assert json.loads(latest.read_bytes()) == result("previous")
    directory = tmp_path / "runs" / "fingerprint"
    assert {runs.read_run(directory, path.stem)["suggestions"][0]["reason"] for path in directory.glob("*.json")} == {"previous", "completed"}
    assert len(list(tmp_path.iterdir())) == 2


def test_modified_record_is_rejected(tmp_path):
    latest = tmp_path / "fingerprint.json"
    runs.save_result(latest, result("original"))
    directory = tmp_path / "runs" / "fingerprint"
    path = next(directory.glob("*.json"))
    path.write_text(json.dumps(result("tampered")))
    with pytest.raises(ValueError, match="hash mismatch"):
        runs.read_run(directory, path.stem)
    with pytest.raises(ValueError, match="identifier"):
        runs.read_run(directory, "../fingerprint")


def test_limits_leave_latest_unchanged(tmp_path, monkeypatch):
    latest = tmp_path / "fingerprint.json"
    runs.save_result(latest, result("previous"))
    before = latest.read_bytes()
    monkeypatch.setattr(runs, "MAX_RUNS", 1)
    with pytest.raises(ValueError, match="archive is full"):
        runs.save_result(latest, result("new"))
    assert latest.read_bytes() == before


def test_byte_budget_preserves_latest(tmp_path, monkeypatch):
    latest = tmp_path / "fingerprint.json"
    runs.save_result(latest, result("previous"))
    before = latest.read_bytes()
    monkeypatch.setattr(runs, "MAX_TOTAL_BYTES", len(before))
    with pytest.raises(ValueError, match="archive is full"):
        runs.save_result(latest, result("new"))
    assert latest.read_bytes() == before
    monkeypatch.setattr(runs, "MAX_BYTES", 2)
    with pytest.raises(ValueError, match="size limit"):
        runs.save_result(latest, result("large"))
    assert latest.read_bytes() == before
