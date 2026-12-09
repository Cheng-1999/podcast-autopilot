from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.plan import SourceInfo, ProfileInfo, make_identity_keep_plan, save_plan
from podcast_autopilot.server import create_app
from podcast_autopilot.server.jobs import EpisodeBusyError


@pytest.fixture
def editor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text(yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    audio = directory / "voice.clean.wav"
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0\0" * 160000)
    plan = make_identity_keep_plan(SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=10, sr=16000, channels=1), ProfileInfo(name="default"), "2026-09-07")
    save_plan(plan, directory / "plan.json")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        yield client, "/api/episodes/demo/parts/voice/editor", directory, app.state.job_manager


def test_saved_protection_survives_restart_and_rejects_cut(editor):
    client, url, directory, _ = editor
    snapshot = client.get(url).json()
    items = snapshot["plan"]["items"] + [
        {"id": "protect-human", "kind": "protect", "start": 2, "end": 3},
    ]
    saved = client.put(url, json={"revision": snapshot["revision"], "items": items})
    assert saved.status_code == 200, saved.text
    original = (directory / "plan.json").read_bytes()
    with TestClient(create_app(Path.cwd())) as restarted:
        restored = restarted.get(url).json()["plan"]["items"]
        assert any(item["kind"] == "protect" and item["enabled"] for item in restored)
        rejected = restarted.post(url.replace("/editor", "/plan/cuts"), json={"start": 2.2, "end": 2.5, "reason": "conflict"})
        assert rejected.status_code == 422, rejected.text
    assert (directory / "plan.json").read_bytes() == original


