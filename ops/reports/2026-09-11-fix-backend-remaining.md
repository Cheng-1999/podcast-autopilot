# Backend remaining-items fix round — all six groups done

Agent: claude (backend). Date: 2026-09-11. Branch `feat/dashboard`, base HEAD `e0e57a0`.
Baseline `pytest -q -p no:cacheprovider`: **608 passed in 211 s**. After: **674 passed in 210 s** (+66).
No `git commit/stash/checkout` run. `src/**` carried no other agent's uncommitted change at any point.

## 1. M6 durable declines — DONE

| piece | where |
|---|---|
| record field `declined` (unique, sorted, ≤20000) | `autopilot.py:481`, helpers `:65-97` (`DECLINED_RULE`, `range_key`, `is_declined_key`, `normalize_declined`, `record_declined`) |
| engine input `run_autopilot(..., declined=)` | `autopilot.py:315,331`; rule at `:397` → tier `review`, rules `["declined by human"]`, item never disabled |
| minimal record when none exists | `autopilot.py:504` `empty_record` |
| legacy record compatibility | `autopilot.py:468` `read_record` fills `declined` from `record_declined` |
| `PATCH .../editor/autopilot/declined` | `server/editor.py:58` (`DeclinedRequest`), `:321-346` (`@exclusive_edit`, 409 stale, 422 bad key, 500 write, returns full record; writes only `autopilot.json`) |
| callers read the previous record | endpoint `editor.py:292`, run stage `run.py:539`, CLI `cli.py:581` |

Evidence: `test_declined_proposal_is_capped_at_review_however_confident`, `..._declined_ai_cut_never_auto_enables_in_full_mode`,
`test_declines_survive_a_rerun_and_still_block_the_proposal`, `test_mode_off_still_carries_the_declined_set`,
`test_record_written_before_declines_reads_as_nothing_declined`, `test_only_item_ids_and_range_keys_are_accepted_as_declines[10]`,
`test_declined_list_is_deduplicated_and_sorted`, `test_range_key_matches_the_queues_millisecond_rounding` (test_autopilot.py);
`test_declined_list_is_created_persisted_and_returned`, `test_declined_patch_rejects_a_stale_revision`,
`test_declined_patch_rejects_keys_that_are_not_ids_or_ranges[6]`, `test_declined_proposal_is_not_enabled_by_a_later_autopilot_run`,
`test_a_record_written_before_declines_is_served_with_an_empty_list` (test_editor.py);
`test_autopilot_stage_keeps_a_declined_proposal_disabled` (test_run.py).

Frontend contract honoured exactly: body `{revision, declined}`, keys = item id or `ai:<start>-<end>` (3 dp),
response = full record, `record.declined` may be absent in old files → `[]`.

## 2. M7 / prior M8 / prior M10 — DONE

- `GET .../editor/autopilot` no longer `@exclusive_edit` (`editor.py:308`) — `test_autopilot_record_is_readable_while_the_episode_is_busy`.
- QC endpoint no longer `@exclusive_edit` (`routes.py:875`); the before/after sha 409 is kept — `test_qc_does_not_take_the_episode_edit_lock`.
- `render.crossfade_curve` omitted while it equals `"tri"`, in one shared shaper `plan.plan_document` (`plan.py:92,106`),
  used by `save_plan`, `save_plan_with_history` and `editor._dump_plan` — `test_saving_an_old_plan_back_does_not_add_the_default_crossfade_curve`
  (byte-identical round trip), `test_a_non_default_crossfade_curve_is_still_written`.
  Frontend is already tolerant: `web/src/editor/draft.ts:71-74` defaults a missing curve to `"tri"`, so `isDirty` is unaffected.

## 3. M1 splice-preview digest cache — DONE

`server/editor.py:63-83` module-level `OrderedDict` LRU keyed on `(path, st_mtime_ns, st_size)`, max 64; used at `:375`.
Evidence: `test_splice_preview_hashes_the_source_once_per_file_version` (3 requests → 1 hash; rewriting the file → 2nd hash + 409).

## 4. M2 pre/post-roll 0.1–5.0 — DONE

`server/editor.py:44-45` `le=5` (clamp was already gone; out-of-range is 422 before any render).
`docs/AUDIO-EDITOR.md` API section states the range and the closed sets for `mode`/`crossfade_curve`.
Evidence: `test_splice_preview_rejects_rolls_outside_the_documented_range[0.05/5.5/10]`.
Frontend input `max` is the other agent's file and was not touched.

## 5. LOW list — DONE

- `apply._build_filter_complex` allowlist (`apply.py:141-146`, `ALLOWED_CROSSFADE_CURVES` from `audit`) →
  `test_unknown_crossfade_curve_is_refused_at_the_render_boundary`.
- `plan.save_plan_with_history(path, previous_revision, plan) -> (data, revision)` (`plan.py:121`); `editor._write_plan`
  is now a 4-line HTTP wrapper (`editor.py:237`) and `cli.py:585` uses it, so the CLI leaves an `editor-history/` undo
  point. `plan.py` imports nothing from `server`. Also refuses a `previous_revision` that is not a 64-hex digest.
  Evidence: `test_save_plan_with_history_archives_the_replaced_revision`, `..._refuses_a_revision_that_is_not_a_digest[5]`,
  `test_autopilot_command_archives_the_replaced_revision_and_honours_declines`.
