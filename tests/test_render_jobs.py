"""Part C1: asynchronous, cancellable preview and export render jobs.

The behaviour under test is not "a WAV appears" -- `test_editor.py` already
covers the synchronous preview -- but the four properties that make a
66-minute part editable at all: the request returns immediately, progress is
reported, a cancel really stops ffmpeg and leaves no partial file, and the
editor keeps working the whole time.
"""
from __future__ import annotations

import json
import threading
import time
import wave
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.plan import ProfileInfo, SourceInfo, make_identity_keep_plan, save_plan
from podcast_autopilot.server import create_app
from podcast_autopilot.server import jobs as jobs_mod

ASYNC = {"Prefer": "respond-async"}


def _write_wav(path: Path, seconds: float = 6.0, rate: int = 16000) -> None:
    """A quiet-but-not-digital-silence tone, so the splice engine has audio."""
    import math
    import struct

    frames = bytearray()
    for index in range(int(seconds * rate)):
        value = int(6000 * math.sin(2 * math.pi * 220 * index / rate))
        frames += struct.pack("<h", value)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(bytes(frames))


@pytest.fixture
def part(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    episodes = tmp_path / "episodes"
    episodes.mkdir()
    (episodes / "demo.yaml").write_text(
        yaml.safe_dump({"title": "Demo", "episode": 1, "parts": ["voice.wav"]}), encoding="utf-8")
    directory = tmp_path / "out" / "demo" / "parts" / "voice"
    directory.mkdir(parents=True)
    audio = directory / "voice.clean.wav"
    _write_wav(audio)
    plan = make_identity_keep_plan(
        SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=6.0, sr=16000, channels=1),
        ProfileInfo(name="default"), "2026-09-12")
    save_plan(plan, directory / "plan.json")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        yield client, "/api/episodes/demo/parts/voice", directory, app.state.job_manager


def _revision(client, url):
    return client.get(url + "/editor").json()["revision"]


def _wait(client, job_id, *, timeout=90.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} never finished")


def _cut_items(revision_items):
    return [
        {"id": "keep-a", "kind": "keep", "start": 0.0, "end": 2.0},
        {"id": "cut-1", "kind": "cut", "start": 2.0, "end": 3.0, "reason": "dead air"},
        {"id": "keep-b", "kind": "keep", "start": 3.0, "end": 6.0},
    ]


def test_async_preview_returns_a_job_and_a_playable_result(part):
    client, url, directory, _manager = part
    revision = _revision(client, url)
    accepted = client.post(url + "/editor/preview", headers=ASYNC,
                           json={"revision": revision, "items": _cut_items(None)})
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job_id"]

    job = _wait(client, job_id)
    assert job["status"] == "done", job
    result = job["result"]
    assert result["mode"] == "preview" and result["part"] == "voice"
    assert result["path"].endswith(f"previews/{job_id}.wav")
    assert result["url"] == f"/api/media/demo/parts/voice/previews/{job_id}.wav"
    assert result["duration_s"] == pytest.approx(5.0, abs=0.2), "one second removed"
    assert isinstance(result["joins_flagged"], int)

    # Served through the media endpoint, with Range, so the browser can seek.
    played = client.get(result["url"], headers={"Range": "bytes=0-99"})
    assert played.status_code == 206
    assert played.headers["Content-Range"].startswith("bytes 0-99/")

    # A preview never touches the export, the plan or the receipt.
    assert not (directory / "voice.edited.wav").exists()
    assert not (directory / "receipt.json").exists()
    assert json.loads((directory / "plan.json").read_text(encoding="utf-8"))["items"][0]["kind"] == "keep"


def test_preview_progress_events_reach_the_event_stream(part):
    client, url, _directory, _manager = part
    revision = _revision(client, url)
    job_id = client.post(url + "/editor/preview", headers=ASYNC,
                         json={"revision": revision, "items": _cut_items(None)}).json()["job_id"]
    _wait(client, job_id)
    events = [json.loads(line[len("data: "):])
              for line in client.get(f"/api/jobs/{job_id}/events").text.splitlines()
              if line.startswith("data: ")]
    progress = [event for event in events if event["event"] == "progress"]
    assert progress, events
    assert all(event["stage"] == "render" and event["part"] == "voice" for event in progress)
    assert progress[-1]["progress"] == pytest.approx(1.0)
    assert [event["event"] for event in events][-1] == "job_finished"


