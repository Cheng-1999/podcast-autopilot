# Adversarial review — Part C backend (C1–C5), uncommitted working tree

Reviewer: fresh-context claude session. Date: 2026-09-12.
Target: working tree vs HEAD `f986fa8`. Contract: `docs/PART-C-SPEC.md`.
Implementer report read but not trusted: `ops/reports/2026-09-12-part-c-backend.md`.
Read-only review: no repo file was modified except this report.

Verdict: **fix_first** — two high-severity defects in the export job, both
reproduced, both outside the new tests' coverage. Everything else is sound.

Test state I observed myself:
`.\.venv\Scripts\python.exe -m pytest -q tests/` → **874 passed in 244 s**
(baseline in the spec was 827; the five new files add 47).

---

## Findings

### H1 — Cancelling an export deletes the *previous good* export and orphans the partial (high)

`src/podcast_autopilot/server/jobs.py:806-807`

```python
except BaseException:
    if job.cancel_requested:
        Path(part_dir / f"{job.part_id}.edited.wav").unlink(missing_ok=True)
    raise
```

`render_part_export` does not write to `<part>.edited.wav`. `apply_plan_with_joins`
renders to `<out_dir>/<stem>/<stem>.edited.wav` where `stem = Path("voice.clean.wav").stem`
= `"voice.clean"`, i.e. `parts/voice/voice.clean/voice.clean.edited.wav`, and only
`shutil.move`s it onto `voice.edited.wav` *after* a successful render
(`src/podcast_autopilot/run.py:663-673`). So a cancel:

- deletes `voice.edited.wav`, which is the **last successful export**, still
  described by a `receipt.json` that now points at a missing file (QC flips to
  "export missing"), and
- leaves the actual partial at `parts/voice/voice.clean/voice.clean.edited.wav`,
  plus its directory, forever.

Fix: delete the render's real temporary output — have `render_part_export` accept
an `out_path` (or return the nested path) and unlink *that* on cancel; never unlink
`<part>.edited.wav`, which the job did not write.

Repro (scratchpad script, no repo writes):

```
python repro_export_cancel.py <tmp>
# previous good export still there: False
# leftovers: ['plan.json', 'voice.clean.wav', 'voice.clean\\voice.clean.edited.wav']
```
(script: stage a `voice.edited.wav` with known bytes, set `job.cancel_requested`,
patch `apply.run_ffmpeg` to write a partial then raise `FFmpegCancelled`, call
`jobs._run_render(job, tmp)`.)

### H2 — An editor save during an export makes `stage_cache` claim the *new* plan (high)

`src/podcast_autopilot/server/jobs.py:826-831`

```python
cache = run_mod._load_cache(cache_path)
run_mod._record(cache, "apply", run_mod._hash_files(plan_path, clean_wav), ...)
```

The key is hashed from `plan.json` **as it stands when the render finishes**, not
from the revision the render actually used (`job.revision`, checked in
`_render_candidate`). C1 deliberately lets the human keep editing for the several
minutes a 66-minute export takes, so the window is the whole render. Save a new
plan mid-export and the cache entry says "the apply stage already produced plan B",
while `<part>.edited.wav` and `receipt.json` are plan A. The next `run` reports
`apply: cached` and ships the stale render — the exact failure the cache exists to
avoid. `_cache_hit` only checks that the outputs *exist*, it never reads the receipt.

Fix: one line — skip (or re-hash from `job.revision`) when
`_plan_revision(plan_path) != job.revision`.

Repro (scratchpad, confirmed):

```
python repro_stale_cache.py <tmp>
# plan changed during render: True
# next run sees apply as cached: True
# but the receipt (and the WAV) are for plan: OLD
```

### M1 — `corpus export` copies transcript words into the corpus (medium)

`src/podcast_autopilot/eval_benchmark.py:489` — `label=str(decision.get("reason",""))[:200]`.

C4 says "no audio or transcript text is copied", and `build_case`'s docstring
repeats it. But a filler decision's reason is built as
`f"filler:{c['word']} p={...}"` (`transcribe.py:546`) and an editorial/AI decision's
reason is the model's prose about the episode's content. Both land verbatim in
`benchmarks/corpus/real/*.json`, which is the file a human is being encouraged to
commit. `gold_cuts` are clean (label = item id); only the candidate labels leak.

Fix: keep the reason's *prefix before the first `:`/quote* (`filler`, `repeat:0.91`)
or drop `label` from candidates entirely — `kind`/`tier`/`confidence` already carry
everything `tier_report` scores.

### M2 — The EP5 "45 of 67" acceptance number is satisfied by the fixture, not by the detector (medium)

`tests/test_tighten_recovery.py:158-192`

`_synthetic_runs` *defines* the pause as `span minus 0.3 s at each end` and
`convert_marks` is handed that callable, so `splice.span_silence_runs` — the code
C2 actually adds — is never executed by this test. I computed what the map yields
against the real spans: **66 of 67** marks convert, so the `>= 45` bound has 21
marks of slack and cannot fail for any change to the real detector; it only asserts
that most archived tighten spans are longer than `target + 0.6 s + 10 ms`.

