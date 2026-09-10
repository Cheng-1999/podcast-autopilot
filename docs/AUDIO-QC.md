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

Run `python -m pytest tests/test_qc.py tests/test_qc_real.py tests/test_qc_limits.py tests/test_pcm_qc.py -q` with the project
environment. Current tests establish parsing/serialization and measured tone
peak accuracy, not complete podcast quality, duration/channel integrity, join
quality, or perceptual clipping detection.
