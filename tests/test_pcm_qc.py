import wave

import pytest

from podcast_autopilot.pcm_qc import inspect_pcm


def write_pcm(path, width, samples):
    raw = b"".join((value + 128).to_bytes(1, "little") if width == 1 else value.to_bytes(width, "little", signed=True) for frame in samples for value in frame)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(width)
        output.setframerate(48000)
        output.writeframes(raw)


@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_endpoint_counts_are_channel_specific_and_block_independent(tmp_path, width):
    path = tmp_path / "stereo.wav"
    scale = 2 ** (width * 8 - 1)
    write_pcm(path, width, [(0, 0), (-scale, 0), (scale - 1, scale - 1), (0, 0)])
    one = inspect_pcm(path, block_frames=1)
    assert one == inspect_pcm(path, block_frames=3)
    assert one["full_scale_samples"] == 3
    assert [row["full_scale_samples"] for row in one["per_channel"]] == [2, 1]
    assert one["frames"] == 4
    assert one["channels"] == 2


def test_truncated_data_rejected(tmp_path):
    path = tmp_path / "truncated.wav"
    write_pcm(path, 2, [(0, 0)] * 10)
    path.write_bytes(path.read_bytes()[:-4])
    with pytest.raises(ValueError, match="truncated"):
        inspect_pcm(path)


def test_empty_file_rejected(tmp_path):
    path = tmp_path / "empty.wav"
    write_pcm(path, 2, [])
    with pytest.raises(ValueError, match="no frames"):
        inspect_pcm(path)
