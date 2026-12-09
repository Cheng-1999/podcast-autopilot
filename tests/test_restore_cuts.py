import wave

import numpy as np
import pytest
from scipy.io import wavfile

from podcast_autopilot.apply import apply_plan
from podcast_autopilot.audit import audit_plan, sha256_of_file
from podcast_autopilot.plan import PlanItem, ProfileInfo, SourceInfo, make_identity_keep_plan
from podcast_autopilot.server.routes import _carve_manual_cut


@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("explicit_keeps", [True, False])
def test_restoring_last_cut_preserves_every_sample(tmp_path, channels, explicit_keeps):
    sr = 16000
    t = np.arange(sr * 4) / sr
    left = (np.sin(t * 440 * 2 * np.pi) * 10000).astype(np.int16)
    samples = left if channels == 1 else np.column_stack([left, (np.sin(t * 880 * 2 * np.pi) * 5000).astype(np.int16)])
    source = tmp_path / "source.wav"
    wavfile.write(source, sr, samples)
    plan = make_identity_keep_plan(SourceInfo(path=str(source), sha256=sha256_of_file(source), duration=4, sr=sr, channels=channels), ProfileInfo(name="test", max_removed_fraction=.9), "test")
    plan.items = [PlanItem(id="cut", kind="cut", start=1, end=2, enabled=False)]
    if explicit_keeps:
        plan.items = [PlanItem(id="before", kind="keep", start=0, end=1), *plan.items,
                      PlanItem(id="after", kind="keep", start=2, end=4)]
    audit = audit_plan(plan, source)
    assert audit.ok
    if explicit_keeps:
        assert audit.total_keep_duration == 4
        assert audit.coverage_ratio == 1
    restored = apply_plan(plan, source, tmp_path / "restored")
    out_sr, actual = wavfile.read(restored)
    assert out_sr == sr
    np.testing.assert_array_equal(actual, samples)
    # Replace only a quarter-second of restored audio, preserving the rest.
    revised = plan.model_copy(deep=True)
    revised.items = sorted([*_carve_manual_cut(revised.items, 1.25, 1.5),
                            PlanItem(id="revision", kind="cut", start=1.25, end=1.5)], key=lambda item: item.start)
    revised.render.crossfade_ms = 0
    assert audit_plan(revised, source).ok
    revised_path = apply_plan(revised, source, tmp_path / "revision")
    _, revised_samples = wavfile.read(revised_path)
    np.testing.assert_array_equal(revised_samples, np.concatenate([samples[:20000], samples[24000:]]))
    cut = next(item for item in plan.items if item.kind == "cut")
    cut.enabled = True
    assert audit_plan(plan, source).ok
    edited = apply_plan(plan, source, tmp_path / "cut")
    with wave.open(str(edited), "rb") as audio:
        assert audio.getnchannels() == channels
        assert abs(audio.getnframes() / audio.getframerate() - 2.98) < .001