- Reason regex accepts whole numbers (`autopilot.py:54-56`) → `test_whole_number_filler_probability_is_parsed[3]`,
  `test_whole_number_repeat_similarity_is_parsed[3]`.
- `run.py` dry-run: `load_plan` guarded (`:509-517`, `archive_digest="unreadable"`) and the autopilot status honours
  `proposals_reran` (`:525`) → `test_dry_run_reports_instead_of_raising_on_an_unreadable_plan`,
  `test_dry_run_does_not_report_autopilot_cached_when_a_proposal_stage_would_rerun`.
- `docs/API.md`: `POST`/`GET` `.../editor/autopilot` and `PATCH .../editor/autopilot/declined` with bodies, response
  examples and status codes, plus TOC rows.
- `profiles/default.example.yaml:125-131`: `ai_require_unanimous` rewritten to the rule actually enforced.
- `docs/AUTOPILOT-SPEC.md`: rule 1b (filler padding vs protect, incl. the `AutopilotError` case), rule 2b (declined),
  the `item_id: null` rejected decisions, the `declined` record field, the real cache-key formula, and the
  `plan_document` byte-stability contract.

## 6. Test gaps — DONE

- Budget boundary 12.5+12.5 s over 100 s at 25 % → `test_budget_demotes_the_candidate_that_exactly_reaches_the_limit`.
- Missing/absent consensus + three valid approvals → `test_three_valid_approvals_cannot_replace_a_missing_consensus[4]`
  (closes spot-check 2 of the 2026-09-11 codex review).
- `audit_plan` digest validation → `test_rejects_a_source_sha256_that_is_not_a_lowercase_hex_digest[6]`,
  `test_source_sha256_cannot_be_passed_positionally` (closes spot-check 3).
- AI helper failures through the endpoint → `test_autopilot_propagates_failures_from_the_ai_helper[502, 409]`
  (plan.json byte-identical, no record written).

## Invariants re-checked

No path saves or returns an audit-failing plan (`autopilot.py:462` raise; `editor.py:295` 422 before `_write_plan`;
`run.py:544` `RunError` before `save_plan`). The engine still only ever writes `enabled: True` (`autopilot.py:456`);
a declined item is capped at tier `review` but never disabled. `off`/`review` enable nothing. Decline never reaches `auto`.

## Deliberate deviations

1. **Dry-run cascade extended beyond the autopilot stage.** `proposals_reran` is only set by the *live* stage branches,
   so adding `not proposals_reran` to the autopilot dry-run branch alone would have been dead code. The
   `plan-pauses`/`plan-fillers`/`plan-repeats` dry-run branches now set the same flags when they report `planned`
   (`run.py:324-325, 411, 462`), and fillers/repeats honour `not pauses_reran` like their live branches.
   `--dry-run` now predicts the statuses a real run produces.
2. **`load_plan` still runs before the dry-run branch, wrapped in `try/except`** rather than moved after it: skipping the
   archive digest in dry-run would make the key wrong and report `planned` unconditionally, leaving L4 unfixed. The
   requirement behind the instruction (a damaged `plan.json` must not turn `--dry-run` into a traceback) is met and tested.
3. **CLI `autopilot` now writes through `save_plan_with_history`**, which does not carry `save_plan`'s
   "refusing to discard protected regions" guard. Safe here: `protect` items are not carveable
   (`plan.carve_for_cut:117`) and the engine never removes items, so the CLI cannot drop a protection.
4. **`declined` is also passed by the CLI** (only the endpoint and the run stage were required) so no entry point can
   silently undo a refusal.
5. **Decline key validation is pattern-based, not membership-based**: an id that no longer exists in the plan (carved
   away) must still be declinable. Rejected: non-strings, empty, >128 chars, anything outside `[A-Za-z0-9_.-]`
   (unless it is a well-formed `ai:<float>-<float>`).

## Left open (not in scope this round)

- Old review L3 (`reject()` closure inside the loop), L4 (rule text "overlaps an existing cut or fade" cannot tell a
  same-run AI cut from a human one), L6 (a suggestion matching a *pause* cut still leaves no decision row).
- `README.md` (old review L2: the `autopilot` command and the two different `filler_min_probability` keys) — outside
  this task's file ownership.
- Frontend `AudioEditorPage.tsx` pre/post-roll input `max` is still `10`; the other agent owns that file.
- The dry-run cascade change was not mutation-tested; its two new assertions pin both halves
  (`plan-repeats == "planned"` and `autopilot == "planned"`).

## Note on concurrent work

`docs/AUDIO-EDITOR.md` also carries another agent's uncommitted edits (the transcript word-marking and
playhead-sync bullets, ~`:159-183`, matching `ops/reports/2026-09-11-fix-transcript-sync.md`). My edits there are
confined to the `## API` section and applied cleanly. `web/**` was not touched.