def test_preview_keeps_only_the_newest_three_renders(part):
    client, url, directory, _manager = part
    for _ in range(4):
        revision = _revision(client, url)
        job_id = client.post(url + "/editor/preview", headers=ASYNC,
                             json={"revision": revision, "items": _cut_items(None)}).json()["job_id"]
        assert _wait(client, job_id)["status"] == "done"
    assert len(list((directory / "previews").glob("*.wav"))) == jobs_mod.PREVIEW_RETENTION


def test_a_second_render_of_the_same_part_is_refused_with_the_running_job_id(part, monkeypatch):
    client, url, _directory, manager = part
    release = threading.Event()
    started = threading.Event()

    def slow_render(job, project_root):
        started.set()
        release.wait(10)
        job.result = {"mode": job.mode, "part": job.part_id, "path": "", "url": None,
                      "duration_s": 0.0, "joins_flagged": 0}

    monkeypatch.setattr(jobs_mod, "_run_render", slow_render)
    revision = _revision(client, url)
    first = client.post(url + "/editor/preview", headers=ASYNC, json={"revision": revision, "items": _cut_items(None)})
    assert first.status_code == 202
    assert started.wait(5)
    try:
        second = client.post(url + "/editor/preview", headers=ASYNC,
                             json={"revision": revision, "items": _cut_items(None)})
        assert second.status_code == 409
        assert first.json()["job_id"] in second.json()["detail"]
    finally:
        release.set()
    _wait(client, first.json()["job_id"])


def test_the_editor_keeps_working_while_a_render_runs(part, monkeypatch):
    """The invariant that makes async previews worth having: a render holds no
    editor lock, so a human can keep cutting while the part renders."""
    client, url, directory, _manager = part
    release = threading.Event()
    started = threading.Event()

    def slow_render(job, project_root):
        started.set()
        release.wait(10)
        job.result = {"mode": job.mode, "part": job.part_id, "path": "", "url": None,
                      "duration_s": 0.0, "joins_flagged": 0}

    monkeypatch.setattr(jobs_mod, "_run_render", slow_render)
    revision = _revision(client, url)
    job_id = client.post(url + "/editor/preview", headers=ASYNC,
                         json={"revision": revision, "items": _cut_items(None)}).json()["job_id"]
    assert started.wait(5)
    try:
        saved = client.put(url + "/editor", json={"revision": revision, "items": _cut_items(None)})
        assert saved.status_code == 200, saved.text
        assert client.get(url + "/editor").status_code == 200
        assert client.get(url + "/cutlist").status_code == 200
    finally:
        release.set()
    _wait(client, job_id)
    assert json.loads((directory / "plan.json").read_text(encoding="utf-8"))["items"][1]["id"] == "cut-1"


def test_a_render_is_refused_while_a_pipeline_run_holds_the_episode(part, monkeypatch):
    client, url, _directory, manager = part
    started, release = threading.Event(), threading.Event()

    def blocking_run_episode(*args, **kwargs):
        started.set()
        release.wait(10)
        raise jobs_mod.run_mod.CancelledError("stop")

    monkeypatch.setattr(jobs_mod.run_mod, "run_episode", blocking_run_episode)
    revision = _revision(client, url)  # a run locks the editor, so read it first
    run = client.post("/api/episodes/demo/run", json={})
    assert run.status_code == 200, run.text
    assert started.wait(5)
    try:
        refused = client.post(url + "/editor/preview", headers=ASYNC,
                              json={"revision": revision, "items": _cut_items(None)})
        assert refused.status_code == 409
    finally:
        release.set()


def test_cancel_kills_ffmpeg_rather_than_waiting_for_it(tmp_path):
    """The level the cancel has to reach. A flag checked between stages would
    leave a 66-minute encode running for another ten minutes."""
    from podcast_autopilot import ffmpeg as ffmpeg_mod

    output = tmp_path / "long.wav"
    seen = threading.Event()
    killed: list = []
    real_kill = ffmpeg_mod.kill_process_tree

    def watched_kill(proc):
        killed.append(proc.pid)
        real_kill(proc)

    ffmpeg_mod.kill_process_tree = watched_kill
    started = time.monotonic()
    try:
        with pytest.raises(ffmpeg_mod.FFmpegCancelled):
            ffmpeg_mod.run_ffmpeg_with_progress(
                ["-f", "lavfi", "-i", "sine=frequency=440:duration=1800", "-ar", "8000", "-ac", "1",
                 str(output)],
                duration=1800.0,
                progress=lambda _fraction: seen.set(),
                should_cancel=lambda: seen.is_set(),
            )
    finally:
        ffmpeg_mod.kill_process_tree = real_kill
    assert killed, "the ffmpeg process tree was never killed"
    assert time.monotonic() - started < 30.0, "cancel did not stop the encode promptly"


