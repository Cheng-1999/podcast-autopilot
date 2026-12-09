# Autopilot backend fix round — HALTED: concurrent worker on the same files

Agent: claude (backend fix task). Date: 2026-09-11. Branch `feat/dashboard`, HEAD `3050821`.
Status: **stopped after one file-collision failure**; ownership must be resolved before work resumes.

## Why this stopped

Another process is editing the exact files and the exact items assigned to this task, live,
while this session was reading them. Evidence (local time, `ls --time-style`):

| time | file | change (not written by this session) |
|---|---|---|
| 01:01:01 | `CHANGELOG.md` | (expected — other agent's declared scope) |
| 01:01:49 | `README.md` | (expected) |
| 01:02:10 | `src/podcast_autopilot/autopilot.py` | H1 fix: `_review_evidence_ok` + tightened AI gate |
| 01:02:37 | `tests/test_autopilot.py` | H1 tests: `test_untrusted_approved_label_never_overrides_bad_votes`, `test_single_approval_is_not_unanimous` |
| 01:03:32 | `docs/AUTOPILOT-SPEC.md`, `tests/test_editor.py` | H1 contract wording; `ai-0001` now asserted `enabled False` |
| 01:05:01 | `src/podcast_autopilot/run.py` | H2 fix: `profile_name=profile_name` + AI-archive digest in the autopilot cache key |
| 01:05:25 | `tests/test_run.py` | H2 tests: `test_episode_autopilot_uses_selected_profiles_archive`, `test_new_ai_archive_invalidates_autopilot_cache` |
| 01:06:42 | `autopilot.py`, `tests/test_autopilot.py` | still being written (M3/M4 territory) |

Concrete failure caused by the collision: this session's H2 patch to `run.py` aborted on an
exact-match assertion because the other worker had already applied the same one-line fix seconds
earlier. Continuing would mean two agents patching `autopilot.py` in interleaved whole-file writes,
with neither verifying the other's tree.

The baseline test run is also polluted by the race: `592 passed, 1 failed in 248 s`, the single
failure being `tests/test_editor.py::test_autopilot_with_fresh_ai_uses_the_review_pages_helper`
— collected before 01:03 (old assertion) but executed against the post-01:02 `autopilot.py`.
It is not a real regression; a clean rerun on a settled tree is required.

## What this session changed (kept, tested)

- `src/podcast_autopilot/audit.py:74` — **M5 done.** `audit_plan(plan, audio_path, *, source_sha256=None)`
  is keyword-only, and a `source_sha256` that is not `[0-9a-f]{64}` raises `ValueError` instead of
  bypassing the only integrity check (`audit.py:26` `_SHA256`, `audit.py:88` guard, docstring at `:80-87`).
  Every existing caller already passed it by keyword (`autopilot.py:313,384`), so no call site changed.
  Evidence: `pytest tests/test_audit.py tests/test_autopilot.py` → **63 passed**.
  No dedicated test for the new `ValueError` was added yet (belongs with the rest of the round).

Nothing else was written. `run.py` carries no edit from this session.

## Assigned items still open (all untouched in the tree)

M3 padding-aware protect check · M4 synthetic `rejected` decisions with `item_id: null` ·
M6 durable `declined` list + `PATCH .../editor/autopilot/declined` · M7 drop `@exclusive_edit`
from `GET .../editor/autopilot` (`server/editor.py:298`) · prior-round M7 `SplicePreviewRequest.items`
`Field(max_length=20000)` (`editor.py:48`) · prior-round M8 drop `@exclusive_edit` from the QC endpoint
(`routes.py:876`) · prior-round M10 strip default `render.crossfade_curve` in `save_plan`/`_dump_plan` ·
LOW: splice `mode` 422, pre/post-roll clamp 0.1–5.0, `ALLOWED_CROSSFADE_CURVES` guard in
`apply._build_filter_complex`, `save_plan_with_history` shared by `cli.py`/`editor.py`,
budget-boundary test (12.5+12.5 s / 25 %), 502/409 cases for the review-pages helper,
`docs/API.md` autopilot endpoints, `p=1` / `repeat:1` regex.

H1 and H2 appear **done by the other worker**, in a stricter form than this task specified
(strict mode additionally demands three distinct providers with non-empty reasons). Not reviewed
line-by-line here, and `profiles/default.example.yaml:125` still carries the wording the
2026-09-11 review flagged as wrong (report M6).

## Recommended resolution

Assign the remaining list to exactly one worker, on a settled tree, then rerun
`".\.venv\Scripts\python.exe" -m pytest -q -p no:cacheprovider` for a trustworthy baseline.
