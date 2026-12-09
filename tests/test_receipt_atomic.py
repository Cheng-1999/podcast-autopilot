import json
from types import SimpleNamespace

import pytest

from podcast_autopilot import receipts


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ("source", "plan", "output")]
    for path in paths:
        path.write_bytes(b"fixture")
    monkeypatch.setattr(receipts, "measure_loudness", lambda *args: {"input_i": "-inf", "input_tp": "nan", "input_lra": "0"})
    monkeypatch.setattr(receipts, "ffmpeg_version", lambda *args: "test")
    return SimpleNamespace(items=[], predicted_duration=None), *paths, tmp_path


def test_silent_receipt_uses_valid_json(inputs):
    path = receipts.write_receipt(*inputs)
    parsed = json.loads(path.read_text(encoding="utf-8"))
    assert parsed["loudness"]["input_i"] is None
    assert parsed["loudness"]["input_tp"] is None
    json.dumps(parsed, allow_nan=False)


@pytest.mark.parametrize("failure", ["replace", "fsync"])
def test_failed_publication_preserves_previous_receipt(inputs, monkeypatch, failure):
    previous = inputs[-1] / "receipt.json"
    previous.write_bytes(b"previous receipt")
    before = set(inputs[-1].iterdir())
    def fail(*args):
        raise OSError("injected write failure")
    monkeypatch.setattr(receipts.os, failure, fail)
    with pytest.raises(OSError, match="injected"):
        receipts.write_receipt(*inputs)
    assert previous.read_bytes() == b"previous receipt"
    assert set(inputs[-1].iterdir()) == before
