from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from podcast_autopilot.plan import (
    DEFAULT_ITEM_FIELDS,
    OPTIONAL_ITEM_FIELDS,
    SCHEMA_ID,
    EditPlan,
    load_plan,
    plan_document,
    save_plan,
    save_plan_with_history,
)

_BASE = {
    "created": "2026-09-05T00:00:00+00:00",
    "source": {"path": "x.wav", "sha256": "0" * 64, "duration": 10.0, "sr": 44100, "channels": 1},
    "profile": {"name": "test"},
    "items": [],
}


def test_accepts_expected_schema_id():
    plan = EditPlan.model_validate({**_BASE, "schema": SCHEMA_ID})
    assert plan.schema_id == SCHEMA_ID


def test_rejects_missing_schema_id():
    with pytest.raises(ValidationError):
        EditPlan.model_validate(dict(_BASE))


@pytest.mark.parametrize("bad", ["podcast-autopilot.edit-plan/v2", "some-other-tool/v1", ""])
def test_rejects_wrong_schema_id(bad: str):
    with pytest.raises(ValidationError, match="unsupported edit-plan schema"):
        EditPlan.model_validate({**_BASE, "schema": bad})


def test_load_plan_rejects_wrong_schema_on_disk(tmp_path: Path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({**_BASE, "schema": "nope/v9"}), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_plan(path)


# --- byte-stable round trip -------------------------------------------------


def _legacy_plan(tmp_path: Path, curve: str | None = None) -> Path:
    """A plan.json in exactly the shape the writer produced before
    `render.crossfade_curve` existed: every other key, that one absent."""
    path = tmp_path / "plan.json"
    plan = EditPlan.model_validate({
        **_BASE, "schema": SCHEMA_ID,
        "items": [{"id": "keep-0001", "kind": "keep", "start": 0.0, "end": 10.0, "reason": "identity"}],
    })
    document = plan.model_dump(by_alias=True, mode="json")
    for item in document["items"]:
        # Every optional item field the writer strips, so this fixture stays
        # the shape a real plan.json has as new optional fields are added.
        for key in OPTIONAL_ITEM_FIELDS:
            item.pop(key, None)
        for key, default in DEFAULT_ITEM_FIELDS.items():
            if item.get(key) == default:
                item.pop(key, None)
    # Empty `splits` is stripped by the writer for the same byte-identity
    # reason, so the fixture must not carry the key either.
    if not document.get("splits"):
        document.pop("splits", None)
    if curve is None:
        document["render"].pop("crossfade_curve")
    else:
        document["render"]["crossfade_curve"] = curve
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def test_saving_an_old_plan_back_does_not_add_the_default_crossfade_curve(tmp_path: Path):
    """Emitting a key at its own default changes every plan's sha256 -- the
    editor revision, the apply cache key and export freshness all read it."""
    path = _legacy_plan(tmp_path)
    original = path.read_bytes()
    save_plan(load_plan(path), path)
    assert path.read_bytes() == original
    assert "crossfade_curve" not in plan_document(load_plan(path)).get("render", {})


def test_a_non_default_crossfade_curve_is_still_written(tmp_path: Path):
    path = _legacy_plan(tmp_path, curve="qsin")
    save_plan(load_plan(path), path)
    assert json.loads(path.read_text(encoding="utf-8"))["render"]["crossfade_curve"] == "qsin"


def test_save_plan_with_history_archives_the_replaced_revision(tmp_path: Path):
    path = _legacy_plan(tmp_path)
    original = path.read_bytes()
    revision = hashlib.sha256(original).hexdigest()
    plan = load_plan(path)
    plan.items[0].reason = "edited"
    data, new_revision = save_plan_with_history(path, revision, plan)
    assert (tmp_path / "editor-history" / f"{revision}.json").read_bytes() == original
    assert new_revision == hashlib.sha256(path.read_bytes()).hexdigest() != revision
    assert data["items"][0]["reason"] == "edited"


@pytest.mark.parametrize("revision", ["", "not-a-digest", "0" * 63, "A" * 64, "../escape"])
def test_save_plan_with_history_refuses_a_revision_that_is_not_a_digest(tmp_path: Path, revision: str):
    path = _legacy_plan(tmp_path)
    original = path.read_bytes()
    with pytest.raises(ValueError, match="previous_revision"):
        save_plan_with_history(path, revision, load_plan(path))
    assert path.read_bytes() == original
    assert not (tmp_path / "editor-history").exists()
