# Fix pass — Part A editorial backend (review 2026-09-11)

Input: `ops/reports/2026-09-11-review-editorial-backend.md` (verdict `fix_first`).
Contract: `docs/SPLICE-EDITORIAL-SPEC.md` Part A. Nothing committed (per task instruction).
Suite: `805 passed in 245s` (`.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`),
reviewer baseline `794`, +11 new tests, none removed or weakened.

## Must fix

### 1. NaN/Infinity aborted the run with an unhandled 500 — fixed, three layers

- **Transport.** `json.loads(..., parse_constant=_reject_constant)` in
  `src/podcast_autopilot/ai_editorial.py:170` (used at `:194`, `:208`) and in
  `src/podcast_autopilot/ai_adapters.py:95` (used at `:113`, `:118`, `:135`, i.e. envelope, stream
  events and answer text). A `NaN` / `Infinity` / `-Infinity` literal is now "not a JSON object":
  a controlled 502, message carries the constant name only, never model bytes.
- **Validator.** `_storable()` (`ai_editorial.py:249`) normalises a rejected mark before it is
  stored: known keys only (`kind`/`reason`/`title`/`quote`/`rules` capped at 500 chars,
  `start`/`end`/`target_ms`/`severity` as numbers, non-finite → `null`). This is what actually
  keeps a run alive when the number is *not* a constant literal: `1e999` is an ordinary JSON
  number that `parse_constant` never sees and `float()` turns into `inf`. Also closes review
  finding 6 (raw dropped mark bypassed the advertised 500-char cap).
- **Handler.** `run_id = result_digest(record)` moved inside the existing `try`
  (`server/routes.py:954`), so any future `ValueError` from `serialize(..., allow_nan=False)` is a
  controlled 500 instead of escaping the handler.

Tests: `test_a_non_finite_json_constant_is_refused_at_the_transport_boundary`,
`test_a_builtin_proposers_non_finite_number_fails_closed`,
`test_a_dropped_mark_is_stored_json_safe_and_within_the_advertised_cap` (tests/test_ai_editorial.py);
`test_a_non_finite_literal_in_the_reply_is_a_502_not_an_unhandled_500`,
`test_an_overflowing_number_drops_only_that_mark_and_the_run_is_still_saved`,
`test_a_record_that_cannot_be_serialised_is_a_controlled_500` (tests/test_editorial_api.py).
The overflow test is the one that pins the module's own rule ("a run that contains one bad span is
still a useful run"): 200, one mark kept, one dropped with `start: null`, record readable back.

### 2. Quick cut suggestions wiped the editorial candidates — fixed

`_publish_editorial_candidates` replaced by two shared helpers, `_archived_suggestions`
(`routes.py:804`) and `_save_merged_suggestions` (`routes.py:817`), used by both producers:

- editorial (`routes.py:958`): `keep=lambda entry: True` — additive, as before.
- quick ai-suggest (`routes.py:677`): `keep=` origin not in `(None, "ai-suggest")` — replaces only
  its own previous output; editorial candidates survive.
- `dedupe_within_run=False` for the quick pass. Necessary: `test_ai_suggest_cuts_returns_validated_candidates`
  documents that two *overlapping* proposals from one quick run are both archived and both reported
  valid, and a blanket span-dedupe silently dropped the second.

Test: `test_quick_cut_suggestions_no_longer_delete_the_editorial_candidates` — editorial run, then
two quick runs; archive ends with 2 editorial + 1 quick, i.e. the quick pass superseded itself only.

## Should fix

### 3. Provenance misattribution — fixed per candidate

Every archived candidate now carries its own `provenance` block (stamped in
`generate_ai_suggestions` before the record is built, and in `_save_merged_suggestions` for any
candidate that arrives without one). The record-level block is unchanged in shape, so nothing
downstream breaks; it simply no longer has to speak for candidates it did not produce.
Test: `test_each_archived_candidate_carries_the_provenance_of_the_run_that_made_it` (editorial
entry keeps `style: "tight"`; the quick entry has no `style` at all).

