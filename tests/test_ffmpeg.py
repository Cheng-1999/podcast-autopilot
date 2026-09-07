from __future__ import annotations

import subprocess
from pathlib import Path
from unittest import mock

import pytest

from podcast_autopilot.config import FFmpegNotFoundError, resolve_ffmpeg_binaries
from podcast_autopilot.ffmpeg import (
    FFmpegError,
    generate_synthetic_audio,
    parse_ffmpeg_progress,
    parse_ffmpeg_progress_line,
    parse_progress_time,
    run_ffmpeg_with_progress,
    run_ffprobe_json,
)


def test_ffprobe_decodes_non_cp1252_output_without_failing() -> None:
    completed = subprocess.CompletedProcess(
        ["ffprobe"],
        0,
        stdout='{"streams": [], "format": {"tags": {"title": "\ufffd"}}}',
        stderr="",
    )
    with mock.patch("podcast_autopilot.ffmpeg.resolve_ffmpeg_binaries", return_value=(Path("ffmpeg"), Path("ffprobe"))), mock.patch(
        "podcast_autopilot.ffmpeg.subprocess.run", return_value=completed
    ) as run:
        result = run_ffprobe_json(Path("upload.wav"))

    assert result["format"]["tags"]["title"] == "\ufffd"
    assert run.call_args.kwargs["encoding"] == "utf-8"
    assert run.call_args.kwargs["errors"] == "replace"


def test_parse_ffmpeg_progress_synthetic() -> None:
    """Acceptance: unit test feeding synthetic ffmpeg -progress stdout lines into the parser.

    Asserts correct fraction extraction for out_time, out_time_ms, and progress=end.
    No real ffmpeg process needed.
    """
    duration = 10.0
    lines = [
        "frame=10\n",
        "fps=0.00\n",
        "stream_0_0_q=0.0\n",
        "bitrate= 128.0kbits/s\n",
        "total_size=12345\n",
        "out_time_us=2500000\n",
        "out_time_ms=2500000\n",
        "out_time=00:00:02.500000\n",
        "progress=continue\n",
        "out_time_ms=5000000\n",
        "out_time=00:00:05.000000\n",
        "progress=continue\n",
        "out_time_ms=7500000\n",
        "out_time=00:00:07.500000\n",
        "progress=continue\n",
        "progress=end\n",
    ]
    fractions = parse_ffmpeg_progress(lines, duration=duration)
    # Deduplicated unique fractions: 0.25, 0.50, 0.75, 1.0
    assert 0.25 in fractions
    assert 0.50 in fractions
    assert 0.75 in fractions
    assert 1.0 in fractions

    # Line-by-line checks
    assert parse_ffmpeg_progress_line("out_time=00:00:02.500000", duration) == 0.25
    assert parse_ffmpeg_progress_line("out_time_ms=5000000", duration) == 0.50
    assert parse_ffmpeg_progress_line("out_time_us=5000000", duration) == 0.50
    assert parse_ffmpeg_progress_line("total_size=60000", duration, expected_bytes=120000) == 0.50
    assert parse_ffmpeg_progress_line("progress=end", duration) == 1.0
    assert parse_ffmpeg_progress_line("progress=continue", duration) is None
    assert parse_ffmpeg_progress_line("frame=100", duration) is None
    assert parse_ffmpeg_progress_line("bitrate=128k", duration) is None
    assert parse_ffmpeg_progress_line("out_time=N/A", duration) is None
    assert parse_ffmpeg_progress_line("out_time_ms=N/A", duration) is None


def test_parse_progress_time_various_formats() -> None:
    # HH:MM:SS.micro
    assert parse_progress_time("out_time=01:02:03.500000") == pytest.approx(3723.5)
    # MM:SS
    assert parse_progress_time("out_time=05:30.25") == pytest.approx(330.25)
    # Bare seconds
    assert parse_progress_time("out_time=42.5") == pytest.approx(42.5)
    # out_time_ms microseconds
    assert parse_progress_time("out_time_ms=2000000", duration=2.0) == pytest.approx(2.0)
    assert parse_progress_time("out_time_ms=500000", duration=2.0) == pytest.approx(0.5)
    # out_time_us
    assert parse_progress_time("out_time_us=3000000") == pytest.approx(3.0)
    # Invalid / empty
    assert parse_progress_time("") is None
    assert parse_progress_time("no_equal_sign") is None
    assert parse_progress_time("other_key=123") is None


def test_parse_ffmpeg_progress_edge_cases() -> None:
    # Zero or negative duration safely returns None
    assert parse_ffmpeg_progress_line("out_time=00:00:05.000000", duration=0.0) is None
    assert parse_ffmpeg_progress_line("out_time=00:00:05.000000", duration=-5.0) is None
    # progress=end still yields 1.0 even if duration is 0
    assert parse_ffmpeg_progress_line("progress=end", duration=0.0) == 1.0

    # Negative out_time clamped to 0.0
    assert parse_ffmpeg_progress_line("out_time=-00:00:01.000000", duration=10.0) == 0.0
    # Over-duration out_time clamped to 1.0
    assert parse_ffmpeg_progress_line("out_time=00:00:15.000000", duration=10.0) == 1.0


