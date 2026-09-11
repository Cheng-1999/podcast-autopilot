# Splice backend — fixes for the adversarial review (Part B)

Input: `ops\reports\2026-09-11-review-splice-backend.md`. Repo `C:\Users\a8878\OneDrive\桌面\podcast-autopilot`,
branch `feat/dashboard`, working tree only — **no git commit/stash/checkout was run** (task constraint).

Tests: **712 passed / 1 failed before → 722 passed / 1 failed after**
(`.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`).
The one failure is the other lane's pre-existing `tests/test_ai_suggest.py::test_boolean_timestamps_are_not_seconds`
(`module 'podcast_autopilot.ai_suggest' has no attribute '_execute'`), unchanged and untouched.

## Must fix

### F1 — room tone longer than 300 ms spliced real speech into the join

- `src/podcast_autopilot/splice.py:206` — `_room_tone_candidate(window, length=ROOM_TONE_S)`: the quiet
  window is measured at whatever length is asked for, not a fixed 300 ms.
- `splice.py:474` — `tone_s = max(ROOM_TONE_S, longest gap target in this plan)`; every candidate in the
  per-join loop (`:485`, `:489`) is measured at `tone_s`, so the window is quiet for the whole `atrim`
  that `apply.py:221` / `server/editor.py:546` copy out.
- `splice.py:495` — a candidate above `cfg.silence_db` is refused outright. Without this the "quietest
  400 ms" of a part whose only pause is 350 ms is still speech; refusing yields `gap_source: none` and the
  existing "no room tone found" rule instead of injecting speech.
- `splice.py:516` — explicit `room_tone_start + gap <= duration` guard before the start is recorded.
- `splice.py:226` — `room_tone_window(..., length=...)` takes the same parameter (default unchanged).

Tests: `tests/test_splice.py::test_room_tone_longer_than_three_hundred_ms_is_quiet_for_its_whole_length`
(the layout puts a 350 ms room run *before* a 600 ms one, so a fixed-length measurement picks the short one;
the test reads the source PCM over `[room_tone_start, +gap_ms]` and asserts nothing above the room carrier)
and `::test_a_room_window_shorter_than_the_gap_is_not_used_as_room_tone`.
Mutation check: reverting `_room_tone_candidate` to the fixed span fails both.

### F2 — `only_ids` refined against a budget the export does not have