def test_a_cancelled_render_leaves_no_partial_preview_behind(part, monkeypatch):
    client, url, directory, _manager = part
    running = threading.Event()

    def cancellable(*args, **kwargs):
        out_path = Path(kwargs["out_path"])
        out_path.write_bytes(b"RIFF partial")  # what a killed ffmpeg leaves
        running.set()
        should_cancel = kwargs["should_cancel"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if should_cancel():
                raise jobs_mod.ffmpeg_mod.FFmpegCancelled("ffmpeg was cancelled")
            time.sleep(0.01)
        raise AssertionError("cancel never reached the render")

    monkeypatch.setattr(jobs_mod.apply_mod, "apply_plan_with_joins", cancellable)
    job_id = client.post(url + "/editor/preview", headers=ASYNC,
                         json={"revision": _revision(client, url), "items": _cut_items(None)}).json()["job_id"]
    assert running.wait(5)
    assert (directory / "previews" / f"{job_id}.wav").exists()
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    job = _wait(client, job_id)
    assert job["status"] == "cancelled", job
    assert "result" not in job
    assert not (directory / "previews" / f"{job_id}.wav").exists()


def test_export_requires_the_saved_revision_and_refreshes_the_receipt(part):
    client, url, directory, _manager = part
    revision = _revision(client, url)
    stale = client.post(url + "/editor/export", json={"revision": "0" * 64})
    assert stale.status_code == 409

    saved = client.put(url + "/editor", json={"revision": revision, "items": _cut_items(None)})
    assert saved.status_code == 200, saved.text
    new_revision = saved.json()["revision"]
    assert client.post(url + "/editor/export", json={"revision": revision}).status_code == 409

    accepted = client.post(url + "/editor/export", json={"revision": new_revision})
    assert accepted.status_code == 202, accepted.text
    job = _wait(client, accepted.json()["job_id"])
    assert job["status"] == "done", job
    assert job["result"]["mode"] == "export"
    assert job["result"]["url"] == "/api/media/demo/parts/voice/voice.edited.wav"

    assert (directory / "voice.edited.wav").is_file()
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["plan"]["sha256"] == new_revision
    assert receipt["output"]["sha256"] == sha256_of_file(directory / "voice.edited.wav")
    qc = client.get(url + "/qc", params={"variant": "edited"}).json()
    assert qc["render_receipt"]["status"] == "current"


def test_export_marks_the_apply_stage_cached_for_the_next_run(part):
    """Without this the next pipeline run re-renders the identical file."""
    from podcast_autopilot import run as run_mod
    from podcast_autopilot.cli import _resolve_profile_config_path
    from podcast_autopilot.config import load_config

    client, url, directory, _manager = part
    revision = _revision(client, url)
    saved = client.put(url + "/editor", json={"revision": revision, "items": _cut_items(None)})
    job = _wait(client, client.post(url + "/editor/export",
                                    json={"revision": saved.json()["revision"]}).json()["job_id"])
    assert job["status"] == "done", job

    cache = json.loads((directory / "stage_cache.json").read_text(encoding="utf-8"))
    assert cache["apply"]["version"] == run_mod.STAGE_VERSIONS["apply"]

    # The pipeline resolves the part from the manifest, so the source has to
    # exist for a dry run even though a dry run never reads a sample of it.
    source = Path.cwd() / "episodes" / "voice.wav"
    source.write_bytes((directory / "voice.clean.wav").read_bytes())
    (directory / "transcript.json").write_text('{"segments": [], "language": "en"}', encoding="utf-8")
    config_path = _resolve_profile_config_path("default", base_dir=Path.cwd())
    report = run_mod.run_part(
        source, directory.parent, load_config(config_path),
        run_mod._profile_sha256(config_path), "small", skip={"probe", "clean", "transcribe"},
        force=False, dry_run=True,
    )
    apply_stage = next(stage for stage in report.stages if stage.name == "apply")
    assert apply_stage.status == "cached", [(s.name, s.status) for s in report.stages]


def test_get_job_omits_result_until_the_render_finished(part, monkeypatch):
    client, url, _directory, _manager = part
    release, started = threading.Event(), threading.Event()

    def slow_render(job, project_root):
        started.set()
        release.wait(10)
        job.result = {"mode": job.mode, "part": job.part_id, "path": "x", "url": None,
                      "duration_s": 1.0, "joins_flagged": 0}

    monkeypatch.setattr(jobs_mod, "_run_render", slow_render)
    job_id = client.post(url + "/editor/preview", headers=ASYNC,
                         json={"revision": _revision(client, url), "items": _cut_items(None)}).json()["job_id"]
    assert started.wait(5)
    running = client.get(f"/api/jobs/{job_id}").json()
    assert running["kind"] == "render" and running["mode"] == "preview"
    assert "result" not in running
    assert running["progress"] is not None
    release.set()
    assert _wait(client, job_id)["result"]["duration_s"] == 1.0


def test_the_synchronous_preview_still_returns_a_blob(part):
    client, url, _directory, _manager = part
    response = client.post(url + "/editor/preview",
                           json={"revision": _revision(client, url), "items": _cut_items(None)})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/wav")


def _later_items():
    """A different edit, so saving it changes the plan revision."""
    return [
        {"id": "keep-a", "kind": "keep", "start": 0.0, "end": 1.5},
        {"id": "cut-1", "kind": "cut", "start": 1.5, "end": 2.5, "reason": "second thoughts"},
        {"id": "keep-b", "kind": "keep", "start": 2.5, "end": 6.0},
    ]


def _cancellable_render(running: threading.Event):
    """An `apply_plan_with_joins` that leaves a partial and stops on cancel."""
    def render(*args, **kwargs):
        partial = Path(kwargs["out_path"])
        partial.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(b"RIFF partial")  # what a killed ffmpeg leaves
        running.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if kwargs["should_cancel"]():
                raise jobs_mod.ffmpeg_mod.FFmpegCancelled("ffmpeg was cancelled")
            time.sleep(0.01)
        raise AssertionError("cancel never reached the render")
    return render


def test_a_cancelled_export_keeps_the_last_good_export_and_deletes_only_its_own_partial(part, monkeypatch):
    """The export the receipt describes must survive a cancel of the next one.

    A cancel used to unlink `<part>.edited.wav` -- a file the render had not
    written yet -- so it deleted the previous good export and left the real
    partial behind under `<part>/<stem>/`.
    """
    client, url, directory, _manager = part
    saved = client.put(url + "/editor", json={"revision": _revision(client, url), "items": _cut_items(None)})
    revision = saved.json()["revision"]
    first = _wait(client, client.post(url + "/editor/export", json={"revision": revision}).json()["job_id"])
    assert first["status"] == "done", first
    good = (directory / "voice.edited.wav").read_bytes()
    receipt = (directory / "receipt.json").read_text(encoding="utf-8")

    running = threading.Event()
    monkeypatch.setattr(jobs_mod.apply_mod, "apply_plan_with_joins", _cancellable_render(running))
    job_id = client.post(url + "/editor/export", json={"revision": revision}).json()["job_id"]
    assert running.wait(5)
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    job = _wait(client, job_id)

    assert job["status"] == "cancelled", job
    assert (directory / "voice.edited.wav").read_bytes() == good, "the last good export was deleted"
    assert (directory / "receipt.json").read_text(encoding="utf-8") == receipt
    assert not (directory / "voice.clean").exists(), "the partial and its directory were orphaned"
    assert client.get(url + "/qc", params={"variant": "edited"}).json()["render_receipt"]["status"] == "current"


def test_an_export_does_not_cache_a_plan_that_changed_while_it_rendered(part, monkeypatch):
    """A save mid-render must not make the next `run` ship this export as the new plan."""
    client, url, directory, _manager = part
    saved = client.put(url + "/editor", json={"revision": _revision(client, url), "items": _cut_items(None)})
    rendered = saved.json()["revision"]

    started, release = threading.Event(), threading.Event()
    real = jobs_mod.apply_mod.apply_plan_with_joins

    def gated(*args, **kwargs):
        started.set()
        release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(jobs_mod.apply_mod, "apply_plan_with_joins", gated)
    job_id = client.post(url + "/editor/export", json={"revision": rendered}).json()["job_id"]
    assert started.wait(5)
    # C1 keeps the editor writable for the whole render; this is that save.
    edited = client.put(url + "/editor", json={"revision": rendered, "items": _later_items()})
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] != rendered
    release.set()
    job = _wait(client, job_id)
    assert job["status"] == "done", job

    cache_path = directory / "stage_cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    assert "apply" not in cache, "the cache would claim a plan this export was never rendered from"
    # And the receipt names the revision that was rendered, not the saved one.
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["plan"]["sha256"] == rendered


