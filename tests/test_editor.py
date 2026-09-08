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


def cut_items():
    return [
        {"id": "before", "kind": "keep", "start": 0, "end": 2},
        {"id": "manual", "kind": "cut", "start": 2, "end": 3},
        {"id": "after", "kind": "keep", "start": 3, "end": 10},
    ]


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
