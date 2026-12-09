"""Part C2: tighten recovery -- measure the pause, then say what you measured.

The editorial pass used to hand every `tighten` mark to a whole-file
`silencedetect` run whose threshold came from the whole file's loudness and
whose minimum run length came from the pause planner. On the real EP5 record
that dropped 60 of 67 tighten marks as "no silence", which reads as the model
inventing pauses. The detector below measures each span on its own decoded
audio, with the splice engine's own frames, and every drop names the pause it
found.
"""
from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import pytest

from podcast_autopilot import ai_editorial as editorial
from podcast_autopilot import splice as splice_mod
from podcast_autopilot.config import load_config

RATE = 16000
FIXTURE = Path(__file__).parent / "fixtures" / "ep5-editorial-marks.json"


def _write(path: Path, blocks: list[tuple[str, float]]) -> None:
    """A WAV built from ("speech" | "silence", seconds) blocks."""
    frames = bytearray()
    index = 0
    for kind, seconds in blocks:
        for _ in range(int(seconds * RATE)):
            value = int(11000 * math.sin(2 * math.pi * 440 * index / RATE)) if kind == "speech" else 0
            frames += struct.pack("<h", value)
            index += 1
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(bytes(frames))


def _mark(start: float, end: float, target_ms: float) -> dict:
    return {"kind": "tighten", "start": start, "end": end, "reason": "slow",
            "severity": 1, "rules": [], "target_ms": target_ms}


def test_silence_runs_finds_every_quiet_stretch_in_a_decoded_block(tmp_path):
    audio = tmp_path / "a.wav"
    _write(audio, [("speech", 1.0), ("silence", 0.8), ("speech", 0.5), ("silence", 1.4), ("speech", 0.5)])
    raw = splice_mod.decode_pcm_s16le_mono(audio, load_config(None))
    runs = splice_mod.silence_runs(raw, RATE, -60.0)
    assert len(runs) == 2
    assert runs[0][0] == pytest.approx(1.0, abs=0.02) and runs[0][1] == pytest.approx(1.8, abs=0.02)
    assert runs[1][0] == pytest.approx(2.3, abs=0.02) and runs[1][1] == pytest.approx(3.7, abs=0.02)


@pytest.mark.parametrize("blocks,expected_runs", [
    ([("speech", 3.0)], 0),
    ([("speech", 1.0), ("silence", 1.2), ("speech", 0.8)], 1),
    ([("speech", 0.5), ("silence", 0.9), ("speech", 0.4), ("silence", 1.1), ("speech", 0.4)], 2),
])
def test_a_span_with_zero_one_or_two_silent_runs(tmp_path, blocks, expected_runs):
    audio = tmp_path / "a.wav"
    _write(audio, blocks)
    total = sum(seconds for _kind, seconds in blocks)
    runs = splice_mod.span_silence_runs(audio, 0.0, total, -60.0, load_config(None), duration=total)
    assert len(runs) == expected_runs


def test_the_span_detector_only_decodes_the_span_it_was_asked_about(tmp_path):
    """The point of C2: a 66-minute file is never decoded to answer a question
    about four seconds of it."""
    audio = tmp_path / "a.wav"
    _write(audio, [("speech", 2.0), ("silence", 1.0), ("speech", 2.0)])
    seen: dict = {}
    real = splice_mod.decode_pcm_s16le_mono

    def spy(path, config=None, *, start=None, duration=None, sample_rate=None):
        seen["start"], seen["duration"] = start, duration
        return real(path, config, start=start, duration=duration, sample_rate=sample_rate)

    splice_mod.decode_pcm_s16le_mono = spy
    try:
        runs = splice_mod.span_silence_runs(audio, 2.0, 3.0, -60.0, load_config(None), pad_s=0.5, duration=5.0)
    finally:
        splice_mod.decode_pcm_s16le_mono = real
    assert (seen["start"], seen["duration"]) == (1.5, 2.0), "span plus the pad, and nothing else"
    assert runs and runs[0][0] == pytest.approx(2.0, abs=0.02)


def test_a_dropped_tighten_names_the_pause_that_was_measured():
    mark = _mark(2.0, 6.0, 500)
    converted = editorial.convert_marks([mark], [(2.5, 2.91)], silence_db=-36.5)
    assert converted.candidates == []
    assert converted.dropped[0]["reason"] == "longest pause 0.41 s < target 0.50 s (silence below -36.5 dBFS)"


def test_a_tighten_removes_the_excess_from_the_middle_of_the_run_outward():
    mark = _mark(2.0, 8.0, 500)
    [candidate] = editorial.convert_marks([mark], [(3.0, 5.0)]).candidates
    # 2 s of pause, 500 ms kept, 250 ms left on each side of the cut.
    assert (candidate["start"], candidate["end"]) == pytest.approx((3.25, 4.75))


def test_a_per_span_detector_is_asked_once_per_mark():
    asked: list = []

    def detector(mark):
        asked.append((mark["start"], mark["end"]))
        return [(mark["start"] + 0.2, mark["end"] - 0.2)]

    marks = [_mark(1.0, 4.0, 400), _mark(10.0, 12.0, 400)]
    converted = editorial.convert_marks(marks, detector)
    assert asked == [(1.0, 4.0), (10.0, 12.0)]
    assert len(converted.candidates) == 2


def test_a_mark_overlapping_an_enabled_cut_is_dropped_by_id():
    marks = [
        {"kind": "cut", "start": 5.0, "end": 6.0, "reason": "tangent", "severity": 1, "rules": []},
        {"kind": "cut", "start": 20.0, "end": 21.0, "reason": "fine", "severity": 1, "rules": []},
    ]
    converted = editorial.convert_marks(marks, [], enabled_cuts=[("manual-0003", 4.5, 5.5)])
    assert [c["start"] for c in converted.candidates] == [20.0]
    assert converted.dropped[0]["reason"] == "overlaps enabled cut manual-0003"


