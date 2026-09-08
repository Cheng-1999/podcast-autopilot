from fastapi.testclient import TestClient

from podcast_autopilot.server import create_app


def test_profiles_missing_directory_is_empty(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        response = client.get("/api/profiles")
    assert response.status_code == 200
    assert response.json() == []


def test_profiles_resolve_project_root_and_deduplicate_templates(tmp_path, monkeypatch):
    directory = tmp_path / "profiles"
    directory.mkdir()
    for name in ["default.yaml", "default.example.yaml", "spotify.example.yaml", "interview.yaml", "ignored.yml", "notes.txt"]:
        (directory / name).write_text("{}", encoding="utf-8")
    (directory / "not-a-file.yaml").mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    with TestClient(create_app(tmp_path)) as client:
        response = client.get("/api/profiles")
    assert response.status_code == 200
    assert response.json() == ["default", "interview", "spotify"]
