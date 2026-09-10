import json

import pytest

from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.export_freshness import check_export_receipt
from podcast_autopilot.receipts import RECEIPT_SCHEMA_ID


@pytest.fixture
def exported(tmp_path):
    paths = {"plan": tmp_path / "plan.json", "source": tmp_path / "voice.clean.wav", "output": tmp_path / "voice.edited.wav"}
    for key, path in paths.items():
        path.write_bytes(key.encode())
    receipt = {"schema": RECEIPT_SCHEMA_ID, **{key: {"sha256": sha256_of_file(path), "path": "ignored-untrusted-path"} for key, path in paths.items()}}
    (tmp_path / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    return tmp_path, paths


def test_matching_fingerprints_are_current(exported):
    directory, paths = exported
    assert check_export_receipt(directory, "voice", sha256_of_file(paths["output"])) == {"status": "current", "mismatches": []}


@pytest.mark.parametrize("changed", ["plan", "source", "output"])
def test_changed_artifact_is_stale(exported, changed):
    directory, paths = exported
    paths[changed].write_bytes(b"changed")
    assert check_export_receipt(directory, "voice", sha256_of_file(paths["output"])) == {"status": "stale", "mismatches": [changed]}


@pytest.mark.parametrize("content", ["bad json", "[]", '{"schema":"future"}', '{"schema":"podcast-autopilot.receipt/v1"}'])
def test_invalid_receipt_cannot_establish_freshness(exported, content):
    directory, paths = exported
    (directory / "receipt.json").write_text(content, encoding="utf-8")
    assert check_export_receipt(directory, "voice", sha256_of_file(paths["output"]))["status"] == "unverified"
