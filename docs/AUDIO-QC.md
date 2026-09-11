# Audio QC measurement contract

`podcast_autopilot.qc.measure_qc` measures loudness, true peak, sample peak,
RMS, DC offset and long silence through FFmpeg. Analysis never changes audio.

## Select the audio being checked

`GET /api/episodes/<episode>/parts/<part>/qc?variant=edited` analyzes the saved
`<part>.edited.wav` export. A missing export returns 404, never source results.
The default `variant=source` preserves cleaned/source analysis. Responses include
`analyzed_audio` with the chosen variant, actual filename and SHA-256 fingerprint.
The endpoint holds the episode edit lock and rejects a changed file with 409.
This identifies the artifact measured; it does not prove the saved export matches
the latest draft. Browser-only preview blobs are not checked by this API.

Edited-file responses also include `render_receipt.status`: `current` when the
receipt matches current output, saved plan and cleaned source fingerprints;
`stale` with the mismatched artifact names; or `unverified` for missing/invalid
evidence. Only known project paths are read, never paths supplied by the receipt.
Audio compliance and export freshness are separate results: good-sounding old
audio is still stale. Receipts are local, unsigned evidence, not tamper-proof
certification or a check of unsaved browser changes.

## Join quality (splice engine)

`podcast_autopilot.splice.measure_joins` scores every join the render produced,
on the rendered file, in a window around the join -- never the whole export.
Per join it measures RMS over the 50 ms before and after the join, the peak
first difference within 1 ms of the join sample (a click), and speech energy in
the final 10 ms on either side. Each finding is a flag, and
`score = 1 - penalties` clamped to [0, 1]:

| flag | meaning | penalty |
|---|---|---|
| `level_jump` | the two sides differ by more than `splice.level_jump_db` (6 dB by default) | 0.45 |
| `click` | a first-difference spike at the join that the surrounding window does not have | 0.45 |
| `speech_at_boundary` | speech energy runs right up to both sides: no pause at the join | 0.2 |
| `gap_too_short` | `room_tone: off` left a pause below `splice.gap_min_ms` | 0.15 |

Scores and flags are written to the part receipt (`receipt.json`, keys `joins`
and `splice`; the receipt schema id is unchanged and both keys are additive) and
served by `GET /api/episodes/<ep>/parts/<part>/joins`. A join with any flag or a
score below 0.6 is listed as "listen" there and by
`python -m podcast_autopilot joins <episode.yaml>`; the run report adds one
`Joins: <n> spliced, mean score <x>, <n> flagged` line per part.

A score is evidence about *this* render, measured with the same thresholds that
produced the edit, not a claim about perceived quality: a 1.0 join can still be
editorially wrong, and a flagged join can be exactly what the human wanted.
Joins are also not comparable across profiles -- `splice.config_hash` in the
receipt identifies the policy the scores were measured under.

## Mutes: what a `filler-mute` row does and does not say

A muted span keeps its duration and replaces its audio with the room's own
noise floor, so it appears in the joins list (`gap_source: "mute"`, kind suffix
`-mute`) with no `output_time` and no score: there is no discontinuity to
measure. Two limits are worth knowing before reading such a row as "room tone
was substituted":

- The noise floor is measured by scanning only the **first 120 seconds** of the
  part (`splice.room_tone_level`). A part whose opening two minutes are
  continuous speech offers no quiet window, and every mute in it falls back to
  silencing the span in place -- correct in duration, but a dropout rather than
  room tone. The row's text is the same either way, so a mute in a part with no
  quiet opening should be listened to.
- `gap_ms` on a mute row is the muted duration, not room tone inserted into a
  join; nothing is inserted. The CLI joins table prints `-` there, and every
  other consumer guards on `gap_source == "room_tone"`.

A join that lands exactly on the edge of a muted span is butt-joined by the
render (a mute preserves timing, so there is nothing to crossfade into). Those
rows are rewritten to `crossfade_ms: 0`, `gap_ms: 0` and carry the rule
`abuts a muted span: rendered as a butt join`, so the receipt describes the
render rather than the policy.

## Unknown is not a pass

- Silent audio can legitimately produce `-inf` loudness and peak values. The
  parser accepts these; JSON reports use `null`, never invalid JSON infinities.
  This holds for both receipt writers -- the part receipt (`receipts.py`) and
  the episode receipt (`assemble.py`) -- which serialise with `allow_nan=False`
  so an escaping non-finite value fails the write instead of emitting a bare
  `NaN` token that `JSON.parse` rejects. Both are published atomically
  (tempfile + fsync + `os.replace`), so a failed export leaves the previous
  receipt intact rather than a truncated one. `ReceiptData.loudness.input_i`
  and `input_tp` are therefore `number | null` on the client.
- Missing statistics are unknown, not zero. Non-finite or unavailable required
  measurements prevent `compliant: true` and produce an explanatory warning.
- Standard `astats` does not report `Number of clipped samples`. Its `Peak count`
  counts peaks, not clipped samples, and must not be relabeled. Consequently
  `clipped_samples` is nullable. A separate `pcm` report counts integer PCM
  endpoint samples per channel; these indicate clipping risk, not proof of
  audible distortion. Full-scale hits prevent compliance. Previously clipped
  audio attenuated below full scale can escape this check.
- Long silence is advisory. It can be an intentional editorial decision.
- Loudness outside the existing ±2 LU target tolerance fails compliance; exactly
  ±2 LU remains within tolerance. The true-peak comparison retains its existing
  0.1 dB measurement margin. These are application policy thresholds, not a
  claim of certification to a distribution platform's specification.
- Non-finite QC settings, nonpositive minimum silence duration, and invalid
  supplied total duration are rejected before invoking audio analysis.

Reference: [FFmpeg astats documentation](https://ffmpeg.org/ffmpeg-filters.html#astats).
The testing strategy uses real silent and 440 Hz WAV fixtures alongside parser
  and HTTP tests; mocked output alone previously hid the missing clipping metric.

The PCM scan supports 8/16/24/32-bit integer WAV, reads fixed-size blocks, checks
decoded frame counts against the header, and reports rate, channels, duration,
sample peaks and DC offsets per channel. Empty/truncated files fail. Unsupported
float/compressed formats leave this scan unavailable and cannot pass the current
complete QC check. It does not replace oversampled true-peak measurement.

Run `python -m pytest tests/test_qc.py tests/test_qc_real.py tests/test_qc_limits.py tests/test_pcm_qc.py tests/test_splice.py tests/test_splice_api.py -q`
with the project environment. Current tests establish parsing/serialization,
measured tone peak accuracy and the splice engine's refinement, flags and
scores against synthetic PCM, not complete podcast quality, duration/channel
integrity, or perceptual clipping detection.