- `splice.py:478-521` — the per-join loop no longer skips unwanted ids. The whole plan is analysed (budget
  spent join by join in plan order, room tone scanned from every join's windows) and the result is filtered
  at `:522`. `only_ids` now means "report these", not "analyse only these".
- Cost, stated plainly: `POST .../editor/splice-preview` now decodes every join's window instead of one.
  `POST .../editor/preview` already paid that (it runs the full `analyze_joins`), and the alternative —
  pre-spending earlier joins' budget — still needs their decodes, so there is no cheaper equal answer.
  F7's ~2 ffmpeg spawns per join is unchanged and still open.

Tests: `tests/test_splice.py::test_only_ids_refines_exactly_as_the_full_plan_does` (asserts
`only_b[0].to_dict() == full[1].to_dict()`, plus that the budget really binds),
`::test_only_ids_sees_the_same_room_tone_as_the_full_plan`, and
`tests/test_splice_api.py::test_splice_preview_of_a_later_cut_respects_the_budget_the_earlier_cut_spent`
(HTTP level: `X-Splice-Refined-*` headers vs `POST .../editor/joins`).
Mutation check: restoring the `continue` fails all three.

### F3 — colliding refinements erased a segment and left a join unmeasured

Chosen fix: prevent the collision during analysis rather than patch it up afterwards, so the gap, the
crossfade decision and the budget spend stay consistent with the boundaries that are actually rendered.

- `splice.py:43` — `MIN_KEEP_FRAGMENT_S = 0.020`.
- `splice.py:386` — `_neighbour_limits(requests)`: neighbouring joins split the keep fragment between their
  *approved* spans at its midpoint, each stopping `MIN_KEEP_FRAGMENT_S / 2` short. A fragment shorter than
  20 ms is left entirely alone, so the limit can never pull a boundary inside the approved span
  (`floor = min(start, midpoint + h)` and `ceiling = max(end, midpoint - h)` guarantee both
  `ceiling_i <= floor_{i+1}` and `refined ⊇ requested`).
- `splice.py:500`, `:619` — the limits enter `_refine_one` as `floor`/`ceiling` and fold into
  `low_allowed`/`high_allowed`, which already gate the snap, the gap trim and the zero-crossing search.
- `splice.py:626` — new rule strings "start/end extension limited by the previous/next cut".

Test: `tests/test_splice.py::test_neighbouring_refinements_never_erase_the_keep_between_them` — the review's
E1 repro; asserts neither refinement shrinks below its approved span, that a strictly positive fragment
survives, and that after `apply_plan_with_joins` **both** joins have an `output_time` and a `score`.
Mutation check (limits bypassed) reproduces the review's numbers exactly: refined `(…, 3.0350625)` against
`(3.0000625, …)`.

## Also fixed

- **F4** — `server/editor.py:399` (`POST .../editor/preview`) and `:323` (`POST .../editor/autopilot`) now
  go through `_profile_config`, and `server/routes.py:336,684,758` catch
  `(AISuggestConfigError, AutopilotConfigError, SpliceConfigError)` instead of the AI one alone. The
  routes.py message changed from "invalid ai_suggest config for profile" to "invalid config for profile";
  nothing in the repo asserted the old text. Test:
  `tests/test_splice_api.py::test_a_malformed_splice_block_is_a_400_on_preview_not_a_500`
  (covers `preview`, `joins` and `splice-preview`).
- **F5** — `splice.py:370` `_gap_target_ms()` is now the single place that clamps a per-item `gap_ms`
  override, used both by the tone-length calculation and by `_refine_one` at `:695`. The rule line reports
  the effective value and says it was clamped. Test:
  `tests/test_splice.py::test_a_gap_override_past_the_ceiling_reports_the_clamped_value`.
- **F6** — `splice.py:743`: with `room_tone: off` the short gap is flagged whenever it is short of target,
  per rule 4, not only below `gap_min_ms`. Test:
  `tests/test_splice.py::test_room_tone_off_flags_any_gap_left_short_of_target` (gap 100 ms, `gap_min_ms` 60,
  target 200 — exactly the case the old condition missed).
- **Review's recommended extra** —
  `tests/test_splice.py::test_a_real_app_config_renders_a_shorter_file_than_no_splice_block`
  renders the same plan over audio that *has* silence with a real `AppConfig` and with a `SimpleNamespace`,
  and pins both durations. The behaviour change at `config.py:80,88-89` is now asserted somewhere.

## Docs

- `docs/API.md` — after the `splice-preview` section: the audition analyses the whole draft and why; a
  malformed profile block is a 400 on every editor endpoint that loads a profile.
- `profiles/default.example.yaml:151-153` — `gap_max_ms` now says the inserted tone is copied from a window
  measured quiet for the whole gap, so a part with no pause that long gets no tone.

## Deliberately not fixed

- **F7 (perf)** — ~2 ffmpeg spawns per join stands, and F2 makes `splice-preview` pay the full per-join cost.
  Fixing it properly means one decode pass reused across `analyze_joins` and `measure_joins` (or an ffmpeg
  `silencedetect` pass): a different change with its own risk, and a latency issue rather than a correctness
  one.
- **Nit (`_override` dict branch, `splice.py:359`)** — unreachable through pydantic, but it is the documented
  contract for a plan assembled in code and `_gap_target_ms` now depends on it too. Deleting it buys nothing.
- `measure_joins` still does not look inside the inserted tone. With F1 fixed the tone is quiet by
  construction, so the extra decode per join would only re-measure what the analysis guaranteed.

## Not done

- No commit. The task text asked for one ("主線修完就 commit") and the binding reporting contract forbade
  `git commit`; the contract wins. All changes are in the working tree, unstaged.
- `profiles/default.example.yaml` has mixed CRLF/LF line endings (pre-existing, from the `splice:` block
  that was appended to a CRLF file). My edit matched the local LF region rather than normalising the file,
  to keep the diff to three lines.
