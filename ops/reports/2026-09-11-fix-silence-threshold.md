# Fix: `splice.silence_db` follows programme loudness (2026-09-11)

Branch `feat/dashboard`, base `00c14a2`. No commit, no stash, no checkout.

## What changed

| File | Lines | Change |
|---|---|---|
| `src/podcast_autopilot/config.py` | 51-78, 146-167, 342-368 | `relative_level_offset` / `absolute_level_db` (one grammar for `pauses.noise` and `splice.silence_db`); `SpliceConfig.silence_db: float \| str = "-20LU"`; `_splice_silence_db` validation |
| `src/podcast_autopilot/splice.py` | 146-228, 452-457, 535-537, 880-900 | `integrated_loudness` (cached per path+size+mtime), `resolve_silence_db`, `silence_threshold`; `analyze_joins` resolves once and runs every helper on the absolute value; fallback note appended to every join's `rules`; `measure_joins(..., silence_db=)` |
| `src/podcast_autopilot/apply.py` | 348-355, 383 | Threshold resolved once for the source and handed to `measure_joins` |
| `src/podcast_autopilot/ai_editorial.py` | 524-530, 545-560, 583 | `convert_marks(..., silence_db=)`; dropped reason names the threshold |
| `src/podcast_autopilot/server/routes.py` | 40, 853-874, 919-928 | `_editorial_silence_config` takes the resolved dBFS value instead of re-deriving it; editorial pass resolves once and passes it to `convert_marks` |
| `src/podcast_autopilot/pauses.py` | 10, 15-17, 24-42, 52, 122 | `resolve_noise_threshold` delegates to the shared parser (no behaviour change) |
| `profiles/default.example.yaml`, `docs/SPLICE-EDITORIAL-SPEC.md`, `docs/API.md` | splice block / Part B config / editorial section | Documented the relative form, the default and the calibration |
| `tests/test_splice.py` | 63-73, +163 lines at EOF | Fixtures pin `silence_db=-45.0` explicitly; 22 new tests |

The breath band follows automatically: `analyze_joins` replaces `cfg.silence_db` with the
resolved dBFS value before any helper runs, so `classes()` still uses
`silence_db .. silence_db + 18 dB`.

## Deviation from the brief: the default is `-20LU`, not `-30LU`

The brief asked for `"-30LU"`. **Measured, `-30LU` is worse than the fixed -45 dBFS it
replaces** and would have shipped a regression: EP5's clean part is -16.5 LUFS, so
`-30LU` resolves to **-46.5 dBFS**, i.e. *stricter* than the -45 dBFS that already failed.
The brief's own acceptance test ("the default relative threshold finds a pause that a
fixed -45 cannot") is unsatisfiable at any offset below -29 LU on a -16 LUFS file.

Threshold sweep on the real EP5 (66 min, -16.5 LUFS, 14 enabled join items, 67 tighten marks):

| `silence_db` | dBFS | join sides with no usable silence | tighten marks dropped | boundary extension |
|---|---|---|---|---|
| `-45dB` (old) | -45.00 | 10/28 | 60/67 | 1.391 s |
| `-30LU` (briefed) | -46.50 | 10/28 | **64/67** | — |
| `-25LU` | -41.50 | 9/28 | 51/67 | 1.898 s |
| **`-20LU` (shipped)** | **-36.50** | **4/28** | **36/67** | 2.275 s |
| `-15LU` | -31.50 | 1/28 | 28/67 | 3.934 s |

`-20LU` was chosen as the last value before the cost side moves: at `-15LU` the total
boundary extension nearly doubles and word-guard hits go 4 → 7, i.e. refinement starts
pressing against kept speech. At `-20LU` the speech floor (`threshold + 18` = -18.5 dBFS)
still sits above the fixture's median frame level, so real speech is not reclassified as
breath. No breath was removed on EP5 at any threshold tested.

## EP5 read-only verification (no file written)

`splice.analyze_joins(plan, EP5.clean.wav, transcript, config)`, 14 joins:

| | before (`-45dB`) | after (`-20LU` → -36.50 dBFS) |
|---|---|---|
| `"no silence within the window"` sides | **10/28** (10/14 joins) | **4/28** (4/14 joins) |
| joins whose boundaries moved | 11/14 | 11/14 |
| total boundary extension | 1.391 s | 2.275 s |
| gap source none / natural / room_tone | 2 / 7 / 5 | 2 / 11 / 1 |

Editorial `tighten` conversion on the same file, replaying the archived 137-mark run
through the real `silencedetect` path: **60/67 → 36/67 dropped**, 7 → 34 candidates,
0.6 s → 6.6 s of proposed tightening. Dropped reasons now read
`no silence below -36.5 dBFS longer than 500 ms inside the span`.

## Tests

`".\.venv\Scripts\python.exe" -m pytest -q -p no:cacheprovider` → **827 passed** (was 805).

New in `tests/test_splice.py`:
- `test_the_silence_threshold_resolves_relative_and_absolute_forms` (7 cases: LU, dB, bare
  string, int, float, no-loudness-needed)
- `test_an_unmeasurable_loudness_falls_back_to_the_absolute_threshold` (3 cases)
- `test_a_fallback_threshold_is_recorded_on_every_join`
- `test_a_malformed_or_positive_silence_threshold_is_refused` (8 cases)
- `test_a_valid_silence_threshold_keeps_its_form`
- `test_the_default_relative_threshold_finds_a_pause_a_fixed_forty_five_cannot` — synthetic
  cleaned part (speech ~-15 dBFS over a -40 dBFS room floor): default finds the pause and
  refines both boundaries, fixed -45 reports "no silence" on both sides
- `test_the_tighten_conversion_uses_the_same_resolved_threshold` — same fixture through the
  real ffmpeg detector: a candidate at the default, zero plus the threshold-naming drop
  reason at -45

`tests/test_splice.py::config_with` now pins `silence_db=-45.0` so the existing rule
fixtures keep testing refinement rather than a loudnorm measurement of themselves; the
three `measure_joins(..., AppConfig())` calls use it too.

## Left over

- `README.md` line 180 still documents `silence_db: -45`. Not touched: another agent owns
  README/CHANGELOG/ROADMAP this session. It needs `silence_db: "-20LU"`.
- `docs/PRO-EDITOR-ROADMAP.md` line 126 describes the tighten scan as fixed to
  `splice.silence_db`; still true, but the note that it is now resolved relative to loudness
  belongs there. Same ownership reason.
- Receipts written before this change carry a `splice.config_hash` computed over
  `silence_db: -45.0`; the hash changes for every part re-rendered with the new default.
  Expected, no migration written.
- A re-run of the real editorial pass on EP5 was **not** performed (it costs an inference
  call). The 60 → 36 figure replays the archived marks through the new conversion, which is
  the same code path minus the proposer.