def test_ai_run_history_paginates_and_rejects_damaged_records(editor):
    from podcast_autopilot.server.routes import _suggestion_archive
    from podcast_autopilot.server.suggestion_runs import save_result

    client, url, directory, _ = editor
    (directory / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    latest, source_hash = _suggestion_archive(directory, "default")
    for index in range(25):
        save_result(latest, {"ok": True, "source_hash": source_hash, "suggestions": [], "sequence": index})
    endpoint = url.replace("/editor", "/plan/ai-suggest/runs")
    first = client.get(endpoint).json()
    second = client.get(endpoint + "?offset=20").json()
    assert first["total"] == 25
    assert len(first["runs"]) == 20
    assert len(second["runs"]) == 5
    assert len({row["id"] for row in first["runs"] + second["runs"]}) == 25
    run_id = first["runs"][0]["id"]
    assert client.get(endpoint + "/" + run_id).status_code == 200
    record = latest.parent / "runs" / latest.stem / f"{run_id}.json"
    record.write_text("corrupted", encoding="utf-8")
    assert client.get(endpoint + "/" + run_id).status_code == 422
    assert any(not row["readable"] for row in client.get(endpoint).json()["runs"])
    assert client.get(endpoint + "/invalid").status_code == 422
    assert client.get(endpoint + "/" + "0" * 64).status_code == 404
    assert client.get(endpoint + "?profile=other").json()["runs"] == []
    (directory / "transcript.json").write_text('{"segments": [], "revision": 2}', encoding="utf-8")
    assert client.get(endpoint).json()["runs"] == []
    assert client.get(endpoint + "/" + run_id).status_code == 404


def cut_items():
    return [
        {"id": "before", "kind": "keep", "start": 0, "end": 2},
        {"id": "manual", "kind": "cut", "start": 2, "end": 3},
        {"id": "after", "kind": "keep", "start": 3, "end": 10},
    ]


def test_restored_cut_can_be_replaced_by_a_smaller_saved_cut(editor):
    client, url, _, _ = editor
    snapshot = client.get(url).json()
    items = cut_items()
    items[1]["enabled"] = False
    saved = client.put(url, json={"revision": snapshot["revision"], "items": items})
    assert saved.status_code == 200, saved.text
    revised = client.post(url.replace("/editor", "/plan/cuts"), json={"start": 2.2, "end": 2.5, "reason": "precise revision"})
    assert revised.status_code == 200, revised.text
    cuts = [item for item in client.get(url).json()["plan"]["items"] if item["kind"] == "cut"]
    assert [(item["start"], item["end"], item["enabled"]) for item in cuts] == [
        (2, 2.2, False), (2.2, 2.5, True), (2.5, 3, False),
    ]


def test_saved_versions_load_without_writing_and_restore_with_current_revision(editor):
    client, url, directory, _ = editor
    original = client.get(url).json()
    assert client.get(url + "/history").json()["versions"] == []
    saved = client.put(url, json={"revision": original["revision"], "items": cut_items()}).json()
    listing = client.get(url + "/history").json()
    assert listing["versions"][0]["revision"] == original["revision"]
    assert listing["versions"][0]["compatible"] is True
    before = (directory / "plan.json").read_bytes()
    loaded = client.get(url + f'/history/{original["revision"]}', params={"revision": saved["revision"]})
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()["items"] == original["plan"]["items"]
    assert (directory / "plan.json").read_bytes() == before
    restored = client.put(url, json=loaded.json())
    assert restored.status_code == 200
    assert (directory / "editor-history" / f'{saved["revision"]}.json').is_file()


def test_history_rejects_stale_current_revision_and_invalid_identifier(editor):
    client, url, _, _ = editor
    original = client.get(url).json()
    client.put(url, json={"revision": original["revision"], "items": cut_items()})
    assert client.get(url + f'/history/{original["revision"]}', params={"revision": original["revision"]}).status_code == 409
    assert client.get(url + '/history/not-a-hash', params={"revision": original["revision"]}).status_code == 400
    assert client.get(url + '/history?offset=-1').status_code == 422


def test_corrupt_history_is_visible_but_not_loadable(editor):
    client, url, directory, _ = editor
    original = client.get(url).json()
    saved = client.put(url, json={"revision": original["revision"], "items": cut_items()}).json()
    archive = directory / "editor-history" / f'{original["revision"]}.json'
    archive.write_bytes(archive.read_bytes() + b" ")  # Valid JSON, wrong content hash.
    entry = client.get(url + "/history").json()["versions"][0]
    assert entry["readable"] is False
    assert client.get(url + f'/history/{original["revision"]}', params={"revision": saved["revision"]}).status_code == 422


def test_different_source_version_cannot_restore(editor):
    import hashlib
    client, url, directory, _ = editor
    original = client.get(url).json()
    old = original["plan"]
    old["source"]["sha256"] = "different"
    raw = json.dumps(old).encode()
    version = hashlib.sha256(raw).hexdigest()
    (directory / "editor-history").mkdir()
    (directory / "editor-history" / f"{version}.json").write_bytes(raw)
    assert client.get(url + "/history").json()["versions"][0]["compatible"] is False
    assert client.get(url + f"/history/{version}", params={"revision": original["revision"]}).status_code == 409


def test_history_is_paged_and_survives_a_new_server_instance(editor):
    import hashlib
    client, url, directory, _ = editor
    original = client.get(url).json()["plan"]
    history = directory / "editor-history"
    history.mkdir()
    for i in range(23):
        raw = json.dumps({**original, "created": str(i)}).encode()
        (history / f"{hashlib.sha256(raw).hexdigest()}.json").write_bytes(raw)
    # directory is <root>/out/demo/parts/voice.
    with TestClient(create_app(directory.parents[3])) as restarted:
        first = restarted.get(url + "/history").json()
        second = restarted.get(url + "/history?offset=20").json()
        assert len(first["versions"]) == 20 and first["has_more"]
        assert len(second["versions"]) == 3 and not second["has_more"]
        assert not ({v["revision"] for v in first["versions"]} & {v["revision"] for v in second["versions"]})


def test_project_drafts_are_immutable_deduplicated_and_survive_restart(editor):
    client, url, directory, _ = editor
    current = client.get(url).json()
    first = client.put(url + "/draft-backups", json={"revision": current["revision"], "items": cut_items()})
    assert first.status_code == 200, first.text
    duplicate = client.put(url + "/draft-backups", json={"revision": current["revision"], "items": cut_items()})
    assert duplicate.json() == first.json()
    other = cut_items()
    other[1]["enabled"] = False
    assert client.put(url + "/draft-backups", json={"revision": current["revision"], "items": other}).status_code == 200
    assert client.get(url).json() == current
    assert len(list((directory / "editor-drafts").glob("*.json"))) == 2
    with TestClient(create_app(directory.parents[3])) as restarted:
        assert len(restarted.get(url + "/history?drafts=true").json()["versions"]) == 2
        recovered = restarted.get(url + f'/history/{first.json()["revision"]}', params={"revision": current["revision"], "drafts": True})
        assert recovered.status_code == 200
        assert recovered.json()["items"][1]["enabled"] is True
        assert restarted.get(url).json() == current


def test_draft_can_preserve_an_unfinished_plan_but_cannot_apply_it(editor):
    client, url, _, _ = editor
    current = client.get(url).json()
    unfinished = [{"id": "all", "kind": "cut", "start": 0, "end": 10, "enabled": True}]
    backup = client.put(url + "/draft-backups", json={"revision": current["revision"], "items": unfinished})
    assert backup.status_code == 200
    recovered = client.get(url + f'/history/{backup.json()["revision"]}', params={"revision": current["revision"], "drafts": True})
    assert recovered.status_code == 200
    assert client.put(url, json=recovered.json()).status_code == 422
    assert client.get(url).json() == current
    assert client.put(url + "/draft-backups", json={"revision": "stale", "items": unfinished}).status_code == 409


def test_failed_draft_write_preserves_saved_plan_and_previous_backup(editor, monkeypatch):
    client, url, directory, _ = editor
    current = client.get(url).json()
    body = {"revision": current["revision"], "items": cut_items()}
    assert client.put(url + "/draft-backups", json=body).status_code == 200
    archive = next((directory / "editor-drafts").glob("*.json"))
    original = archive.read_bytes()
    body["items"][1]["enabled"] = False
    def fail(*args):
        raise OSError("disk failure")
    monkeypatch.setattr("podcast_autopilot.server.editor.os.replace", fail)
    failed = client.put(url + "/draft-backups", json=body)
    assert failed.status_code == 500
    assert "keep the local draft" in failed.json()["detail"]
    assert archive.read_bytes() == original
    assert len(list((directory / "editor-drafts").iterdir())) == 1
    assert client.get(url).json() == current


@pytest.mark.parametrize("query", ["buckets=0", "buckets=16001", "start=0", "start=-1&end=1", "start=0&end=121", "start=nan&end=1", "start=0&end=inf", "start=2&end=1"])
def test_waveform_rejects_unbounded_windows(editor, query):
    client, url, _, _ = editor
    assert client.get(url.replace("/editor", "/peaks") + "?" + query).status_code == 422


def test_waveform_decodes_actual_window_without_caching(editor):
    import numpy as np

    client, url, directory, _ = editor
    # A brief pulse disappears inside the coarse whole-recording envelope,
    # but must occupy only its actual time in the detail window.
    samples = np.zeros(160000, dtype="<i2")
    samples[32000:40000] = 12000
    with wave.open(str(directory / "voice.clean.wav"), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(samples.tobytes())
    peaks_url = url.replace("/editor", "/peaks")
    response = client.get(peaks_url + "?buckets=4&start=2&end=4")
    assert response.status_code == 200, response.text
    assert response.json()["peaks"] == [[12000, 12000], [0, 0], [0, 0], [0, 0]]
    assert list(directory.glob("peaks.*.json")) == []
    assert client.get(peaks_url + "?start=9&end=11").status_code == 422


def test_save_preserves_previous_revision_and_undo_after_save(editor):
    client, url, directory, _manager = editor
    original = client.get(url).json()
    response = client.put(url, json={"revision": original["revision"], "items": cut_items()})
    assert response.status_code == 200, response.text
    assert (directory / "editor-history" / f'{original["revision"]}.json').is_file()
    assert response.json()["revision"] != original["revision"]
    restored = client.put(url, json={"revision": response.json()["revision"], "items": original["plan"]["items"]})
    assert restored.status_code == 200
    assert restored.json()["plan"]["items"] == original["plan"]["items"]


def test_stale_and_invalid_drafts_never_replace_plan(editor):
    client, url, directory, _manager = editor
    original = client.get(url).json()
    raw = (directory / "plan.json").read_bytes()
    assert client.put(url, json={"revision": "stale", "items": cut_items()}).status_code == 409
    invalid = cut_items()
    invalid[1]["end"] = 20
    assert client.put(url, json={"revision": original["revision"], "items": invalid}).status_code == 422
    duplicate = original["plan"]["items"] * 2
    assert client.put(url, json={"revision": original["revision"], "items": duplicate}).status_code == 422
    assert (directory / "plan.json").read_bytes() == raw


def test_preview_uses_renderer_and_does_not_save(editor, monkeypatch):
    client, url, directory, _manager = editor
    original = client.get(url).json()
    raw = (directory / "plan.json").read_bytes()
    paths = []

    def render(plan, audio, out, config):
        assert plan.items[1].kind == "cut"
        assert audio.name == "voice.clean.wav"
        assert config is not None
        path = out / "preview.wav"
        path.write_bytes(b"RIFF-preview")
        paths.append(path)
        return path

    monkeypatch.setattr("podcast_autopilot.server.editor.apply_plan", render)
    response = client.post(url + "/preview", json={"revision": original["revision"], "items": cut_items()})
    assert response.status_code == 200
    assert response.content == b"RIFF-preview"
    assert response.headers["content-type"] == "audio/wav"
    assert not paths[0].exists()
    assert (directory / "plan.json").read_bytes() == raw


def test_editor_reservation_blocks_legacy_writes_and_delete(editor):
    client, url, _directory, manager = editor
    with manager.edit_episode("demo"):
        assert client.get(url).status_code == 409
        assert client.put(url.replace("/editor", "/plan"), json=[]).status_code == 409
        assert client.post(url.replace("/editor", "/plan/cuts"), json={"start": 2, "end": 3}).status_code == 409
        assert not manager.begin_delete("demo")
        with pytest.raises(EpisodeBusyError):
            with manager.edit_episode("demo"):
                pass
    assert client.get(url).status_code == 200


def test_external_plan_change_conflicts(editor):
    client, url, directory, _manager = editor
    original = client.get(url).json()
    data = original["plan"]
    data["created"] = "another session"
    (directory / "plan.json").write_text(json.dumps(data), encoding="utf-8")
    response = client.post(url + "/preview", json={"revision": original["revision"], "items": cut_items()})
    assert response.status_code == 409


def test_actual_preview_removes_selected_second(editor):
    import io
    client, url, directory, _manager = editor
    original = client.get(url).json()
    response = client.post(url + "/preview", json={"revision": original["revision"], "items": cut_items()})
    assert response.status_code == 200, response.text
    with wave.open(io.BytesIO(response.content), "rb") as audio:
        duration = audio.getnframes() / audio.getframerate()
    assert 8.95 < duration <= 9.0  # one second removed, plus the production crossfade
    assert not list(directory.glob("*.edited.wav"))


def test_legacy_manual_cut_preserves_repeat_containment(editor):
    client, url, directory, _manager = editor
    path = directory / "plan.json"
    plan = json.loads(path.read_text(encoding="utf-8"))
    plan["items"].append({"id": "repeat", "kind": "repeat", "start": 1.5, "end": 3.5, "enabled": False, "reason": "repeat"})
    path.write_text(json.dumps(plan), encoding="utf-8")
    response = client.post(url.replace("/editor", "/plan/cuts"), json={"start": 2, "end": 3})
    assert response.status_code == 200, response.text
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [(item["start"], item["end"]) for item in saved["items"] if item["kind"] == "repeat"] == [(1.5, 2), (3, 3.5)]


def test_preview_splice_cut_and_original(editor):
    import io
    client, url, directory, _manager = editor
    original = client.get(url).json()

    # 1. Audition cut mode
    resp_cut = client.post(url + "/splice-preview", json={
        "revision": original["revision"],
        "start": 2.0,
        "end": 3.0,
        "pre_roll_s": 1.0,
        "post_roll_s": 1.0,
        "mode": "cut",
    })
    assert resp_cut.status_code == 200, resp_cut.text
    assert resp_cut.headers["content-type"] == "audio/wav"
    assert resp_cut.headers["x-audition-mode"] == "cut"
    with wave.open(io.BytesIO(resp_cut.content), "rb") as audio:
        dur = audio.getnframes() / audio.getframerate()
        assert 1.90 <= dur <= 2.10

    # 2. Audition original mode (unedited span)
    resp_orig = client.post(url + "/splice-preview", json={
        "revision": original["revision"],
        "start": 2.0,
        "end": 3.0,
        "pre_roll_s": 1.0,
        "post_roll_s": 1.0,
        "mode": "original",
    })
    assert resp_orig.status_code == 200, resp_orig.text
    assert resp_orig.headers["content-type"] == "audio/wav"
    assert resp_orig.headers["x-audition-mode"] == "original"
    with wave.open(io.BytesIO(resp_orig.content), "rb") as audio:
        dur = audio.getnframes() / audio.getframerate()
        assert 2.90 <= dur <= 3.10

    # 3. Audition by cut_id
    resp_id = client.post(url + "/splice-preview", json={
        "revision": original["revision"],
        "cut_id": "manual",
        "items": cut_items(),
        "mode": "cut",
    })
    assert resp_id.status_code == 200


@pytest.mark.parametrize("invalid", [
    {"mode": "typo"}, {"crossfade_curve": "invalid"}, {"crossfade_ms": -1},
    {"pre_roll_s": 0}, {"post_roll_s": 11}, {"pre_roll_s": "nan"}, {"post_roll_s": "inf"},
])
def test_preview_rejects_invalid_controls_without_rendering(editor, monkeypatch, invalid):
    client, url, _, _ = editor
    revision = client.get(url).json()["revision"]
    monkeypatch.setattr("podcast_autopilot.server.editor.run_ffmpeg", lambda *args: pytest.fail("Invalid request must not render"))
    response = client.post(url + "/splice-preview", json={"revision": revision, "start": 1, "end": 2, **invalid})
    assert response.status_code == 422, response.text


def test_splice_preview_refuses_changed_source(editor, monkeypatch):
    client, url, directory, _ = editor
    revision = client.get(url).json()["revision"]
    (directory / "voice.clean.wav").write_bytes(b"replaced audio")
    monkeypatch.setattr("podcast_autopilot.server.editor.run_ffmpeg", lambda *args: pytest.fail("Stale source must not render"))
    for mode in ("original", "cut"):
        response = client.post(url + "/splice-preview", json={"revision": revision, "start": 1, "end": 2, "mode": mode})
        assert response.status_code == 409, response.text
        assert "Source audio changed" in response.json()["detail"]


def test_preview_splice_validations(editor):
    client, url, _, _ = editor
    original = client.get(url).json()

    # Stale revision returns 409
    resp = client.post(url + "/splice-preview", json={
        "revision": "stale-revision",
        "start": 1.0,
        "end": 2.0,
    })
    assert resp.status_code == 409

    # Out of range start/end returns 422
    resp = client.post(url + "/splice-preview", json={
        "revision": original["revision"],
        "start": -1.0,
        "end": 2.0,
    })
    assert resp.status_code == 422

    # Missing cut_id and start/end returns 422
    resp = client.post(url + "/splice-preview", json={
        "revision": original["revision"],
    })
    assert resp.status_code == 422


def test_editor_supports_clip_gain_and_crossfade_curve(editor):
    client, url, directory, _manager = editor
    original = client.get(url).json()
    items = cut_items()
    items[0]["gain_db"] = 3.0
    items[0]["fade_in_s"] = 0.05
    items[0]["fade_out_s"] = 0.05

    saved = client.put(url, json={"revision": original["revision"], "items": items})
    assert saved.status_code == 200
    plan = saved.json()["plan"]
    assert plan["items"][0]["gain_db"] == 3.0
    assert plan["items"][0]["fade_in_s"] == 0.05

    # Excessive gain rejected by audit
    items[0]["gain_db"] = 40.0
    rejected = client.put(url, json={"revision": saved.json()["revision"], "items": items})
    assert rejected.status_code == 422
    assert "gain_db out of range" in rejected.text


def _profile(root: Path, block: dict) -> None:
    """Write profiles/default.yaml under the app's project root."""
    directory = root / "profiles"
    directory.mkdir(exist_ok=True)
    (directory / "default.yaml").write_text(yaml.safe_dump({"name": "default", **block}), encoding="utf-8")


def _archive_suggestions(directory: Path, source_sha256: str, suggestions: list[dict]) -> None:
    """Stand in for a finished ai-suggest run; no AI CLI is ever involved."""
    from podcast_autopilot.autopilot import suggestion_archive_path

    (directory / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    path = suggestion_archive_path(directory, "default", source_sha256)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ok": True, "suggestions": suggestions}), encoding="utf-8")


def _proposal(items: list[dict]) -> list[dict]:
    return [
        {"id": "keep-0001", "kind": "keep", "start": 0, "end": 10, "reason": "identity", "enabled": True},
        *items,
    ]


def test_autopilot_rejects_a_stale_revision_without_touching_the_plan(editor):
    client, url, directory, _ = editor
    original = (directory / "plan.json").read_bytes()
    stale = client.post(url + "/autopilot", json={"revision": "0" * 64})
    assert stale.status_code == 409, stale.text
    assert (directory / "plan.json").read_bytes() == original
    assert not (directory / "autopilot.json").exists()


def test_autopilot_is_refused_when_the_profile_turns_it_off(editor):
    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "off"}})
    original = (directory / "plan.json").read_bytes()
    snapshot = client.get(url).json()
    refused = client.post(url + "/autopilot", json={"revision": snapshot["revision"]})
    assert refused.status_code == 400, refused.text
    assert "autopilot is off" in refused.text
    assert (directory / "plan.json").read_bytes() == original


