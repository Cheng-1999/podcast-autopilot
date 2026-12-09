"""Part C5: cut-list export (JSON and CMX3600 EDL).

The system already knows what it removed; this is the one shape another
editing tool can read. Two things have to be right or the export is worse than
nothing: the timecode arithmetic, and the distinction between a span that was
removed (the timeline moves) and one that was muted (it does not).
"""
from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from podcast_autopilot import cutlist
from podcast_autopilot.audit import sha256_of_file
from podcast_autopilot.plan import EditPlan, PlanItem, ProfileInfo, SourceInfo, save_plan
from podcast_autopilot.server import create_app

RATE = 16000


def _tone(path: Path, seconds: float) -> None:
    frames = bytearray()
    for index in range(int(seconds * RATE)):
        frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 300 * index / RATE)))
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(bytes(frames))


@pytest.mark.parametrize("seconds,expected", [
    (0.0, "00:00:00:00"),
    (100.5, "00:01:40:12"),   # the spec's example: 2512 frames at 25 fps
    (1.0, "00:00:01:00"),
    (3661.04, "01:01:01:01"),
    (0.039, "00:00:00:00"),   # truncation, never rounding onto the next frame
])
def test_edl_timecode_math_at_25_fps(seconds, expected):
    assert cutlist.seconds_to_timecode(seconds) == expected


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
    _tone(audio, 20.0)
    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1", created="2026-09-12",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=20.0, sr=RATE, channels=1),
        profile=ProfileInfo(name="default"),
        items=[
            PlanItem(id="keep-0", kind="keep", start=0.0, end=4.0),
            PlanItem(id="cut-1", kind="cut", start=4.0, end=6.0, reason="dead air"),
            PlanItem(id="keep-1", kind="keep", start=6.0, end=12.0),
            PlanItem(id="mute-1", kind="cut", start=12.0, end=13.0, mode="mute", reason="cough"),
            PlanItem(id="keep-2", kind="keep", start=13.0, end=20.0),
            PlanItem(id="cut-off", kind="cut", start=15.0, end=16.0, enabled=False, reason="not taken"),
        ],
    )
    save_plan(plan, directory / "plan.json")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        yield client, "/api/episodes/demo/parts/voice", directory, plan


def test_json_cut_list_round_trips_requested_and_refined_columns(part):
    client, url, directory, _plan = part
    response = client.get(url + "/cutlist")
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"] == 'attachment; filename="voice.cutlist.json"'
    body = response.json()
    assert body["part"] == "voice"
    assert body["revision"] == sha256_of_file(directory / "plan.json")
    assert body["fps"] == 25

    rows = {row["id"]: row for row in body["cuts"]}
    assert set(rows) == {"cut-1", "mute-1"}, "a disabled cut is not part of this render"
    assert rows["cut-1"]["mode"] == "cut" and rows["cut-1"]["kind"] == "cut"
    assert rows["cut-1"]["source_in"] == 4.0 and rows["cut-1"]["source_out"] == 6.0
    assert rows["cut-1"]["reason"] == "dead air"
    # The refined columns are what the render will actually take out, which the
    # splice engine may widen into adjacent silence.
    assert rows["cut-1"]["refined_in"] <= 4.0 and rows["cut-1"]["refined_out"] >= 6.0
    assert rows["mute-1"]["mode"] == "mute"
    assert (rows["mute-1"]["refined_in"], rows["mute-1"]["refined_out"]) == (12.0, 13.0)


def test_the_edl_has_one_event_per_kept_segment_and_never_splits_on_a_mute(part):
    client, url, _directory, _plan = part
    response = client.get(url + "/cutlist", params={"format": "edl"})
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"] == 'attachment; filename="voice.cutlist.edl"'
    text = response.text
    assert text.splitlines()[0] == "TITLE: voice"
    assert text.splitlines()[1] == "FCM: NON-DROP FRAME"

    events = [line for line in text.splitlines() if line[:3].isdigit()]
    assert len(events) == 2, "one cut splits the part in two; the mute must not split it further"
    assert events[0].startswith("001  AX       AA     C        00:00:00:00 ")
    # Record timecode is continuous: the second event starts where the first ended.
    first_record_out = events[0].split()[-1]
    assert events[1].split()[-2] == first_record_out

    assert "* CUT: cut-1 cut" in text
    assert any(line.startswith("M2   AX") for line in text.splitlines())
    assert "* MUTE: mute-1 cut 12.000-13.000 cough" in text


def test_an_unknown_format_is_refused(part):
    client, url, _directory, _plan = part
    assert client.get(url + "/cutlist", params={"format": "xml"}).status_code == 422


def test_the_edl_of_a_plan_with_no_cuts_is_one_full_length_event(tmp_path):
    audio = tmp_path / "voice.clean.wav"
    _tone(audio, 100.5)
    plan = EditPlan(
        schema="podcast-autopilot.edit-plan/v1", created="2026-09-12",
        source=SourceInfo(path=str(audio), sha256=sha256_of_file(audio), duration=100.5, sr=RATE, channels=1),
        profile=ProfileInfo(name="default"),
        items=[PlanItem(id="keep-0", kind="keep", start=0.0, end=100.5)],
    )
    text = cutlist.render_edl(plan, cutlist.cutlist_rows(plan), "voice")
    events = [line for line in text.splitlines() if line[:3].isdigit()]
    assert len(events) == 1
    assert events[0].endswith("00:00:00:00 00:01:40:12 00:00:00:00 00:01:40:12")
