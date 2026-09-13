# Part E backend (E1 absorption, E2 episode splitting)

Date: 2026-09-13. Lane: backend (`src/**`, `tests/**`, `docs/API.md`, `examples/episode.example.yaml`).
Spec: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\docs\PART-E-SPEC.md`. No git commit/stash/checkout was run.

## E1 — a new removal absorbs the enabled cuts it covers

One shared implementation, `plan.absorb_for_cut(items, start, end, *, mode)`, returning a
`CarveResult(items, absorbed, trimmed, dropped_proposals, refused, rules)`.
`plan.carve_for_cut` is now that function with the report dropped, so every existing caller
(`routes._carve_manual_cut`, `routes._audit_candidates`, `autopilot._merge_ai_suggestions`) gets the
same rule and endpoint parity is by construction, not by duplication.

| input | behaviour |
|---|---|
| enabled `cut` fully inside | removed; id in `absorbed`, appended to the new item's `reason` as `absorbs: <ids>` |
| enabled `cut` partly overlapping | trimmed to the part outside; a remnant `< MIN_CUT_REMNANT_S` (10 ms) is absorbed instead |
| disabled `cut` | same treatment (its audio is covered either way) |
| enabled `protect` overlap | refused (`protected`); items carved exactly as before absorption existed, audit rejects |
| `fade` overlap | refused (`overlap`) |
| `mode="mute"` over an enabled cut | refused (`overlap`) |
| `filler` / `repeat` | carved as before; one with no audio left is dropped and named in `dropped_proposals` + `rules` |

Refusals are never raised inside the carve: the items come back unchanged and `audit_plan` produces the
rejection, so the audit stays the single gate. The endpoint surfaces `absorbed` / `trimmed` /
`dropped_proposals` / `rules` on 200 and `refused` on 422.

### Deviation from the spec, stated plainly
The spec says an enabled `filler`/`repeat` inside the range is "left in place but disabled". It cannot be:
`audit_plan` requires every proposal to sit inside a keep span *regardless of `enabled`*, and a proposal
inside the new removal is inside no keep span. The spec's own escape clause was taken instead --
"if a proposal would end up outside every keep span, drop it with a rule in the result" -- so a covered
proposal is dropped and named in `dropped_proposals`/`rules`, and a partly covered one keeps its
surviving piece (which still points at real audio) exactly as it did before.

## E2 — episode splitting

- `plan.SplitPoint {id, at, title, episode?}` and `EditPlan.splits`, stripped from the document when
  empty and with a `null` `episode` omitted, so a plan written before Part E2 round-trips byte-identically.
- `audit.split_errors` (called from `audit_plan`) gates order, `MIN_SPLIT_GAP_S = 30`, `(0, duration)`,
  duplicate ids, and boundaries inside an enabled cut/mute or protected region -- each error names the split.
- `apply.segment_map` / `apply.output_time_for_source`: the render's source->output geometry, written into
  the part receipt as `segments` by `run.render_part_export` (via a new `on_segments` callback on
  `apply_plan_with_joins`, so no existing caller's two-value unpack changed). A split inside a removed span
  snaps forward to the next kept sample.
- `run.episode_ranges` is the whole arithmetic, multi-part included (splits are per part, applied in part
  order over the joined edited timeline); `run.rebase_chapters` re-times chapters per episode with a chapter
  at exactly the split point starting the new one; `run.render_episode_splits` cuts each range out of the
  already-rendered part WAVs (sample-accurate `atrim`, 5 ms edge fades) and assembles each through
  `assemble_from_manifest`, producing `out/<ep>/ep<NN>/ep<NN>.mp3` + receipt + chapters + tags.
- `run._assemble_cache_key` mixes in `splits_fingerprint`, but only when a split exists, so a project
  without splits keys exactly as it did before (no mass re-export on upgrade).
- `RunReport.episodes` is always populated (one entry with no splits) and `write_run_report` prints an
  `### Episodes (N)` table. `assemble_result` still describes the first episode.
- Deliverables gains `episodes: [{episode, title, mp3, receipt, chapters_json, duration}]`; `final_mp3`,
  `chapters_json` and `receipt` point at the first episode.
- Editor `Draft.splits`: `None` leaves the saved splits alone (an older client cannot drop them), `[]`
  clears them; duplicate ids are a 422 before the audit; `GET .../editor/history/{version}` returns
  `splits` beside `items`. Draft backups carry them inside the same content-addressed snapshot.
- CLI `python -m podcast_autopilot splits <episode.yaml> [--part] --at <timecode> --title --episode` and
  `--list`, through `audit_plan` and `save_plan_with_history`; exit 1 on every refusal.

## Invariants verified by tests
- absorption never touches protected audio, never removes a fade, never absorbs for a mute
  (`tests/test_absorb_cuts.py`)
- every absorbed id is recorded, in the response and in the item's reason (`tests/test_server.py`)
- `apply` output byte-identical with and without splits
  (`test_splits.py::test_the_edited_render_is_byte_identical_with_and_without_splits`)
- episode MP3 durations equal the edited-time ranges within 50 ms
  (`test_splits.py::test_two_episodes_are_assembled_from_a_split_recording`)
- older plans load with `splits: []` and re-save byte-identically
  (`test_splits.py::test_an_older_plan_without_splits_loads_with_an_empty_list_and_round_trips`,
  `test_plan.py::test_saving_an_old_plan_back_does_not_add_the_default_crossfade_curve`)
- the assemble cache key changes when splits change
  (`test_splits.py::test_the_assemble_cache_key_changes_when_a_split_moves`)
- RUN_REPORT lists every episode (`test_splits.py::test_the_run_report_lists_every_episode`,
  `test_run.py::test_run_episode_renders_one_mp3_per_split_and_lists_them_in_the_report`)