def test_autopilot_is_refused_when_the_profile_block_is_invalid(editor):
    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "review", "filler_min_probability": 4}})
    original = (directory / "plan.json").read_bytes()
    snapshot = client.get(url).json()
    refused = client.post(url + "/autopilot", json={"revision": snapshot["revision"]})
    assert refused.status_code == 400, refused.text
    assert "filler_min_probability" in refused.text
    assert (directory / "plan.json").read_bytes() == original


def test_autopilot_returns_422_when_the_result_would_fail_audit(editor):
    client, url, directory, _ = editor
    snapshot = client.get(url).json()
    original = (directory / "plan.json").read_bytes()
    # Rewriting the audio breaks the plan's source hash: every candidate is
    # rejected and the final audit fails, so nothing may be saved.
    audio = directory / "voice.clean.wav"
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\1\0" * 160000)
    failed = client.post(url + "/autopilot", json={"revision": snapshot["revision"]})
    assert failed.status_code == 422, failed.text
    assert "source sha256 mismatch" in failed.text
    assert (directory / "plan.json").read_bytes() == original
    assert not (directory / "autopilot.json").exists()


def test_autopilot_tiers_proposals_and_archived_ai_cuts_without_running_ai(editor):
    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "assist"}})
    snapshot = client.get(url).json()
    saved = client.put(url, json={"revision": snapshot["revision"], "items": _proposal([
        {"id": "filler-0001", "kind": "filler", "start": 1.0, "end": 1.4, "reason": "filler:嗯 p=0.95", "enabled": False},
        {"id": "repeat-0001", "kind": "repeat", "start": 4.0, "end": 4.5, "reason": "repeat:0.40", "enabled": False},
    ])})
    assert saved.status_code == 200, saved.text
    _archive_suggestions(directory, saved.json()["plan"]["source"]["sha256"], [{
        "start": 6.0, "end": 7.0, "reason": "off-topic tangent", "valid": True, "errors": [],
        "consensus": "approved",
        "reviews": [{"provider": "claude", "decision": "approve", "reason": "clearly redundant"}],
    }])

    ran = client.post(url + "/autopilot", json={"revision": saved.json()["revision"], "run_ai": False})
    assert ran.status_code == 200, ran.text
    body = ran.json()
    tiers = {d["item_id"]: d["tier"] for d in body["autopilot"]["decisions"]}
    assert tiers == {"filler-0001": "auto", "repeat-0001": "review", "ai-0001": "review"}
    ai_decision = next(d for d in body["autopilot"]["decisions"] if d["item_id"] == "ai-0001")
    assert ai_decision["consensus"] == "approved"
    assert ai_decision["reviews"][0]["provider"] == "claude"
    items = {item["id"]: item for item in body["plan"]["items"]}
    assert items["filler-0001"]["enabled"] is True
    assert items["ai-0001"]["kind"] == "cut" and items["ai-0001"]["enabled"] is False
    assert body["revision"] != saved.json()["revision"]

    stored = json.loads((directory / "autopilot.json").read_text(encoding="utf-8"))
    assert stored == body["autopilot"]
    assert client.get(url).json()["revision"] == body["revision"]

    fetched = client.get(url + "/autopilot")
    assert fetched.status_code == 200
    assert fetched.json() == body["autopilot"]