def test_a_tighten_overlapping_an_enabled_cut_is_dropped_before_it_is_measured():
    called = []

    def detector(mark):
        called.append(mark)
        return [(mark["start"], mark["end"])]

    converted = editorial.convert_marks([_mark(5.0, 8.0, 400)], detector,
                                        enabled_cuts=[("cut-1", 7.0, 9.0)])
    assert called == [], "an unrenderable candidate is not worth decoding audio for"
    assert converted.dropped[0]["reason"] == "overlaps enabled cut cut-1"


# --- replay of the archived EP5 editorial run --------------------------------


def _ep5_marks() -> list[dict]:
    """The archived marks, with the fields the fixture deliberately omits.

    `reason` and `rules` are the model's own words about someone's episode and
    are not in the fixture; `convert_marks` only ever copies them through, so
    replacing them with empty values changes nothing it decides.
    """
    return [{"reason": "", "rules": [], **mark}
            for mark in json.loads(FIXTURE.read_text(encoding="utf-8"))["marks"]]


def _synthetic_runs(mark: dict, speech_edge_s: float = 0.3) -> list[tuple[float, float]]:
    """The silence map a real detector would find inside a `tighten` span.

    The model marks a span it heard as "speech, long pause, speech", and the
    word snapper then pulls the boundaries onto word edges. So the pause is the
    span minus a little speech at each end -- which is exactly what the
    whole-file scan could not see, because its threshold came from the whole
    file's loudness and its minimum run length from the pause planner. No audio
    is involved: this is the shape, applied to the real spans.
    """
    start, end = float(mark["start"]) + speech_edge_s, float(mark["end"]) - speech_edge_s
    return [(start, end)] if end > start else []


def test_the_ep5_fixture_is_the_archived_run_not_a_rewrite():
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert document["provenance"]["mark_count"] == len(document["marks"]) == 137
    assert document["provenance"]["tighten_count"] == 67
    # Marks only: no reasons, no quotes, no transcript text.
    assert all(set(mark) <= {"kind", "start", "end", "severity", "target_ms"} for mark in document["marks"])


def test_the_archived_ep5_tighten_spans_are_long_enough_to_convert():
    """What this measures, exactly: geometry, not detection.

    `_synthetic_runs` *defines* the pause as the span minus 0.3 s of speech at
    each end, so `span_silence_runs` -- the detector C2 adds -- never runs
    here. The result is therefore a fact about the archived spans (66 of the 67
    are longer than their own target plus the two speech edges and the 10 ms
    frame), not evidence that the detector recovers anything; the test below
    drives the real detector over the same geometry. Pinned exactly, so a
    change to the conversion arithmetic shows up as a number rather than
    disappearing into slack.
    """
    marks = _ep5_marks()
    tighten = [mark for mark in marks if mark["kind"] == "tighten"]
    assert len(tighten) == 67

    converted = editorial.convert_marks(marks, _synthetic_runs, silence_db=-36.5)
    produced = {(c["start"], c["end"]) for c in converted.candidates if c.get("mark_kind") == "tighten"}
    recovered = sum(1 for mark in tighten if any(mark["start"] <= start and end <= mark["end"]
                                                 for start, end in produced))
    assert recovered == 66, f"{recovered}/67 tighten spans converted"
    # The one that does not is 0.36 s long: shorter than the two speech edges.
    assert min(mark["end"] - mark["start"] for mark in tighten) == pytest.approx(0.36)

    # Every mark that still fails names the pause it was judged on.
    for entry in converted.dropped:
        assert entry["reason"].startswith("longest pause "), entry


def test_the_real_span_detector_converts_the_shortest_archived_tighten_spans(tmp_path):
    """The same archived spans, decoded for real by `splice.span_silence_runs`.

    Audio is rendered with the shape the model describes -- speech, pause,
    speech -- at the archived span lengths and targets, and the detector is
    given nothing but the file and the span. The shortest spans are chosen
    because they have the least room between the pause and the target: if the
    frame size or the padding regressed, they are the marks that would fall
    out first.
    """
    tighten = [mark for mark in _ep5_marks() if mark["kind"] == "tighten"]
    workable = sorted((mark for mark in tighten
                       if (mark["end"] - mark["start"]) - 0.6 > mark["target_ms"] / 1000.0),
                      key=lambda mark: mark["end"] - mark["start"])[:12]
    assert len(workable) == 12

    blocks: list[tuple[str, float]] = []
    relocated: list[dict] = []
    cursor = 0.0
    for mark in workable:
        length = mark["end"] - mark["start"]
        blocks += [("speech", 0.3), ("silence", length - 0.6), ("speech", 0.3)]
        relocated.append({**mark, "start": cursor, "end": cursor + length})
        cursor += length
    audio = tmp_path / "ep5-spans.wav"
    _write(audio, blocks)
    config = load_config(None)

    def detect(mark: dict) -> list[tuple[float, float]]:
        return splice_mod.span_silence_runs(audio, mark["start"], mark["end"], -36.5,
                                            config, duration=cursor)

    converted = editorial.convert_marks(relocated, detect, silence_db=-36.5)

    assert converted.dropped == [], "the detector measured a pause in every one"
    assert len(converted.candidates) == 12
    for mark, candidate in zip(relocated, converted.candidates):
        pause = (mark["end"] - mark["start"]) - 0.6
        assert mark["start"] <= candidate["start"] < candidate["end"] <= mark["end"]
        # What is removed is the pause beyond the target, from the middle out.
        assert candidate["end"] - candidate["start"] == pytest.approx(
            pause - mark["target_ms"] / 1000.0, abs=0.03)
