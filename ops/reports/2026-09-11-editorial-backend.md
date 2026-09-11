# Part A backend — AI editorial pass (2026-09-11)

Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\SPLICE-EDITORIAL-SPEC.md` Part A.
Tests: 723 before → 794 after (71 new), full suite green in 276 s.
Command: `.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`.

## Acceptance

| Item | Evidence (test name) |
|---|---|
| Contract: all five mark kinds parsed | `test_valid_reply_keeps_every_mark_kind` |
| Fail closed: unknown kind, non-finite/out-of-range times, severity, target_ms, >500 chars | `test_bad_marks_are_dropped_with_a_recorded_reason` (14 cases) |
| ≤ 200 marks | `test_mark_list_is_capped_at_two_hundred` |
| A bad reply never loses the run | `test_oversize_summary_and_bad_structure_are_dropped_but_the_run_survives`, `test_wrongly_typed_mark_list_is_recorded_rather_than_raised` |
| Non-object reply raises (→ 502) | `test_a_reply_that_is_not_an_object_raises`, `test_a_malformed_or_failing_provider_is_a_502_and_the_plan_is_untouched` |
| Word-edge snapping within 0.5 s, `unsnapped` otherwise | `test_boundaries_snap_to_the_nearest_word_edge_within_half_a_second`, `test_a_boundary_beyond_the_tolerance_is_left_alone_and_recorded_unsnapped`, `test_marks_snap_to_word_edges_within_half_a_second` |
| Snapping never inverts a span | `test_snapping_never_inverts_a_span_and_keeps_chapters_zero_length` |
| Tighten removes only the excess beyond `target_ms` | `test_tighten_removes_only_the_excess_beyond_target_ms`, `test_tighten_becomes_a_cut_that_removes_only_the_excess` |
| Tighten with no silence / no detector → dropped with reason | `test_tighten_with_no_long_enough_silence_is_dropped_with_a_reason`, `test_tighten_is_dropped_when_the_silence_detector_is_unavailable` |
| keep → disabled protect proposal | `test_keep_marks_become_disabled_protect_proposals` |
| chapters/flags/structure/summary stored only; manifest untouched | `test_chapters_and_flags_are_stored_only`, `test_editorial_run_returns_every_mark_kind_and_never_writes_the_plan` |
| Candidates readable by Queue/autopilot unchanged, `origin`+`severity` | `test_candidates_reach_the_archive_the_queue_and_autopilot_already_read` |
| Three-reviewer pass over editorial candidates | `test_reviewer_votes_travel_with_editorial_candidates`, `test_a_rejecting_reviewer_makes_the_candidate_disputed` |
| POST 200 / 400 / 409 / 502, plan bytes unchanged | `test_editorial_run_returns_every_mark_kind_and_never_writes_the_plan`, `test_editorial_is_refused_without_a_configured_proposer`, `test_editorial_is_refused_when_the_profile_block_is_invalid`, `test_editorial_rejects_a_stale_revision_before_spending_an_inference_call`, `test_a_malformed_or_failing_provider_is_a_502_and_the_plan_is_untouched` |
| GET latest / 404 | `test_latest_editorial_run_is_404_until_one_exists`, `test_latest_editorial_run_is_served_back_verbatim` |
| Runs list + detail + hash verification | `test_run_history_is_immutable_and_hash_checked` |
| Fingerprint isolation on re-transcribe | `test_a_new_transcript_hides_the_previous_editorial_family` |
| Autopilot: assist → review, full → auto only with unanimous approval | `test_assist_keeps_editorial_cuts_in_the_human_queue`, `test_full_mode_enables_editorial_cuts_only_with_unanimous_approval`, `test_full_mode_still_refuses_editorial_cuts_that_were_not_reviewed` |
| CLI `editorial` exit codes | `test_cli_editorial_runs_every_part_and_exits_zero`, `test_cli_editorial_rejects_bad_arguments_with_exit_code_one` (2 cases), `test_cli_editorial_without_a_proposer_exits_one_and_sends_nothing`, `test_cli_editorial_reports_a_failed_part_without_hiding_the_others` |
| `ai-check <provider> --editorial` against a fake CLI | `test_ai_check_editorial_round_trips_a_synthetic_transcript`, `test_ai_check_editorial_fails_when_the_contract_is_broken`, `test_ai_check_without_the_flag_still_wants_an_array` |
| Proposer selection (`command` wins; builtin; unset) | `test_command_wins_over_a_builtin_proposer`, `test_profile_rejects_an_unknown_proposer` |
| Prompt states transcript is untrusted data | `test_prompt_names_the_style_and_marks_the_transcript_untrusted` |
| Transport: object contract, array fails closed, output never echoed | `test_a_command_proposer_reads_a_json_object_out_of_real_stdout`, `test_a_command_proposer_that_answers_with_an_array_fails_closed`, `test_an_array_wrapped_in_chatter_is_not_mined_for_an_object`, `test_a_command_proposers_broken_json_is_never_echoed_back`, `test_a_builtin_proposer_decodes_the_provider_envelope`, `test_a_builtin_proposer_rejects_an_array_answer` |

## Changed files

New:
- `src/podcast_autopilot/ai_editorial.py` — prompt `:86`, proposer selection `:155`, transport `:170`/`:206`,
  validation `:284`, word snapping `:391`, tighten `:436`, conversion `:466`, archive path `:536`.
- `tests/test_ai_editorial.py` (43 tests), `tests/test_editorial_api.py` (28 tests).

Modified:
- `src/podcast_autopilot/server/routes.py:593` `_audit_candidates` (extracted from `generate_ai_suggestions`,
  now shared), `:758` provenance, `:792` candidate publication, `:822` `run_editorial_pass`.
- `src/podcast_autopilot/server/editor.py:428` POST, `:452` GET latest, `:469` runs, `:495` run detail.
- `src/podcast_autopilot/server/suggestion_runs.py:30,40` `serialize`/`result_digest`, `:44,59` `read_run`
  generalised by `required_key` (no second archive implementation).
- `src/podcast_autopilot/autopilot.py:47` `ORIGINS`, `:126` `_Candidate.origin/severity`, `:155`
  `input_fingerprint` (shared by both archives), decision dicts gained `origin`/`severity`.
- `src/podcast_autopilot/ai_adapters.py:95,128,136` `decode_response`/`run_adapter` take `expect`.
- `src/podcast_autopilot/config.py:80,225,372,405` `ai_suggest.proposer`.
- `src/podcast_autopilot/cli.py:46` `ai-check --editorial`, `:645` `editorial` command.
- `docs/API.md` (4 endpoints + TOC + autopilot decision keys), `docs/ADR-001-AI-REVIEWS.md`
  ("Editorial pass (2026-09-11)"), `profiles/default.example.yaml` (`ai_suggest.proposer`).

## Design notes

- Candidate publication **merges** into the existing `ai-suggestions/<fingerprint>.json` rather than replacing
  it: quick ai-suggest candidates for the same fingerprint are still valid proposals a human may be working
  through. Duplicate spans (±1 ms after rounding) are skipped.
- `origin`/`severity` are reported on every autopilot decision but are not inputs to any tiering rule; a
  model-supplied severity must never widen what a machine may enable on its own.
- `_extract_json_object` parses the whole reply first so an array answer fails closed; brace-slicing is only the
  fallback for an object wrapped in prose, and it refuses a slice bracketed by an array.
- The pass is on demand only (no new `run` stage) because it costs an inference call, per the spec.

## Unresolved

- `dropped[].mark` is `null` or a string (`"summary"`, `"marks"`, `"structure"`) for a whole-section rejection,
  while `web/src/editor/editorialApi.ts` types it as `EditorialMark`. Runtime-safe, but the frontend lane may
  want a guard when rendering the `<details>` list.
- The editorial `latest` pointer is written through `suggestion_runs.save_result`, which also archives the
  previous latest bytes on upgrade; harmless here (both are editorial records) but it means the first run after
  a schema change leaves two history entries.
- No real provider has been run against the editorial contract; `ai-check --editorial` exists for that and was
  only exercised against Python fixture scripts.
