from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from podcast_autopilot.ffmpeg import generate_synthetic_audio
from podcast_autopilot.server import create_app


def _make_project(tmp_path: Path) -> Path:
    examples = tmp_path / "examples"
    examples.mkdir()
    for name in ("part1.wav", "part2.wav"):
        generate_synthetic_audio(examples / name, duration=2.0)
    manifest = {"title": "Test Episode", "episode": 1, "parts": ["part1.wav", "part2.wav"]}
    (examples / "episode.example.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return tmp_path


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    project_root = _make_project(tmp_path)
    app = create_app(project_root=project_root)
    with TestClient(app) as test_client:
        yield test_client, project_root


def _wait_for_job(client: TestClient, job_id: str, timeout: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/jobs/{job_id}").json()
        if body["status"] in ("done", "failed", "cancelled"):
            return body
        time.sleep(0.2)
    raise TimeoutError(f"job {job_id} did not finish in time")


# --- uploads -----------------------------------------------------------------


def test_upload_multipart_stores_under_media_and_probes(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "raw" / "clip.wav"
    generate_synthetic_audio(src_wav, duration=2.0)

    with open(src_wav, "rb") as fh:
        resp = c.post(
            "/api/uploads",
            files={"file": ("clip.wav", fh, "audio/wav")},
            data={"episode": "my-upload-ep"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["duration"] == pytest.approx(2.0, abs=0.2)
    assert body["sr"] > 0
    stored = Path(body["path"])
    assert stored.is_absolute()
    assert stored.is_file()
    assert stored.is_relative_to((root / "media" / "my-upload-ep").resolve())


def test_upload_rejects_unsupported_extension(client):
    c, _root = client
    resp = c.post(
        "/api/uploads",
        files={"file": ("notes.txt", b"hello", "text/plain")},
        data={"episode": "whatever"},
    )
    assert resp.status_code == 415


def test_upload_registers_existing_path_without_copying(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "external" / "existing.wav"
    generate_synthetic_audio(src_wav, duration=1.5)

    resp = c.post("/api/uploads", json={"path": str(src_wav.resolve())})
    assert resp.status_code == 200
    body = resp.json()
    assert Path(body["path"]) == src_wav.resolve()
    assert body["duration"] == pytest.approx(1.5, abs=0.2)
    assert not (root / "media").exists()


def test_upload_json_requires_absolute_existing_path(client, tmp_path):
    c, _root = client
    assert c.post("/api/uploads", json={"path": "relative/file.wav"}).status_code == 422
    assert c.post("/api/uploads", json={"path": str(tmp_path / "does" / "not" / "exist.wav")}).status_code == 404


# --- episode creation ---------------------------------------------------------


def test_create_episode_run_and_deliverables_end_to_end(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "raw" / "clip.wav"
    generate_synthetic_audio(src_wav, duration=2.0)
    with open(src_wav, "rb") as fh:
        upload = c.post("/api/uploads", files={"file": ("clip.wav", fh, "audio/wav")}).json()

    create_resp = c.post(
        "/api/episodes",
        json={"title": "Upload Episode", "episode": 42, "parts": [upload["path"]]},
    )
    assert create_resp.status_code == 200
    episode_id = create_resp.json()["id"]
    assert episode_id == "upload-episode-ep42"
    assert (root / "episodes" / f"{episode_id}.yaml").is_file()

    run_resp = c.post(f"/api/episodes/{episode_id}/run", json={"force": True})
    assert run_resp.status_code == 200
    job = _wait_for_job(c, run_resp.json()["id"])
    assert job["status"] == "done", job

    deliverables = c.get(f"/api/episodes/{episode_id}/deliverables").json()
    assert deliverables["final_mp3"] is not None
    assert deliverables["final_mp3"].startswith("/api/media/")
    assert len(deliverables["parts"]) == 1
    assert deliverables["parts"][0]["edited_wav"] is not None
    # Part E2: one row per episode, and `final_mp3` is the first of them.
    assert len(deliverables["episodes"]) == 1
    only = deliverables["episodes"][0]
    assert (only["episode"], only["title"]) == (42, "Upload Episode")
    assert only["mp3"] == deliverables["final_mp3"]
    assert only["receipt"] == deliverables["receipt"]
    assert only["duration"] > 0


def test_deliverables_lists_one_row_per_episode_when_the_plan_has_splits(client, tmp_path):
    import json as _json

    from podcast_autopilot.plan import SplitPoint, load_plan, save_plan

    c, root = client
    src_wav = tmp_path / "raw" / "split.wav"
    generate_synthetic_audio(src_wav, duration=2.0)
    create_resp = c.post("/api/episodes",
                         json={"title": "Split Episode", "episode": 7, "parts": [str(src_wav.resolve())]})
    episode_id = create_resp.json()["id"]
    job = _wait_for_job(c, c.post(f"/api/episodes/{episode_id}/run", json={"force": True}).json()["id"])
    assert job["status"] == "done", job

    part_dir = root / "out" / episode_id / "parts" / "split"
    plan = load_plan(part_dir / "plan.json")
    plan.splits = [SplitPoint(id="split-0001", at=1.0, title="The second half", episode=8)]
    save_plan(plan, part_dir / "plan.json")

    # Stand in for the second episode's export, which `run` would write.
    second = root / "out" / episode_id / "ep08"
    second.mkdir(parents=True, exist_ok=True)
    (second / "ep08.mp3").write_bytes(b"ID3 not really an mp3")
    (second / "receipt.json").write_text(_json.dumps({"duration": 0.9}), encoding="utf-8")

    deliverables = c.get(f"/api/episodes/{episode_id}/deliverables").json()
    assert [(row["episode"], row["title"]) for row in deliverables["episodes"]] == [
        (7, "Split Episode"), (8, "The second half"),
    ]
    assert deliverables["episodes"][1]["mp3"].startswith("/api/media/")
    assert deliverables["episodes"][1]["duration"] == 0.9
    # Unchanged for every reader that predates splitting.
    assert deliverables["final_mp3"] == deliverables["episodes"][0]["mp3"]


def test_create_episode_duplicate_returns_409(client, tmp_path):
    c, _root = client
    src_wav = tmp_path / "dup.wav"
    generate_synthetic_audio(src_wav, duration=1.0)
    payload = {"title": "Dup", "episode": 9, "parts": [str(src_wav.resolve())]}
    assert c.post("/api/episodes", json=payload).status_code == 200
    assert c.post("/api/episodes", json=payload).status_code == 409


def test_create_episode_chapter_past_end_returns_422(client, tmp_path):
    c, _root = client
    src_wav = tmp_path / "short.wav"
    generate_synthetic_audio(src_wav, duration=2.0)
    resp = c.post(
        "/api/episodes",
        json={
            "title": "Chapter Overflow",
            "episode": 7,
            "parts": [str(src_wav.resolve())],
            "chapters": [{"start": "00:10", "title": "Too late"}],
        },
    )
    assert resp.status_code == 422


def test_update_episode_chapters_and_tags_only(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "put_src.wav"
    generate_synthetic_audio(src_wav, duration=5.0)
    create_resp = c.post(
        "/api/episodes",
        json={"title": "Put Test", "episode": 3, "parts": [str(src_wav.resolve())]},
    )
    episode_id = create_resp.json()["id"]

    put_resp = c.put(
        f"/api/episodes/{episode_id}",
        json={"chapters": [{"start": "00:01", "title": "Intro"}], "tags": {"artist": "Someone"}},
    )
    assert put_resp.status_code == 200

    manifest_path = root / "episodes" / f"{episode_id}.yaml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    assert data["chapters"][0]["title"] == "Intro"
    assert data["tags"]["artist"] == "Someone"
    assert data["parts"] == [str(src_wav.resolve())]
    assert data["title"] == "Put Test"


def test_update_episode_rejects_bundled_example(client):
    c, _root = client
    resp = c.put(
        "/api/episodes/episode.example",
        json={"chapters": [], "tags": {}},
    )
    assert resp.status_code == 400


# --- peaks ---------------------------------------------------------------------


def test_peaks_returns_exact_buckets_and_is_cached(client):
    c, root = client
    run_resp = c.post("/api/episodes/episode.example/run", json={"force": True})
    _wait_for_job(c, run_resp.json()["id"])

    resp = c.get("/api/episodes/episode.example/parts/part1/peaks", params={"buckets": 50})
    assert resp.status_code == 200
    body = resp.json()
    assert body["buckets"] == 50
    assert len(body["peaks"]) == 50
    for lo, hi in body["peaks"]:
        assert lo <= hi

    cache_path = root / "out" / "episode.example" / "parts" / "part1" / "peaks.50.json"
    assert cache_path.is_file()
    mtime_before = cache_path.stat().st_mtime_ns

    resp2 = c.get("/api/episodes/episode.example/parts/part1/peaks", params={"buckets": 50})
    assert resp2.status_code == 200
    assert resp2.json() == body
    assert cache_path.stat().st_mtime_ns == mtime_before


def test_peaks_falls_back_to_source_before_run(client):
    c, _root = client
    resp = c.get("/api/episodes/episode.example/parts/part1/peaks", params={"buckets": 10})
    assert resp.status_code == 200
    assert len(resp.json()["peaks"]) == 10


# --- clips ---------------------------------------------------------------------


def test_clips_post_writes_clips_json_and_get_reads_it(client):
    c, root = client
    run_resp = c.post("/api/episodes/episode.example/run", json={"force": True})
    _wait_for_job(c, run_resp.json()["id"])

    resp = c.post("/api/episodes/episode.example/parts/part1/clips", json={"render": False})
    assert resp.status_code == 200
    job = _wait_for_job(c, resp.json()["id"])
    assert job["status"] == "done", job

    clips_path = root / "out" / "episode.example" / "parts" / "part1" / "clips.json"
    assert clips_path.is_file()

    get_resp = c.get("/api/episodes/episode.example/parts/part1/clips")
    assert get_resp.status_code == 200
    assert "candidates" in get_resp.json()


def test_delete_clips_removes_metadata_and_rendered_files(client):
    c, root = client
    part_dir = root / "out" / "episode.example" / "parts" / "part1"
    clips_dir = part_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    (part_dir / "clips.json").write_text('{"candidates": []}', encoding="utf-8")
    (clips_dir / "1.mp3").write_bytes(b"audio")
    (clips_dir / "1.srt").write_text("subtitle", encoding="utf-8")

    resp = c.delete("/api/episodes/episode.example/parts/part1/clips")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert not (part_dir / "clips.json").exists()
    assert not clips_dir.exists()


def test_clips_post_without_transcript_is_404(client):
    c, _root = client
    resp = c.post("/api/episodes/episode.example/parts/part1/clips", json={"render": False})
    assert resp.status_code == 404


def _write_minimal_transcript(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    segments = [
        {"id": 0, "start": 0.0, "end": 1.0, "text": "hello there", "words": []},
        {"id": 1, "start": 1.6, "end": 2.6, "text": "this is a test clip", "words": []},
    ]
    path.write_text(
        json.dumps({"schema": "podcast-autopilot.transcript/v1", "segments": segments}),
        encoding="utf-8",
    )


def test_clips_post_before_clean_stage_falls_back_to_source_audio(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "pre_clean.wav"
    generate_synthetic_audio(src_wav, duration=5.0)
    create_resp = c.post(
        "/api/episodes",
        json={"title": "Pre Clean", "episode": 7, "parts": [str(src_wav.resolve())]},
    )
    episode_id = create_resp.json()["id"]
    part_id = src_wav.stem

    part_dir = root / "out" / episode_id / "parts" / part_id
    _write_minimal_transcript(part_dir / "transcript.json")
    assert not (part_dir / f"{part_id}.clean.wav").is_file()

    resp = c.post(f"/api/episodes/{episode_id}/parts/{part_id}/clips", json={"render": False})
    assert resp.status_code == 200
    job = _wait_for_job(c, resp.json()["id"])
    assert job["status"] == "done", job

    clips_data = json.loads((part_dir / "clips.json").read_text(encoding="utf-8"))
    assert clips_data["source"]["path"] == str(src_wav.resolve())
    assert clips_data["source"]["sha256"] is not None


def test_clips_post_render_false_without_any_audio_still_succeeds(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "vanishing.wav"
    generate_synthetic_audio(src_wav, duration=5.0)
    create_resp = c.post(
        "/api/episodes",
        json={"title": "Vanishing", "episode": 8, "parts": [str(src_wav.resolve())]},
    )
    episode_id = create_resp.json()["id"]
    part_id = src_wav.stem

    part_dir = root / "out" / episode_id / "parts" / part_id
    _write_minimal_transcript(part_dir / "transcript.json")
    src_wav.unlink()  # no clean audio and no source file either

    resp = c.post(f"/api/episodes/{episode_id}/parts/{part_id}/clips", json={"render": False})
    assert resp.status_code == 200
    job = _wait_for_job(c, resp.json()["id"])
    assert job["status"] == "done", job

    clips_data = json.loads((part_dir / "clips.json").read_text(encoding="utf-8"))
    assert clips_data["source"]["path"] is None
    assert "candidates" in clips_data


def test_clips_post_render_true_without_any_audio_fails(client, tmp_path):
    c, root = client
    src_wav = tmp_path / "no_render_audio.wav"
    generate_synthetic_audio(src_wav, duration=5.0)
    create_resp = c.post(
        "/api/episodes",
        json={"title": "No Render Audio", "episode": 11, "parts": [str(src_wav.resolve())]},
    )
    episode_id = create_resp.json()["id"]
    part_id = src_wav.stem

    part_dir = root / "out" / episode_id / "parts" / part_id
    _write_minimal_transcript(part_dir / "transcript.json")
    src_wav.unlink()

    resp = c.post(f"/api/episodes/{episode_id}/parts/{part_id}/clips", json={"render": True})
    assert resp.status_code == 200
    job = _wait_for_job(c, resp.json()["id"])
    assert job["status"] == "failed", job