def test_autopilot_never_cuts_a_protected_region(editor):
    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "full"}})
    snapshot = client.get(url).json()
    saved = client.put(url, json={"revision": snapshot["revision"], "items": _proposal([
        {"id": "filler-0001", "kind": "filler", "start": 1.0, "end": 1.4, "reason": "filler:嗯 p=0.99", "enabled": False},
        {"id": "protect-human", "kind": "protect", "start": 0.5, "end": 2.0, "reason": "keep this"},
        {"id": "filler-0002", "kind": "filler", "start": 5.0, "end": 5.2, "reason": "filler:嗯 p=0.99", "enabled": False},
    ])})
    assert saved.status_code == 200, saved.text
    _archive_suggestions(directory, saved.json()["plan"]["source"]["sha256"], [{
        "start": 0.6, "end": 1.8, "reason": "inside the protected span", "valid": True, "errors": [],
        "consensus": "approved", "reviews": [],
    }])

    ran = client.post(url + "/autopilot", json={"revision": saved.json()["revision"]})
    assert ran.status_code == 200, ran.text
    body = ran.json()
    items = {item["id"]: item for item in body["plan"]["items"]}
    assert items["filler-0001"]["enabled"] is False
    assert items["filler-0002"]["enabled"] is True
    assert not any(item["kind"] == "cut" for item in body["plan"]["items"])
    decisions = {d["item_id"]: (d["tier"], d["rules"]) for d in body["autopilot"]["decisions"]}
    assert decisions["filler-0001"] == ("rejected", ["protected"])