def test_run_ffmpeg_with_progress_integration(tmp_path: Path) -> None:
    """Acceptance: integration smoke test on a short generated wav confirming
    at least one progress event with 0 < progress < 1 fires before completion.
    Skipped if ffmpeg is unavailable.
    """
    try:
        resolve_ffmpeg_binaries()
    except FFmpegNotFoundError:
        pytest.skip("ffmpeg binary not available in environment")

    wav_path = tmp_path / "smoke.wav"
    generate_synthetic_audio(wav_path, duration=10.0)
    mp3_path = tmp_path / "smoke.mp3"

    progress_events: list[float] = []

    result = run_ffmpeg_with_progress(
        ["-i", str(wav_path), "-c:a", "libmp3lame", str(mp3_path)],
        duration=10.0,
        progress=progress_events.append,
    )

    assert result.returncode == 0
    assert mp3_path.is_file()
    assert mp3_path.stat().st_size > 0
    assert len(progress_events) >= 2, f"Expected at least 2 progress events, got {progress_events}"
    assert any(0.0 < p < 1.0 for p in progress_events), f"Expected at least one 0 < progress < 1 in {progress_events}"
    assert progress_events[-1] == 1.0


def test_run_ffmpeg_with_progress_failure_raises(tmp_path: Path) -> None:
    try:
        resolve_ffmpeg_binaries()
    except FFmpegNotFoundError:
        pytest.skip("ffmpeg binary not available in environment")

    wav_path = tmp_path / "fail.wav"
    generate_synthetic_audio(wav_path, duration=2.0)
    out_path = tmp_path / "fail.mp3"

    progress_events: list[float] = []
    with pytest.raises(FFmpegError) as exc_info:
        run_ffmpeg_with_progress(
            ["-i", str(wav_path), "-c:a", "non_existent_encoder_xyz", str(out_path)],
            duration=2.0,
            progress=progress_events.append,
        )

    assert "ffmpeg failed:" in str(exc_info.value)
    # Must NOT emit progress 1.0 on failure
    assert 1.0 not in progress_events


def test_run_ffmpeg_with_progress_kills_process_on_callback_exception() -> None:
    """Finding 1: When progress() callback raises, proc must be killed, stdout drained, wait() called, and error raised."""
    mock_proc = mock.MagicMock()
    mock_proc.stdout = iter(["out_time=00:00:02.500000\n", "out_time=00:00:05.000000\n"])
    mock_proc.stderr = iter([])
    mock_proc.returncode = -9

    def boom(_frac: float) -> None:
        raise ValueError("callback failure inside stdout loop")

    with mock.patch("podcast_autopilot.ffmpeg.resolve_ffmpeg_binaries", return_value=(Path("ffmpeg"), Path("ffprobe"))), \
         mock.patch("podcast_autopilot.ffmpeg.subprocess.Popen", return_value=mock_proc):
        with pytest.raises(ValueError, match="callback failure inside stdout loop"):
            run_ffmpeg_with_progress(["-i", "dummy.wav"], duration=10.0, progress=boom)

    mock_proc.kill.assert_called_once()
    mock_proc.wait.assert_called()


def test_run_ffmpeg_with_progress_real_process_cleanup_on_exception(tmp_path: Path) -> None:
    """Finding 1: Real ffmpeg process is cleanly killed on callback exception and does not hold temp files open."""
    try:
        resolve_ffmpeg_binaries()
    except FFmpegNotFoundError:
        pytest.skip("ffmpeg binary not available in environment")

    wav_path = tmp_path / "cleanup.wav"
    generate_synthetic_audio(wav_path, duration=10.0)
    out_path = tmp_path / "cleanup.mp3"

    def exploding_progress(_frac: float) -> None:
        raise RuntimeError("aborting mid-encode")

    with pytest.raises(RuntimeError, match="aborting mid-encode"):
        run_ffmpeg_with_progress(
            ["-i", str(wav_path), "-c:a", "libmp3lame", str(out_path)],
            duration=10.0,
            progress=exploding_progress,
        )

    # Output file must not be locked by a lingering ffmpeg process
    if out_path.exists():
        out_path.unlink()


def test_run_ffmpeg_with_progress_throttles_rapid_updates() -> None:
    """Finding 3: Rapid progress updates are throttled to prevent flooding Job._events / SSE waiters."""
    # 50 lines with 0.02 (2%) steps within a fraction of a millisecond
    lines = [f"out_time={s:.2f}\n" for s in [i * 0.2 for i in range(1, 51)]]  # 0.2s to 10.0s (duration=10.0)
    mock_proc = mock.MagicMock()
    mock_proc.stdout = iter(lines)
    mock_proc.stderr = iter([])
    mock_proc.returncode = 0

    emitted: list[float] = []

    with mock.patch("podcast_autopilot.ffmpeg.resolve_ffmpeg_binaries", return_value=(Path("ffmpeg"), Path("ffprobe"))), \
         mock.patch("podcast_autopilot.ffmpeg.subprocess.Popen", return_value=mock_proc):
        run_ffmpeg_with_progress(
            ["-i", "dummy.wav"],
            duration=10.0,
            progress=emitted.append,
            min_interval=1.0,
            min_delta=0.05,
        )

    # Without throttling, all 50 would emit. With min_delta=0.05, only ~20 delta steps emit.
    assert len(emitted) <= 22, f"Expected throttled count <= 22, got {len(emitted)}: {emitted}"
    assert emitted[-1] == 1.0
    for a, b in zip(emitted[:-1], emitted[1:-1]):
        assert b - a >= 0.049, f"Delta {b - a} smaller than min_delta between {a} and {b}"