The fixture's provenance is documented properly (`provenance.description` names the
archived run file, the run id, style and date, and the marks carry only
kind/start/end/severity/target_ms — verified: `set(mark) <= {...}` holds for all 137).
So the *fixture* is honest; the *claim built on it* is not evidence of recovery.

Fix: either render a WAV from the synthetic silence map and drive the real
`span_silence_runs` over it, or restate the assertion as what it measures ("the
archived spans are long enough to convert"), and stop citing 45/67 as a detector
result. Not a code defect; do not let it gate the commit, but do not repeat the
number in the changelog either.

### L1 — A mute abutting a join silently drops that join's crossfade / room tone (low)

`src/podcast_autopilot/apply.py:166` (`_join_plan` returns all-zero when either side
is a mute) and `apply.py:265` (`_apply_mutes` copies `crossfade_s`/`gap_s`/
`room_tone_start` onto the first piece *only when that piece is not itself a mute*).

If a muted span starts exactly at a refined cut boundary, the render butt-joins
there while the `Join` row — and therefore `receipt.json`, the QC Joins list and the
`X-Splice-*` headers — still advertise `crossfade_ms: 25` and a room-tone gap.
`output_time` stays correct (the arithmetic is shared), so only the description
lies. Requires exact abutment after refinement, so it is rare.

Fix: when the first piece is a mute, either keep the join geometry on it (a
crossfade into room tone is harmless) or clear `crossfade_ms`/`gap_ms` on the
corresponding `Join` so the report matches the render.

### L2 — Mute rows report `gap_ms` = the whole muted duration (low)

`src/podcast_autopilot/splice.py:740`. A mute row carries `gap_ms: 400.0` with
`gap_source: "mute"`. Every splice consumer guards on `gap_source == "room_tone"`
(`apply.py`, `editor.py:728`) **except the CLI joins table**, `cli.py:822`, which
prints `gap_ms` unconditionally — so `pa joins` shows a 400 ms inserted gap for a
span where nothing was inserted. Fix: print `-` when `gap_source == "mute"`.

### L3 — A cancel that arrives after ffmpeg exits is ignored; the job reports `done` (low)

`src/podcast_autopilot/server/jobs.py:811`. `should_cancel` is only polled inside
`run_ffmpeg_with_progress`; `analyze_joins` and `measure_joins` (a full decode pass
each on a 66-minute part) are not cancellable, and once `job.result` is set the
terminal state is `done` even though `cancel_requested` is true. The browser sees a
cancel it asked for turn into a finished render. Fix: check `job.cancel_requested`
once more before assigning `job.result`.

### L4 — A save in the submit→thread window fails a *preview* that does not depend on the saved plan (low)

`jobs.py:_render_candidate` refuses when `_plan_revision(plan_path) != job.revision`,
for `preview` as well as `export`. A preview renders `job.items` (the draft); the
saved plan only supplies `source`/`profile`/`render` defaults. A `PUT /editor` that
lands in the milliseconds between the 202 and the thread's first read therefore
fails the preview with "The plan changed in another session" — the one thing C1
promises will not happen. Fix: for `mode == "preview"` warn rather than refuse, or
snapshot the plan inside the endpoint (which already holds the edit lock) and hand
it to the job.

### L5 — Room tone is only looked for in the first 120 s (low)

`splice.py:309/334` — `room_tone_level`/`room_tone_window` scan `scan_seconds=120`.
A part whose opening two minutes are continuous speech silently falls back to
`volume=0` for every mute in the whole 66 minutes, which is the dropout the feature
exists to avoid. No test distinguishes the two branches on a long file. Low because
the fallback is safe, but worth a note in `docs/AUDIO-QC.md`.

### L6 — `coverage_ratio` under-counts a muted `cut` (low)

`audit.py:225-245`. A muted `cut` is excluded from `total_cut` (correct) but the
editor carves the enclosing `keep` around it, so its duration is in neither
`total_keep` nor `total_cut` and `coverage_ratio` drops as if the audio were gone.
Cosmetic; `apply` restores the span correctly (`apply.py:449`).

---

## Areas checked and found correct (with the method)

- **`_episode_busy_locked` exceptions are exactly the spec's.** Grepped every
  caller: `submit` (run) at `jobs.py:369`, `submit_clips` at `:393` and the delete
  reservation at `:508` all use the default `include_render=True`, so a render still
  blocks run/clips/delete and vice versa; only `edit_episode` (`:493`) passes
  `include_render=False`. `submit_render` additionally refuses any non-render active
  job on the episode and any render on the same part (`RenderBusyError` carries the
  running job id → 409 body contains it).
- **Preview never touches the export surface.** `apply_plan_with_joins(out_path=...)`
  is the only write; asserted end-to-end by
  `test_async_preview_returns_a_job_and_a_playable_result` (no `edited.wav`, no
  `receipt.json`, plan unchanged).
- **Retention deletes only its own directory.** `_prune_previews` globs
  `previews/*.wav`, skips symlinks, sorts by `st_mtime_ns` and swallows `OSError`
  on a locked file.
- **Media path safety.** Preview URLs go through the unchanged `resolve_media_path`:
  `_is_safe_segment` on the episode id, `".." in parts` rejected, and a post-`resolve`
  `is_relative_to` check that also defeats a symlink under `previews/`. Range
  verified live (206 + `Content-Range`).
- **Export cache key matches the pipeline's.** `run_part` uses
  `_hash_files(plan_path, clean_wav)` + `_profile_sha256` + `STAGE_VERSIONS["apply"]`
  (`run.py:604`); `_record_export_cache` writes through the same three helpers, so
  the key cannot drift. (The *timing* of the hash is H2.)
- **Cancel really kills ffmpeg.** `kill_process_tree` uses `taskkill /T /F` on
  Windows and `killpg` on POSIX, and `start_new_session=True` is set only when a
  cancel is possible, so the interpreter's own group is never signalled.
- **Mute duration and level.** Rendered an export with a mute myself: 6 s source,
  one 1 s cut, one 0.4 s mute → 4.975 s out, which is `5.0 − 25 ms` of pre-existing
  crossfade; the mute contributed exactly 0. Receipt carries the `filler-mute` row
  with `gap_source: "mute"`, `output_time: null`, and `measure_joins` skips it.
- **Mute is excluded everywhere it must be**: `_requested_spans` (no join),
  `refine_segments` (apply filters `gap_source != "mute"` before refining),
  `total_cut`, the `NESTED_PROPOSAL_KINDS` coverage subtraction, the cut complement,
  filler/repeat carving, and the cut list's `_kept_spans`.
- **Protect still refuses a mute** (`test_a_mute_over_protected_audio_is_still_refused`),
  and `mode` is rejected on non-removable kinds and for unknown values.
- **Byte-identity**: `mode` is stripped at its default in `plan_document`, so an
  older `plan.json` round-trips and no revision/cache key changes.
- **C2 tighten math**: `tighten_cuts` keeps `target/2` on each side of the run's
  middle (`ai_editorial.py:535-536`); the threshold handed to `span_silence_runs`
  is the same resolved `splice.silence_threshold` value the splice engine uses, and
  the detector is the same 10 ms `_frame_db` frames — so per-span detection and the
  splice engine cannot disagree. Structure spans are clamped with a `clamped` rule;
  marks are still dropped when out of bounds. Overlap drop happens *before* the
  span is decoded (asserted).
- **C5 timecode**: `seconds_to_timecode` truncates; 100.5 s → `00:01:40:12` at 25 fps,
  and record timecode is cumulative over kept segments (asserted contiguous).
  Mutes ride as `M2` comments and never split an event.
- **C4 tiering**: `tier_report` scores `auto` and `auto+review` subsets against the
  *full* gold set (so recall is honest), `_tier_summary` pools rather than averages
  across cases, and `false_positive_ids` are real plan-item ids because
  `candidate_items()` now preserves `item_id`.

## Three tests spot-checked for validity

1. `tests/test_render_jobs.py::test_export_marks_the_apply_stage_cached_for_the_next_run`
   — **valid**. Drives the real endpoint, then calls `run_part(dry_run=True)` and
   asserts the `apply` stage is `cached`; deleting `_record_export_cache` makes it
   fail at `cache["apply"]`. Incomplete in one direction: it never changes the plan
   between export and run, which is precisely H2.
2. `tests/test_mute_mode.py::test_a_mute_substitutes_the_room_tone_it_measured`
   — **valid and discriminating**. Builds a file with a real noise floor, asserts the
   muted region is within 6 dB of the room-tone stretch it was copied from. The
   `volume=0` fallback yields ≈ −400 dBFS, so this test can only pass through the
   `aloop` branch. It is the only test that proves the branch exists.
3. `tests/test_tighten_recovery.py::test_replaying_ep5_recovers_most_of_the_dropped_tighten_marks`
   — **weak / near-circular** (see M2): the "detector" is the test's own closed-form
   assumption, the real `span_silence_runs` is not called, and the threshold is 45
   where the construction yields 66.

Honourable mention: `test_the_editor_keeps_working_while_a_render_runs` proves the
lock is not held (PUT + GET + cutlist all 200 during a render), but it stubs
`_run_render`, so it does not prove a *real* render survives a concurrent save — and
per L4, sometimes it does not.

---

## Must fix before commit

1. **H1** `jobs.py:806-807` — unlink the render's actual nested output, never
   `<part>.edited.wav`, on a cancelled export; clean up the `<part>.clean/` directory.
2. **H2** `jobs.py:826-831` — do not record the apply cache entry unless
   `_plan_revision(plan_path) == job.revision`.
3. **M1** `eval_benchmark.py:489` — stop copying decision reasons (transcript words)
   into the exported corpus, or make the docstring and C4 tell the truth.

Recommended in the same round (cheap, all one-liners): **L2** (`cli.py:822`) and
**L3** (`jobs.py:811`). **M2** is a claim to retract, not code to change: add a test
that actually runs `span_silence_runs`, or stop reporting 45/67 as a recovery
measurement. L1, L4, L5, L6 can be logged as follow-ups.
