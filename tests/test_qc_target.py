from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from podcast_autopilot import qc
from podcast_autopilot.server.app import create_app


@pytest.fixture
def client(tmp_path):
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text("title: Demo\nepisode: 1\nparts:\n  - voice.wav\n", encoding="utf-8")
    part = tmp_path / "out" / "demo" / "parts" / "voice"
    part.mkdir(parents=True)
    (part / "voice.clean.wav").write_bytes(b"source")
    with TestClient(create_app(project_root=tmp_path)) as browser:
        yield browser, part


def test_edited_qc_never_falls_back_to_source(client, monkeypatch):
    browser, part = client
    analyzer = Mock(return_value=Mock(to_dict=lambda: {"compliant": True}))
    monkeypatch.setattr(qc, "measure_qc", analyzer)
    endpoint = "/api/episodes/demo/parts/voice/qc"
    assert browser.get(endpoint + "?variant=edited").status_code == 404
    analyzer.assert_not_called()
    (part / "voice.edited.wav").write_bytes(b"export")
    response = browser.get(endpoint + "?variant=edited")
    assert response.status_code == 200, response.text
    assert analyzer.call_args.args[0] == part / "voice.edited.wav"
    assert response.json()["analyzed_audio"]["filename"] == "voice.edited.wav"
    assert response.json()["render_receipt"]["status"] == "unverified"
    source = browser.get(endpoint).json()
    assert source["analyzed_audio"]["filename"] == "voice.clean.wav"
    assert source["analyzed_audio"]["sha256"] != response.json()["analyzed_audio"]["sha256"]
    assert browser.get(endpoint + "?variant=invalid").status_code == 422


def test_changed_audio_rejects_qc_result(client, monkeypatch):
    browser, part = client
    def changing(path, *args, **kwargs):
        path.write_bytes(b"modified during scan")
        return Mock(to_dict=lambda: {"compliant": True})
    monkeypatch.setattr(qc, "measure_qc", changing)
    response = browser.get("/api/episodes/demo/parts/voice/qc")
    assert response.status_code == 409, response.text
