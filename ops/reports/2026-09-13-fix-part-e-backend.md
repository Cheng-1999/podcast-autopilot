# Part E backend — adversarial-review fix round

Date: 2026-09-13. Input: `ops/reports/2026-09-13-review-part-e-backend.md`.
Contract: `docs/PART-E-SPEC.md`. No git command run (no commit/stash/checkout).

Tests: **1032 → 1053 passed, 1 skipped** (`.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`),
+21 tests, all green.

## Must-fix

| # | Fix | Test |
|---|---|---|
| 1 | `plan.py` remnant ids allocated against ids already in the plan (`_free_remnant_id`, `<id>-b`, `-b2`, ...); `audit_plan` gained a duplicate-item-id check | `test_splitting_the_same_cut_twice_never_hands_out_the_same_remnant_id`, `test_a_plan_with_two_items_sharing_an_id_fails_the_audit`, endpoint-level id uniqueness in `test_manual_cut_endpoint_and_carve_produce_the_same_items` |
| 2 | `plan.resolve_episode_numbers` is now the one resolution rule; `audit.split_errors(plan, episode=)` rejects a number taken by another split or by the manifest; `run.episode_number_errors` is the cross-part backstop and fails `assemble` before any ffmpeg; CLI `splits` and the HTTP editor both pass the manifest number | `test_a_split_may_not_claim_the_manifests_own_episode_number`, `test_two_splits_may_not_claim_the_same_episode_number`, `test_an_auto_numbered_split_that_lands_on_a_taken_number_is_refused`, `test_the_audit_is_the_gate_for_colliding_episode_numbers`, `test_two_ranges_claiming_one_number_are_refused_before_any_ffmpeg`, `test_a_split_may_not_claim_the_manifests_episode_number` (editor) |
| 3 | `EpisodeRange` carries `chapter_start/chapter_end/chapter_lead_in` on the export timeline (`lead_in` = intro duration + `ROOM_TONE_GAP_S` per preceding part boundary); `rebase_chapters` takes `lead_in` so a boundary chapter lands after the new episode's intro; first episode keeps original times, last runs through the outro | `test_chapter_bounds_account_for_the_intro_and_the_inter_part_gaps`, `test_a_chapter_inside_the_intro_window_stays_in_the_earlier_episode`, `test_a_split_render_with_an_intro_files_each_chapter_in_the_right_episode` (real ffmpeg render with a 10 s intro) |
| 4 | `mode="mute"` is refused over any overlapping cut, enabled or not, and the refused path leaves every cut intact so the audit rejects it | `test_a_mute_does_not_absorb_a_disabled_cut_either`, `test_a_mute_over_a_disabled_cut_is_refused_by_the_audit`, `test_a_cut_still_absorbs_a_disabled_cut_it_covers` |
| 5 | Aligned on **no absorption for AI candidates**: `routes._carve_manual_cut` is now `plan.carve_without_absorbing`, and `_audit_candidates` rejects any cut/fade overlap with the same rule string `autopilot._merge_ai_suggestions` uses. Written into `docs/API.md` ("AI suggestions never absorb") | `test_an_ai_candidate_over_an_existing_cut_is_invalid_like_the_fold_says`, `test_an_ai_candidate_clear_of_every_cut_is_still_valid`, `test_the_ai_candidate_carve_never_absorbs_an_existing_cut` |
| 6 | `load_history` builds its candidate with the archived version's own splits and always returns a `splits` array (`[]` is a real answer) | `test_restoring_a_version_restores_that_versions_splits_not_todays`, `test_restoring_a_version_that_had_a_split_brings_the_split_back` |

## Also fixed (medium/low)

- **#4 apply cache key** — `run._apply_cache_key` keys on the plan document with `splits` projected out.
  A splitless plan keys exactly as before Part E2 (no existing render invalidated); adding the first
  split costs one re-render, every move after that is free. `test_moving_a_split_does_not_invalidate_the_apply_render`.
- **#9 legacy segment map** — a part with splits but no segment map is no longer guessed at
  (`float(split.at)` as an edited offset). `episode_ranges` ignores that part's boundaries so listing
  endpoints still answer, and `run.missing_segment_map_errors` fails the render with "re-run the part's
  apply stage (--force)". `test_a_split_on_a_part_with_no_segment_map_is_refused_not_guessed`.
- **Test-effectiveness 1** — the endpoint-parity test now draws two small cuts and then one that swallows
  both, so the absorption branch is actually exercised (the old range sat inside a keep, where `absorbed`
  is provably always `[]`).
- **Test-effectiveness 2** — `test_the_segment_map_matches_the_rendered_file` pins
  `rows[1]["output_start"] == 4.975` and `rows[2]["output_start"] == 16.95`, plus the invariant that a
  segment's output length equals its source length (the join is charged by pulling the *next* start back).
- **Test-effectiveness 3** — the tautological `assert _carve_manual_cut is carve_for_cut` is gone,
  replaced by a test of the actual absorption decision.
- **#8 undo payload** — documented rather than changed: `absorbed`/`trimmed`/`dropped_proposals` stay ids
  only and undo is a client-side responsibility (the editor keeps the pre-carve items in its own history).
  `docs/API.md`.

## Deliberately not fixed

- **#10 stale `ep<NN>` directories.** Pruning episode directories that are not in the current range set
  means deleting rendered MP3s from the project tree on a numbering change. That is a destructive
  operation with no undo, it would also have to decide what to do about a directory a human put there,
  and the visible symptom is only an orphan nobody links to. Needs a deliberate policy decision (prune,
  or list orphans in `RUN_REPORT.md`), not a fix slipped into a review round.
- **Editor vs manifest episode number when the manifest will not parse.** `_manifest_episode` returns
  `None` and the save falls back to the split-vs-split half of the check; `run.episode_number_errors`
  still refuses the render. Raising here would lock the plan editor out while a manifest is being repaired.
- **`get_deliverables` probing per request (#9's second half).** Left as is: the probe only runs for a
  part whose receipt has no segment map, which is now also the case the render refuses, so the fix is to
  re-render the part rather than to cache the wrong answer faster.
