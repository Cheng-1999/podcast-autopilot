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

## Which target the numbers are compared against

A profile names a delivery target once, as `loudness.preset`
(`podcast` -16/-1.5, `spotify` -14/-1, `apple` -16/-1, `youtube` -14/-1,
`ebu` -23/-1, `custom`), and every consumer reads the same resolved pair:
`clean` (`voice_chain`), `assemble`, `plan.render`, and the QC endpoint's
default `target_loudness_lufs` / `max_true_peak_dbtp`. An explicit
`loudness_target_i` / `loudness_target_tp` in the profile overrides the preset.

One profile key splits that pair deliberately: `voice_chain.loudness_target_i`
/ `_tp` points the *part* chain somewhere other than the episode master. When
it is set, everything part-level follows it -- `clean`, `plan.render`, the QC
endpoint and the loudness meter, via `config.part_loudness_targets` -- while
`assemble` keeps the top-level pair for the episode. Leave it unset (the usual
case) and there is exactly one pair for everything.

Two rules apply to that pair, both in `config.resolve_loudness_targets`:

- **EBU R128 s1 true peak.** An integrated target above -23 LUFS may not peak
  above -1 dBTP; one at or below -24 LUFS not above -2 dBTP. The rule only ever
  *tightens*: it clamps a preset's ceiling down, and an explicit ceiling looser
  than the rule is refused when the profile loads, with a message naming the
  rule. It never loosens a stricter value a human wrote.
- **Dual-mono compensation** (`loudness.dual_mono_compensation`, **default
  false**, opt-in). `ebur128` measures a mono file as if it were dual-mono,
  which reads ~3 LU louder than the same programme in stereo. Opt in and a
  *mono* output's effective integrated target is lowered by 3 LU (-16 -> -19)
  for `clean` and `assemble` -- the Auphonic convention -- and the QC endpoint
  reports the compensated number with `dual_mono_compensated: true`. It is off
  by default because the platforms measure the delivered file itself and a mono
  file is measured as mono, so most episodes need no correction; leaving it on
  by default would re-target every existing -16 LUFS export to -19 and call it
  non-compliant with nothing having changed. Stereo output is never
  compensated; passing `target_loudness_lufs` explicitly switches compensation
  off, because the caller has already named the number it wants.

The receipts record what was used, not just the result: `clean` and `assemble`
both write `loudness.preset`, `loudness.target_i`, `loudness.target_i_effective`
and `loudness.dual_mono_compensated` (`false` unless the profile opted in). A
measured -19 LUFS mono part is on target or 3 LU quiet depending entirely on
that flag, and no number in the file can tell those apart on its own.

## Loudness over time

`GET /api/episodes/<ep>/parts/<part>/loudness?variant=source|edited` runs
`ffmpeg -af ebur128=peak=true` once and parses its 100 ms frame lines
(`loudness.parse_ebur128`) into at most 2,000 points: momentary (400 ms),
short-term (3 s), the running integrated value and the frame's true peak, plus
the final integrated / LRA / true peak from the summary block. Downsampling
keeps each bucket's **loudest** sample for the momentary, short-term and peak
series -- a meter that averaged its buckets would hide the overshoot it is read
for -- and the last sample of the cumulative integrated value.

Each point is `{t, m, s, i, tp}` and the summary is `integrated` / `lra` /
`true_peak`; `target_i` and `target_tp` on the response are the profile's
delivery targets (compensated), not the filter's own -23 LUFS reference.

The series is cached beside the part as `loudness-<variant>.json`, keyed by the
sha256 of the file it measured, so it is invalidated by a re-render and by
nothing else. `-120.7` is the filter's floor ("not measured yet"), not a level.
The integrated value agrees with `ffmpeg.measure_loudness`'s `input_i` to within
measurement noise; what the series adds is *where* in the part the loudness went,
which is evidence about this render, not a compliance verdict.

## Before the render: the autopilot's splice-quality guard

`autopilot.join_guard` (default true) applies the same splice analysis
*before* anything is enabled: a candidate that cleared the tiering rules is
demoted from `auto` to `review` when its predicted join is a cut inside a
phrase (no silence on either side), a span clamped to a neighbouring cut, a
non-filler cut with no gap at all, or a filler needing more room tone than
`splice.gap_max_ms` allows. The evidence is what the analysis can see before a
render -- never a score, which only exists after one. The guard only demotes;
it cannot enable anything, and it never touches an edit a human enabled. The
decision records the prediction (`join.refined`, `gap_ms`, `gap_source`,
`crossfade_ms`, `predicted_flags`) so the queue can show it.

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

Run `python -m pytest tests/test_qc.py tests/test_qc_real.py tests/test_qc_limits.py tests/test_pcm_qc.py tests/test_splice.py tests/test_splice_api.py tests/test_loudness_presets.py tests/test_loudness_meter.py tests/test_splice_performance.py -q`
with the project environment. Current tests establish parsing/serialization,
measured tone peak accuracy and the splice engine's refinement, flags and
scores against synthetic PCM, not complete podcast quality, duration/channel
integrity, or perceptual clipping detection.