def test_autopilot_record_is_absent_until_a_run(editor):
    client, url, _directory, _ = editor
    missing = client.get(url + "/autopilot")
    assert missing.status_code == 404, missing.text


def test_autopilot_with_fresh_ai_requires_a_configured_command(editor):
    client, url, directory, _ = editor
    original = (directory / "plan.json").read_bytes()
    snapshot = client.get(url).json()
    refused = client.post(url + "/autopilot", json={"revision": snapshot["revision"], "run_ai": True})
    assert refused.status_code == 400, refused.text
    assert "ai_suggest is not configured" in refused.text
    assert (directory / "plan.json").read_bytes() == original


def test_autopilot_with_fresh_ai_uses_the_review_pages_helper(editor, monkeypatch):
    """run_ai=true must go through routes.generate_ai_suggestions, never its own copy."""
    from podcast_autopilot.server import editor as editor_mod

    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "full"},
                          "ai_suggest": {"command": ["fake-cli"], "timeout_s": 5}})
    (directory / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    snapshot = client.get(url).json()
    calls: list[tuple] = []

    def fake_generate(part_dir, profile, config, plan_path, transcript_path, clean_wav):
        calls.append((Path(part_dir), profile))
        return {"ok": True, "suggestions": [{
            "start": 6.0, "end": 7.0, "reason": "off-topic tangent", "valid": True, "errors": [],
            "consensus": "approved", "reviews": [],
        }]}

    monkeypatch.setattr(editor_mod, "generate_ai_suggestions", fake_generate)
    ran = client.post(url + "/autopilot", json={"revision": snapshot["revision"], "run_ai": True})
    assert ran.status_code == 200, ran.text
    assert calls == [(directory, "default")]
    items = {item["id"]: item for item in ran.json()["plan"]["items"]}
    # A summary label without actual votes must remain a human-review proposal.
    assert items["ai-0001"]["kind"] == "cut" and items["ai-0001"]["enabled"] is False


# --- declined queue entries -------------------------------------------------


def test_declined_list_is_created_persisted_and_returned(editor):
    client, url, directory, _ = editor
    snapshot = client.get(url).json()
    original = (directory / "plan.json").read_bytes()
    patched = client.patch(url + "/autopilot/declined",
                           json={"revision": snapshot["revision"], "declined": ["filler-0007", "ai:12.310-12.620"]})
    assert patched.status_code == 200, patched.text
    record = patched.json()
    assert record["declined"] == ["ai:12.310-12.620", "filler-0007"]
    assert record["schema"] == "podcast-autopilot.autopilot/v1"
    assert record["decisions"] == [] and record["summary"]["auto"] == 0
    assert record["source_sha256"] == snapshot["plan"]["source"]["sha256"]
    # Only the record is written: a skip must be safe with an unsaved draft.
    assert (directory / "plan.json").read_bytes() == original
    assert json.loads((directory / "autopilot.json").read_text(encoding="utf-8")) == record
    assert client.get(url + "/autopilot").json()["declined"] == record["declined"]


def test_declined_patch_rejects_a_stale_revision(editor):
    client, url, directory, _ = editor
    stale = client.patch(url + "/autopilot/declined", json={"revision": "0" * 64, "declined": ["filler-0007"]})
    assert stale.status_code == 409, stale.text
    assert not (directory / "autopilot.json").exists()


@pytest.mark.parametrize("declined", [["has space"], [".."], ["ai:not-a-range"], [""], ["a" * 200], [17]])
def test_declined_patch_rejects_keys_that_are_not_ids_or_ranges(editor, declined):
    client, url, directory, _ = editor
    snapshot = client.get(url).json()
    refused = client.patch(url + "/autopilot/declined", json={"revision": snapshot["revision"], "declined": declined})
    assert refused.status_code == 422, refused.text
    assert not (directory / "autopilot.json").exists()


def test_declined_proposal_is_not_enabled_by_a_later_autopilot_run(editor):
    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "full"}})
    snapshot = client.get(url).json()
    saved = client.put(url, json={"revision": snapshot["revision"], "items": _proposal([
        {"id": "filler-0001", "kind": "filler", "start": 1.0, "end": 1.4, "reason": "filler p=0.99", "enabled": False},
        {"id": "filler-0002", "kind": "filler", "start": 5.0, "end": 5.2, "reason": "filler p=0.99", "enabled": False},
    ])}).json()
    declined = client.patch(url + "/autopilot/declined",
                            json={"revision": saved["revision"], "declined": ["filler-0001"]})
    assert declined.status_code == 200, declined.text

    ran = client.post(url + "/autopilot", json={"revision": saved["revision"]})
    assert ran.status_code == 200, ran.text
    body = ran.json()
    items = {item["id"]: item for item in body["plan"]["items"]}
    assert items["filler-0001"]["enabled"] is False
    assert items["filler-0002"]["enabled"] is True
    decisions = {d["item_id"]: (d["tier"], d["rules"]) for d in body["autopilot"]["decisions"]}
    assert decisions["filler-0001"] == ("review", ["declined by human"])
    # The refusal outlives the run that consumed it.
    assert body["autopilot"]["declined"] == ["filler-0001"]
    assert client.get(url + "/autopilot").json()["declined"] == ["filler-0001"]


