# Autopilot Part A — backend policy engine

Date: 2026-09-10. Task: `docs/AUTOPILOT-SPEC.md` Part A. Branch `feat/dashboard`.
Interpreter: `C:\Users\a8878\OneDrive\桌面\podcast-autopilot\.venv\Scripts\python.exe`.

## What was built

| Spec item | Where |
|---|---|
| `autopilot.py` with `run_autopilot` / `AutopilotResult` / `AutopilotError` | `src\podcast_autopilot\autopilot.py` |
| `config.AutopilotConfig` + `AutopilotConfigError`, attached as `AppConfig.autopilot` | `src\podcast_autopilot\config.py:29,69,83,200` |
| `PlanItem.confidence` optional, stripped when `None` | `src\podcast_autopilot\plan.py:46`, `save_plan` key tuple, `server\editor.py:_dump_items/_dump_plan` |
| `confidence` set by the detectors | `transcribe.filler_plan_items` / `merge_filler_items`, `redundancy.repeat_plan_items` / `merge_repeat_items` |
| `POST`/`GET .../editor/autopilot` under `@exclusive_edit` | `src\podcast_autopilot\server\editor.py:253,300` |
| `routes.generate_ai_suggestions` factored out of `ai_suggest_cuts` | `src\podcast_autopilot\server\routes.py:583` |
| `editor._write_plan` factored out of `save_editor` | `src\podcast_autopilot\server\editor.py:213` |
| CLI `autopilot` command | `src\podcast_autopilot\cli.py:525` |
| Run stage `autopilot` between `plan-repeats` and `audit` | `src\podcast_autopilot\run.py:35,51,486` |
| Profile documentation (commented, defaults shown) | `profiles\default.example.yaml` (tail) |

## Rule engine

`run_autopilot` evaluates candidates in the spec's order and stops at the first
rejecting rule: `protected` → `invalid: <first audit error>` → `already enabled by
human or earlier run` → confidence/threshold (AI: consensus + `ai_max_cut_s`) →
mode gate (`mode review`, `mode assist keeps AI cuts for human review`) → greedy
removal budget by confidence desc then start asc (`removal budget`) → final
`audit_plan`, which raises `AutopilotError` rather than returning a bad plan.

Candidates are: every `filler` and `repeat` item; every non-pause `cut` item that
is either already enabled or matched by an archived suggestion; plus new
`ai-NNNN` items carved in from unmatched suggestions. Pause cuts (`reason`
starting `pause `) are never listed, per rule 4.

Idempotence comes from the dedupe path: on a rerun each suggestion matches the
`cut` item the previous run created (within 1 ms) and re-uses its id and
consensus, so items and tiers are identical. Verified by
`tests/test_autopilot.py::test_running_twice_is_idempotent`.

## Deliberate additions and one narrow deviation

1. **`audit.audit_plan(plan, audio_path, source_sha256=None)`** — new optional
   third argument (`src\podcast_autopilot\audit.py:70`). The engine audits once
   per candidate; without this it would re-SHA256 the whole episode WAV for each
   one (minutes on a real 60-minute part). Default behaviour is unchanged and
   every existing caller is untouched.
2. **`plan.carve_for_cut`** (`src\podcast_autopilot\plan.py:98`) — the body of
   `routes._carve_manual_cut` moved verbatim into `plan.py` so `autopilot.py`
   can carve keeps without importing the server package. `routes._carve_manual_cut`
   is now an alias (`routes.py:514`); the three test modules that import it are
   unaffected.
3. **`autopilot.suggestion_archive_path`** — the AI-archive fingerprint moved out
   of `routes._suggestion_archive` for the same reason; `_suggestion_archive`
   delegates and keeps its `(path, source_hash)` return and `FileNotFoundError`
   behaviour.
4. **Deviation (reported, not silent):** an AI suggestion whose span overlaps an
   enabled `protect` region is **dropped** rather than added and then rejected by
   rule 1. Adding the item would run `carve_for_cut`, which deletes the
   filler/repeat proposals living inside that span — i.e. recording a decision
   the engine was always going to refuse would destroy real proposals inside the
   region the human marked untouchable. Rule 1 is still fully exercised for
   filler/repeat/enabled-cut candidates
   (`test_protected_region_rejects_an_overlapping_proposal`), and the drop is
   asserted by `test_ai_suggestion_inside_a_protected_region_is_never_added`.
   For the same structural reason a suggestion overlapping an existing `cut`/`fade`
   it does not match is dropped: no valid plan can hold two overlapping cuts.

## Run stage

`STAGE_VERSIONS["autopilot"] = 1`. Cache key is `_hash_files(clean_wav,
transcript_path)`, the plan-fillers pattern (plan.json cannot be in its own key
because the stage rewrites it). A new `proposals_reran` flag, set by
`plan-pauses`, `plan-fillers` and `plan-repeats`, forces a rerun after any of
them rewrote the proposals. Status is `skipped` when the mode is `off` or the
stage is in `--skip`. The stage only reads **archived** suggestions — it never
invokes an AI CLI.

`run_part` gained a keyword argument `profile_name: str = "default"` (needed for
the archive fingerprint); `run_episode` passes its own `profile_name` through.

## Test additions

- `tests\test_autopilot.py` (new, 31 tests): four modes; every rule; confidence
  from field and from `reason`; budget demotion order; AI unanimity in all four
  combinations; `ai_max_cut_s`; dedupe against an existing cut; id numbering
  after `ai-0007`; idempotence; audit-gate raising; record shape/ordering/summary;
  record round-trip on disk; archive fingerprinting; nine config-validation cases.
- `tests\test_editor.py` (+9): POST 409 / 400 (mode off) / 400 (invalid block) /
  400 (`run_ai` without `ai_suggest.command`) / 422 (audit) / 200, each asserting
  `plan.json` bytes are unchanged on the failure paths; GET 404 and 200;
  `run_ai=false` reading a fake archive carrying `consensus`/`reviews`;
  `run_ai=true` routed through a monkeypatched `generate_ai_suggestions`;
  protected regions never cut.
- `tests\test_run.py` (+3): stage position/version; `skipped` when mode `off`;
  `ran` then `cached` on rerun.
- `tests\test_cli.py` (+5): success JSON + record + enabled item; exit 1 on mode
  `off`, on a part that was never run, on an unknown `--part`, and on an invalid
  policy.
- Updated (not weakened): `tests\test_run.py` two `skip=` lists and
  `tests\test_server.py:228` stage tuple now include `"autopilot"`.
- `docs\API.md` skip-stage list and the sample stage array now include
  `"autopilot"`.

No test invokes a real AI CLI; the only `run_ai=true` test monkeypatches the
helper.

## Numbers

- `pytest -q` before: `513 passed in 205.46s (0:03:25)`.
- `pytest -q` after: `561 passed in 188.85s (0:03:08)` (+48: 31 autopilot, 9 editor, 3 run, 5 cli).
- `npx.cmd vitest run` (web\): `254 passed (254)` / `Test Files 23 passed (23)` -- unchanged, no
  frontend file was touched by this task.
- `npx.cmd tsc -b` (web\): one pre-existing error in `web\src\editor\messages.ts:567`
  (`EditorMessages` missing `editor.overview`, `editor.inspector`, `editor.tab.*`) -- that file is
  B1-owned in-flight work, already modified in the working tree before this task started and never
  touched here. Not fixed: it belongs to the frontend agent.
- `README.md:97,289` and `docs\API.md` pipeline listings now name the `autopilot` stage.