### 4. Word-edge snapping could leave `[0, duration]` — fixed

`snap_marks(..., duration=...)` (`ai_editorial.py:435`, guard at `:451`); the call site passes
`plan.source.duration` (`routes.py:913`). A word edge outside the part is no longer a snap target,
so an end-of-part cut stays valid instead of arriving as an error row.
Test: `test_a_snap_target_past_the_part_duration_is_refused`.

### 5. Zero-length mark never got the `unsnapped` rule — fixed

`new_end` is now `new_start` (possibly `None`) for the zero-length case rather than `start`, so
"no edge in reach" reads as not moved. Every chapter mark is zero-length, so this was all of them.
Test: `test_a_zero_length_mark_with_no_edge_in_reach_is_recorded_unsnapped`.

### 6. `dropped[].mark` bypassed the 500-char cap — fixed with item 1 (`_storable`).

### 7. `tighten` used the pause detector — fixed for threshold and minimum, one scan remains

`_editorial_silence_config` (`routes.py:852`) hands `detect_silences` a copy of the config with
`pauses.noise = "<splice.silence_db>dB"` (absolute, so the second full-file `loudnorm` probe is
gone) and `pauses.min_duration = min(target_ms) + MIN_TIGHTEN_CUT_S` — exactly the shortest silent
run that can still produce a cut, so a mark asking to shorten a 0.5 s pause is no longer
impossible to satisfy. **Deviation kept and documented:** the scan is still whole-file (one ffmpeg
pass inside the edit lock), not per-span; per-span scanning would mean N ffmpeg invocations for N
marks, which is worse for the common case of several marks on one part.
Test: `test_tighten_scans_at_the_splice_silence_threshold_not_the_pause_policy`.

## Deliberately not fixed

- **`_audit_candidates` audits per candidate, not cumulatively** (review "Minor / accepted"):
  pre-existing behaviour extracted verbatim from `generate_ai_suggestions`, and `run_autopilot`
  re-audits the accumulating plan (`autopilot.py:403`, `:487`). Changing it here would change the
  quick pass's meaning too, which is outside this fix's scope.
- **409 after inference discards the run** (`routes.py`): correct as designed; the revision
  pre-check in `editor.py` covers the common case.
- **`_publish_*` OSError leaves the record in history without published candidates**: recoverable
  and reported, not silent.
- **Editorial self-supersession**: an editorial run still *adds* to its own previous candidates
  rather than replacing them. Deliberate — deleting a human's in-progress queue is the failure
  mode this whole fix exists to prevent.

## Test weakness noted by the review

`test_mark_list_is_capped_at_two_hundred` now asserts `len(parsed.marks) == 200 == editorial.MAX_MARKS`,
so lowering the constant fails the test instead of passing it.

## Changed files

- `src/podcast_autopilot/ai_editorial.py` — `:170` `_reject_constant`, `:249` `_storable`,
  `:435` `snap_marks(duration=)` + zero-length fix
- `src/podcast_autopilot/ai_adapters.py:95` — `_reject_constant`, applied at `:113`, `:118`, `:135`
- `src/podcast_autopilot/server/routes.py` — `:677`, `:804`, `:817`, `:852`, `:913`, `:919`, `:954`, `:958`
- `tests/test_ai_editorial.py` — 5 new tests, 1 tightened
- `tests/test_editorial_api.py` — 6 new tests, `proposer_command(raw=)` and `suggest_command()` fixtures
- `docs/API.md` — editorial validation/caps paragraph, shared-archive merge semantics, 502 condition,
  and the stale "nothing is written to disk" claim on `POST .../plan/ai-suggest`
- `docs/ADR-001-AI-REVIEWS.md` — non-finite refusal, normalised dropped mark, merge + per-candidate provenance

Untouched (other lane): all of `web/**`, `docs/AUDIO-EDITOR.md`, and the already-modified
`autopilot.py` / `cli.py` / `config.py` / `server/editor.py` / `server/suggestion_runs.py` /
`profiles/default.example.yaml`.