def test_a_record_written_before_declines_is_served_with_an_empty_list(editor):
    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "review"}})
    snapshot = client.get(url).json()
    ran = client.post(url + "/autopilot", json={"revision": snapshot["revision"]})
    assert ran.status_code == 200, ran.text
    legacy = {key: value for key, value in ran.json()["autopilot"].items() if key != "declined"}
    (directory / "autopilot.json").write_text(json.dumps(legacy), encoding="utf-8")
    fetched = client.get(url + "/autopilot")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["declined"] == []


def test_autopilot_record_is_readable_while_the_episode_is_busy(editor):
    """The Queue tab fetches the record on mount; a running job must not turn
    that read into "Episode is busy"."""
    client, url, _directory, manager = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "review"}})
    snapshot = client.get(url).json()
    assert client.post(url + "/autopilot", json={"revision": snapshot["revision"]}).status_code == 200
    with manager.edit_episode("demo"):
        assert client.get(url).status_code == 409  # the write path still serialises
        fetched = client.get(url + "/autopilot")
        assert fetched.status_code == 200, fetched.text
        assert client.patch(url + "/autopilot/declined",
                            json={"revision": snapshot["revision"], "declined": []}).status_code == 409


def test_qc_does_not_take_the_episode_edit_lock(editor, monkeypatch):
    """A full QC pass is two ffmpeg passes plus a whole-file PCM scan; holding
    the lock for that long would 409 every concurrent save."""
    from podcast_autopilot.server import routes as routes_mod

    class _Report:
        def to_dict(self):
            return {"compliant": True, "warnings": []}

    monkeypatch.setattr(routes_mod.qc_mod, "measure_qc", lambda *args, **kwargs: _Report())
    client, url, _directory, manager = editor
    with manager.edit_episode("demo"):
        response = client.get(url.replace("/editor", "/qc"))
    assert response.status_code == 200, response.text
    assert response.json()["analyzed_audio"]["filename"] == "voice.clean.wav"


def test_splice_preview_hashes_the_source_once_per_file_version(editor, monkeypatch):
    """Auditioning is the editor's main loop: re-reading a multi-hundred-MB
    WAV on every A/B press, inside the edit lock, would dominate the request."""
    from podcast_autopilot.server import editor as editor_mod

    client, url, directory, _ = editor
    audio = directory / "voice.clean.wav"
    editor_mod._DIGEST_CACHE.clear()
    calls: list[Path] = []
    real = editor_mod.sha256_of_file

    def counted(path):
        calls.append(Path(path))
        return real(path)

    monkeypatch.setattr(editor_mod, "sha256_of_file", counted)
    monkeypatch.setattr(editor_mod, "run_ffmpeg", lambda args, config: Path(args[-1]).write_bytes(b"RIFF"))
    revision = client.get(url).json()["revision"]
    body = {"revision": revision, "start": 2.0, "end": 3.0, "mode": "original"}
    for _ in range(3):
        assert client.post(url + "/splice-preview", json=body).status_code == 200
    assert calls == [audio]

    # Rewriting the file invalidates the entry rather than serving a stale digest.
    audio.write_bytes(audio.read_bytes() + b"\0\0")
    stale = client.post(url + "/splice-preview", json=body)
    assert stale.status_code == 409, stale.text
    assert len(calls) == 2