def test_a_cancel_that_arrives_after_ffmpeg_exits_still_reports_cancelled(part, monkeypatch):
    """The join measurement is not cancellable; a stop must not turn into `done`."""
    client, url, _directory, _manager = part
    running = threading.Event()
    real = jobs_mod.apply_mod.apply_plan_with_joins

    def finishes_as_the_cancel_lands(*args, **kwargs):
        running.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not kwargs["should_cancel"]():
            time.sleep(0.01)
        return real(*args, **{**kwargs, "should_cancel": None})

    monkeypatch.setattr(jobs_mod.apply_mod, "apply_plan_with_joins", finishes_as_the_cancel_lands)
    job_id = client.post(url + "/editor/preview", headers=ASYNC,
                         json={"revision": _revision(client, url), "items": _cut_items(None)}).json()["job_id"]
    assert running.wait(5)
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
    job = _wait(client, job_id)

    assert job["status"] == "cancelled", job
    assert "result" not in job


def test_a_preview_of_the_drafts_items_survives_a_save_but_an_export_does_not(part):
    """A preview renders the draft; only an export depends on the saved plan."""
    from podcast_autopilot.cli import _resolve_profile_config_path
    from podcast_autopilot.config import load_config
    from podcast_autopilot.plan import PlanItem

    client, _url, directory, manager = part
    config_path = _resolve_profile_config_path("default", base_dir=Path.cwd())
    config = load_config(config_path)
    stale = "0" * 64  # a save landed between the 202 and the thread's first read

    preview = manager.submit_render(
        "demo", "voice", directory, config, mode="preview",
        items=[PlanItem(**item) for item in _cut_items(None)], revision=stale,
        out_dir=Path("out"), profile_config_path=config_path,
    )
    assert _wait(client, preview.id)["status"] == "done"

    export = manager.submit_render(
        "demo", "voice", directory, config, mode="export", revision=stale,
        out_dir=Path("out"), profile_config_path=config_path,
    )
    failed = _wait(client, export.id)
    assert failed["status"] == "failed"
    assert "changed in another session" in failed["error"]


