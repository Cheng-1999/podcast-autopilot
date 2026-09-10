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