@pytest.mark.parametrize("status", [502, 409])
def test_autopilot_propagates_failures_from_the_ai_helper(editor, monkeypatch, status):
    from fastapi import HTTPException
    from podcast_autopilot.server import editor as editor_mod

    client, url, directory, _ = editor
    _profile(Path.cwd(), {"autopilot": {"mode": "full"},
                          "ai_suggest": {"command": ["fake-cli"], "timeout_s": 5}})
    (directory / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    original = (directory / "plan.json").read_bytes()
    snapshot = client.get(url).json()

    def failing(*args, **kwargs):
        raise HTTPException(status, "ai reviewer failed")

    monkeypatch.setattr(editor_mod, "generate_ai_suggestions", failing)
    failed = client.post(url + "/autopilot", json={"revision": snapshot["revision"], "run_ai": True})
    assert failed.status_code == status, failed.text
    assert "ai reviewer failed" in failed.text
    assert (directory / "plan.json").read_bytes() == original
    assert not (directory / "autopilot.json").exists()


@pytest.mark.parametrize("roll", [0.05, 5.5, 10])
def test_splice_preview_rejects_rolls_outside_the_documented_range(editor, monkeypatch, roll):
    from podcast_autopilot.server import editor as editor_mod

    client, url, _directory, _ = editor
    monkeypatch.setattr(editor_mod, "run_ffmpeg", lambda *args: pytest.fail("Invalid roll must not render"))
    revision = client.get(url).json()["revision"]
    refused = client.post(url + "/splice-preview",
                          json={"revision": revision, "start": 2.0, "end": 3.0, "pre_roll_s": roll})
    assert refused.status_code == 422, refused.text


# --- D3: cross-session undo -------------------------------------------------
#
# The project draft backup carries the editor's undo stack, inside the same
# content-addressed snapshot as the items and under the same 4 MB cap, so a
# restored draft can still be undone after a reload or a change of browser.


def _snapshot(enabled: bool, start: float = 2.0):
    items = cut_items()
    items[1]["enabled"] = enabled
    items[1]["start"] = start
    items[0]["end"] = start
    return items


def test_draft_backup_round_trips_its_undo_history(editor):
    from podcast_autopilot.server.editor import DRAFT_HISTORY_PAST

    client, url, directory, _ = editor
    current = client.get(url).json()
    history = {"past": [_snapshot(False), _snapshot(True, 2.5)], "future": [_snapshot(True, 4.0)]}
    saved = client.put(url + "/draft-backups",
                       json={"revision": current["revision"], "items": cut_items(), "history": history})
    assert saved.status_code == 200, saved.text

    restored = client.get(url + f'/history/{saved.json()["revision"]}',
                          params={"revision": current["revision"], "drafts": True})
    assert restored.status_code == 200, restored.text
    payload = restored.json()
    assert [item["id"] for item in payload["items"]] == ["before", "manual", "after"]
    assert len(payload["history"]["past"]) == 2
    assert len(payload["history"]["future"]) == 1
    assert payload["history"]["past"][0][1]["enabled"] is False
    assert payload["history"]["past"][1][1]["start"] == 2.5
    assert payload["history"]["future"][0][1]["start"] == 4.0

    # One file, not two: the history is part of the snapshot the digest covers.
    archives = list((directory / "editor-drafts").glob("*.json"))
    assert len(archives) == 1
    stored = json.loads(archives[0].read_text(encoding="utf-8"))
    assert set(stored["history"]) == {"past", "future"}
    assert len(stored["history"]["past"]) <= DRAFT_HISTORY_PAST


def test_draft_history_is_bounded_to_the_newest_snapshots(editor):
    from podcast_autopilot.server.editor import DRAFT_HISTORY_FUTURE, DRAFT_HISTORY_PAST

    client, url, _directory, _ = editor
    current = client.get(url).json()
    past = [_snapshot(True, 2.0 + index * 0.05) for index in range(DRAFT_HISTORY_PAST + 1)]
    future = [_snapshot(True, 5.0 + index * 0.05) for index in range(DRAFT_HISTORY_FUTURE + 3)]
    saved = client.put(url + "/draft-backups",
                       json={"revision": current["revision"], "items": cut_items(),
                             "history": {"past": past, "future": future}})
    assert saved.status_code == 200, saved.text

    history = client.get(url + f'/history/{saved.json()["revision"]}',
                         params={"revision": current["revision"], "drafts": True}).json()["history"]
    assert len(history["past"]) == DRAFT_HISTORY_PAST
    assert len(history["future"]) == DRAFT_HISTORY_FUTURE
    # The oldest undo step is the one dropped, and the next Redo is kept.
    assert history["past"][-1][1]["start"] == past[-1][1]["start"]
    assert history["past"][0][1]["start"] == past[1][1]["start"]
    assert history["future"][0][1]["start"] == future[0][1]["start"]


def test_a_draft_without_history_is_unchanged_and_answers_without_one(editor):
    client, url, directory, _ = editor
    current = client.get(url).json()
    saved = client.put(url + "/draft-backups", json={"revision": current["revision"], "items": cut_items()})
    assert saved.status_code == 200
    stored = json.loads(next((directory / "editor-drafts").glob("*.json")).read_text(encoding="utf-8"))
    assert "history" not in stored
    restored = client.get(url + f'/history/{saved.json()["revision"]}',
                          params={"revision": current["revision"], "drafts": True})
    assert "history" not in restored.json()


def test_saved_plan_history_never_carries_a_draft_stack(editor):
    """`drafts=false` reads `editor-history/`, which archives saved plans only."""
    client, url, _directory, _ = editor
    current = client.get(url).json()
    saved = client.put(url, json={"revision": current["revision"], "items": cut_items()})
    assert saved.status_code == 200, saved.text
    restored = client.get(url + f'/history/{current["revision"]}',
                          params={"revision": saved.json()["revision"]})
    assert restored.status_code == 200, restored.text
    assert "history" not in restored.json()


def test_a_damaged_history_does_not_cost_the_draft(editor):
    client, url, directory, _ = editor
    current = client.get(url).json()
    saved = client.put(url + "/draft-backups",
                       json={"revision": current["revision"], "items": cut_items(),
                             "history": {"past": [_snapshot(False)], "future": []}})
    archive = directory / "editor-drafts" / f'{saved.json()["revision"]}.json'
    document = json.loads(archive.read_text(encoding="utf-8"))
    document["history"] = {"past": "not a list of snapshots"}
    raw = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    archive.unlink()
    damaged = __import__("hashlib").sha256(raw).hexdigest()
    (directory / "editor-drafts" / f"{damaged}.json").write_bytes(raw)

    restored = client.get(url + f"/history/{damaged}",
                          params={"revision": current["revision"], "drafts": True})
    assert restored.status_code == 200, restored.text
    assert [item["id"] for item in restored.json()["items"]] == ["before", "manual", "after"]
    assert "history" not in restored.json()


def test_one_history_snapshot_is_bounded_like_the_draft_it_mirrors():
    """中-3: a snapshot is capped by the parser, not only by the cap below it."""
    from pydantic import ValidationError

    from podcast_autopilot.server.editor import DRAFT_HISTORY_ITEM_LIMIT, DraftHistory

    item = {"id": "a", "kind": "keep", "start": 0.0, "end": 1.0, "reason": ""}
    with pytest.raises(ValidationError) as failure:
        DraftHistory(past=[[item] * (DRAFT_HISTORY_ITEM_LIMIT + 1)])
    assert f"at most {DRAFT_HISTORY_ITEM_LIMIT} items" in str(failure.value)
    assert len(DraftHistory(past=[[item] * 3]).past[0]) == 3


def test_an_oversized_backup_is_refused_on_its_declared_size(editor):
    """413 comes from `content-length`, before the document becomes models.

    The cap inside the handler can only run once the whole body has been
    validated; this guard is what stops a 200-snapshot history being paid for
    first (中-3). The route carries it as a dependency, so the unit check below
    is the one that pins the rule.
    """
    from fastapi import HTTPException
    from starlette.requests import Request

    from podcast_autopilot.server.editor import DRAFT_BACKUP_MAX_BYTES, _refuse_oversized_backup

    def _request(headers):
        return Request({"type": "http", "method": "PUT", "path": "/", "headers": headers})

    with pytest.raises(HTTPException) as failure:
        _refuse_oversized_backup(_request([(b"content-length", str(DRAFT_BACKUP_MAX_BYTES + 1).encode())]))
    assert failure.value.status_code == 413
    assert "4 MB" in failure.value.detail
    # A body inside the cap, one with no declared length, and a malformed
    # header all fall through to the handler's own check.
    assert _refuse_oversized_backup(_request([(b"content-length", b"1024")])) is None
    assert _refuse_oversized_backup(_request([])) is None
    assert _refuse_oversized_backup(_request([(b"content-length", b"lots")])) is None

    client, url, _directory, _ = editor
    current = client.get(url).json()
    body = {"revision": current["revision"], "items": cut_items(),
            "history": {"past": [[{"id": f"item-{index}", "kind": "keep", "start": 0.0,
                                   "end": 10.0, "reason": "x" * 400} for index in range(2000)]] * 30,
                        "future": []}}
    assert client.put(url + "/draft-backups", json=body).status_code == 413


def test_history_counts_against_the_four_megabyte_backup_cap(editor):
    client, url, _directory, _ = editor
    current = client.get(url).json()
    heavy = [{"id": f"item-{index}", "kind": "keep", "start": 0.0, "end": 10.0,
              "reason": "x" * 400} for index in range(2000)]
    response = client.put(url + "/draft-backups",
                          json={"revision": current["revision"], "items": cut_items(),
                                "history": {"past": [heavy] * 30, "future": []}})
    assert response.status_code == 413
    assert "4 MB" in response.json()["detail"]


def test_draft_carries_splits_and_names_a_bad_one(editor):
    """Part E2: `PUT .../editor` saves episode boundaries, and 422s name the split."""
    client, url, directory, _ = editor
    snapshot = client.get(url).json()
    assert "splits" not in snapshot["plan"]

    saved = client.put(url, json={
        "revision": snapshot["revision"],
        "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 4.0, "title": "Second episode", "episode": 2}],
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["plan"]["splits"] == [
        {"id": "split-0001", "at": 4.0, "title": "Second episode", "episode": 2},
    ]
    assert json.loads((directory / "plan.json").read_text(encoding="utf-8"))["splits"][0]["at"] == 4.0

    # Out of bounds: the error names the split, not the plan.
    revision = saved.json()["revision"]
    rejected = client.put(url, json={
        "revision": revision,
        "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 99.0}],
    })
    assert rejected.status_code == 422, rejected.text
    assert any("split-0001" in error for error in rejected.json()["detail"])

    # Two boundaries closer than the minimum episode length.
    close = client.put(url, json={
        "revision": revision,
        "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 3.0}, {"id": "split-0002", "at": 4.0}],
    })
    assert close.status_code == 422
    assert any("split-0002" in error for error in close.json()["detail"])

    # Duplicate ids are refused before the audit sees them.
    duplicate = client.put(url, json={
        "revision": revision,
        "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 3.0}, {"id": "split-0001", "at": 7.0}],
    })
    assert duplicate.status_code == 422
    assert "Split identifiers" in duplicate.json()["detail"]


def test_a_draft_without_splits_leaves_the_saved_ones_alone(editor):
    """A client that predates episode splitting must not silently drop them."""
    client, url, directory, _ = editor
    snapshot = client.get(url).json()
    saved = client.put(url, json={
        "revision": snapshot["revision"],
        "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 4.0, "title": "Second"}],
    })
    revision = saved.json()["revision"]
    again = client.put(url, json={"revision": revision, "items": snapshot["plan"]["items"]})
    assert again.status_code == 200, again.text
    assert again.json()["plan"]["splits"][0]["id"] == "split-0001"

    # An explicit empty list is how a client clears them.
    cleared = client.put(url, json={"revision": again.json()["revision"],
                                    "items": snapshot["plan"]["items"], "splits": []})
    assert cleared.status_code == 200
    assert "splits" not in cleared.json()["plan"]
    assert "splits" not in json.loads((directory / "plan.json").read_text(encoding="utf-8"))


def test_draft_backups_carry_splits(editor):
    client, url, _directory, _ = editor
    snapshot = client.get(url).json()
    backup = client.put(f"{url}/draft-backups", json={
        "revision": snapshot["revision"],
        "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 4.0, "title": "Second"}],
    })
    assert backup.status_code == 200, backup.text
    restored = client.get(f"{url}/history/{backup.json()['revision']}",
                          params={"revision": snapshot["revision"], "drafts": True})
    assert restored.status_code == 200, restored.text
    assert restored.json()["splits"] == [{"id": "split-0001", "at": 4.0, "title": "Second", "episode": None}]


def test_restoring_a_version_restores_that_versions_splits_not_todays(editor):
    """Adversarial review #5: the non-draft restore path built its candidate
    without the archived splits, so it returned the *live* ones -- and audited
    yesterday's items against today's boundaries, which 422s naming a split the
    user is not restoring."""
    client, url, _directory, _ = editor
    snapshot = client.get(url).json()
    identity = snapshot["plan"]["items"]
    with_cut = [
        {"id": "keep-a", "kind": "keep", "start": 0, "end": 3.5, "reason": "identity"},
        {"id": "cut-a", "kind": "cut", "start": 3.5, "end": 4.5, "reason": "manual"},
        {"id": "keep-b", "kind": "keep", "start": 4.5, "end": 10, "reason": "identity"},
    ]
    first = client.put(url, json={"revision": snapshot["revision"], "items": with_cut})
    assert first.status_code == 200, first.text
    archived_revision = first.json()["revision"]

    second = client.put(url, json={"revision": archived_revision, "items": identity,
                                   "splits": [{"id": "split-0001", "at": 4.0, "title": "Second"}]})
    assert second.status_code == 200, second.text
    current = second.json()["revision"]

    restored = client.get(f"{url}/history/{archived_revision}", params={"revision": current})
    # The archived items removed 4.0 s; auditing them against today's split at
    # 4.0 s used to fail with "split-0001 ... is inside removed item cut-a".
    assert restored.status_code == 200, restored.text
    assert restored.json()["splits"] == []
    assert [item["id"] for item in restored.json()["items"]] == ["keep-a", "cut-a", "keep-b"]


def test_restoring_a_version_that_had_a_split_brings_the_split_back(editor):
    client, url, _directory, _ = editor
    snapshot = client.get(url).json()
    identity = snapshot["plan"]["items"]
    with_split = client.put(url, json={"revision": snapshot["revision"], "items": identity,
                                       "splits": [{"id": "split-0001", "at": 4.0, "title": "Second"}]})
    assert with_split.status_code == 200, with_split.text
    archived_revision = with_split.json()["revision"]

    cleared = client.put(url, json={"revision": archived_revision, "items": identity, "splits": []})
    assert cleared.status_code == 200, cleared.text

    restored = client.get(f"{url}/history/{archived_revision}",
                          params={"revision": cleared.json()["revision"]})
    assert restored.status_code == 200, restored.text
    assert restored.json()["splits"] == [
        {"id": "split-0001", "at": 4.0, "title": "Second", "episode": None}]


def test_a_split_may_not_claim_the_manifests_episode_number(editor):
    """The manifest in the fixture is episode 1, so a split numbered 1 would
    render a second episode straight over ep01/ep01.mp3."""
    client, url, _directory, _ = editor
    snapshot = client.get(url).json()
    clash = client.put(url, json={
        "revision": snapshot["revision"], "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 4.0, "episode": 1}]})
    assert clash.status_code == 422
    assert any("split-0001" in error and "ep01" in error for error in clash.json()["detail"])

    ok = client.put(url, json={
        "revision": snapshot["revision"], "items": snapshot["plan"]["items"],
        "splits": [{"id": "split-0001", "at": 4.0, "episode": 2}]})
    assert ok.status_code == 200, ok.text