# --- D5: preview render jobs do not measure joins unless asked --------------


def test_preview_skips_join_measurement_by_default(part, monkeypatch):
    from podcast_autopilot import splice as splice_mod

    client, url, _directory, _manager = part
    measured: list[int] = []
    original = splice_mod.measure_joins
    monkeypatch.setattr(splice_mod, "measure_joins",
                        lambda *args, **kwargs: measured.append(1) or original(*args, **kwargs))

    revision = _revision(client, url)
    job_id = client.post(url + "/editor/preview", headers=ASYNC,
                         json={"revision": revision, "items": _cut_items(None)}).json()["job_id"]
    job = _wait(client, job_id)
    assert job["status"] == "done", job
    assert job["result"]["measured"] is False
    assert measured == []


def test_preview_measures_joins_when_the_caller_asks(part, monkeypatch):
    from podcast_autopilot import splice as splice_mod

    client, url, _directory, _manager = part
    measured: list[int] = []
    original = splice_mod.measure_joins
    monkeypatch.setattr(splice_mod, "measure_joins",
                        lambda *args, **kwargs: measured.append(1) or original(*args, **kwargs))

    revision = _revision(client, url)
    job_id = client.post(url + "/editor/preview?measure=true", headers=ASYNC,
                         json={"revision": revision, "items": _cut_items(None)}).json()["job_id"]
    job = _wait(client, job_id)
    assert job["status"] == "done", job
    assert job["result"]["measured"] is True
    assert measured == [1]


def test_export_always_measures_its_joins(part):
    """An export's receipt is what the QC tab reads, so it never skips scoring
    -- `?measure=` is a preview-only economy and cannot switch it off."""
    client, url, _directory, _manager = part
    revision = _revision(client, url)
    job_id = client.post(url + "/editor/export?measure=false", headers=ASYNC,
                         json={"revision": revision}).json()["job_id"]
    job = _wait(client, job_id)
    assert job["status"] == "done", job
    assert job["result"]["measured"] is True
