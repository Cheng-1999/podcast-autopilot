# Adversarial review — autopilot policy engine (Part A backend)

Reviewer: claude (read-only). Date: 2026-09-11. Target: uncommitted working tree vs `b0422bf`.
Scope: `autopilot.py`, `config.py`, `plan.py`, `audit.py`, `run.py`, `cli.py`,
`server/editor.py`, `server/routes.py`, `transcribe.py`, `redundancy.py`,
`profiles/default.example.yaml`, `tests/test_autopilot.py`, `tests/test_editor.py`,
`tests/test_run.py`, `tests/test_cli.py`, README / docs/API.md.
Nothing was modified. `tests/test_autopilot.py`: 31 passed in 0.62 s.

All line numbers are working-tree lines.

---

## High

### H1 — `ai_require_unanimous: false` auto-enables AI cuts that nobody approved
`src/podcast_autopilot/autopilot.py:314`

```python
if candidate.consensus != "approved" and (policy.ai_require_unanimous or candidate.consensus == "disputed"):
```

With `ai_require_unanimous: false` the only consensus still blocked is `"disputed"`.
Everything else falls through to `auto` in mode `full`, including:

* `consensus == "incomplete"` produced because **every** reviewer returned
  `error` / `unconfigured` / `abstain` (`ai_review.py:33,45,47,55` — `consensus`
  is `"approved"` only when `decisions == {"approve"}`, so a total reviewer
  outage lands in `incomplete`, indistinguishable from a partial approval);
* `consensus` **missing entirely** (older archive, or a proposer run before
  reviewers existed) — `_merge_ai_suggestions` normalises it to `None`, and
  `None != "approved"`, `None != "disputed"` → auto.

Measured (scratch script, mode `full`, `ai_require_unanimous=False`):

```
consensus absent            -> ('ai-0001','auto',['consensus missing','duration 5.00s <= ai_max_cut_s 20.00s'])
reviews = [error, unconfigured], consensus "incomplete"
                            -> ('ai-0001','auto',['consensus incomplete', ...]) , item enabled
```

This is the one place the task's invariant *"`error`/`unconfigured`/`abstain`
must not count as agreement"* actually breaks: they do not count as *approve*,
but under the relaxed flag they stop counting at all.

**Repro:** `run_autopilot(plan, wav, AppConfig(autopilot=AutopilotConfig(mode="full", ai_require_unanimous=False)), [{"start":60,"end":65,"reason":"x","valid":True,"reviews":[]}])`
→ `ai-0001` enabled.

**Fix:** when `ai_require_unanimous` is false, still require evidence of human-
or model-level assent: `consensus in ("approved", "incomplete")` **and**
`reviews` non-empty **and** at least one `decision == "approve"` **and** no
`decision in ("error", "unconfigured")`. Never auto-enable `consensus is None`.
Then correct `profiles/default.example.yaml` (see M6).

`tests/test_autopilot.py:224-226` currently *asserts* the unsafe behaviour
(`relaxed` + `incomplete` → `auto`), so the fix must update that test.

### H2 — the run stage never receives the profile name; archived AI cuts are invisible to any non-default profile
`src/podcast_autopilot/run.py:227,512,650-653`

`run_part` gained `profile_name: str = "default"` and uses it for the archive
fingerprint (`run.py:512`). `run_episode` **does not pass it** (`run.py:650-653`
passes only positional args + `progress`/`should_cancel`), even though it holds
`profile_name` (`run.py:608`) and uses it elsewhere (`run.py:637`).

Consequence: `python -m podcast_autopilot run ep.yaml --profile spotify` computes
the suggestion fingerprint with `"default"`, `suggestion_archive_path` misses,
`load_archived_suggestions` returns `[]` (it swallows every error by design), and
every reviewed AI cut is silently dropped from the pipeline. Silent, not loud.

The implementer's report (`ops/reports/2026-09-10-autopilot-backend.md:79`)
claims *"`run_episode` passes its own `profile_name` through"* — it does not.

**Repro:** every `run_part` call site in `tests/test_run.py` uses
`profile_name="default"`, which is why 561 tests stay green;
`grep -n profile_name src/podcast_autopilot/run.py` shows the parameter is dead
outside its own default.

**Fix:** add `profile_name=profile_name` to the `run_part(...)` call at
`run.py:650`, and add a `test_run.py` case that archives suggestions under a
non-default profile and asserts the stage picks them up.

---

## Medium

### M1 — filler carve padding can push an autopilot-enabled cut into a protected region
`src/podcast_autopilot/autopilot.py:300` vs `src/podcast_autopilot/apply.py:244-258`

Rule 1 (and `audit.py:172`) test the filler's **unpadded** `[start, end)`.
`apply.py` renders an enabled filler as `[start - filler_carve_padding_start_s,
end + filler_carve_padding_end_s)` and only then checks the protect regions,
raising `ValueError("Protected audio ... would be removed, including configured
cut padding")`. So autopilot happily tiers a filler adjacent to a protect region
as `auto`, and the *apply* stage of the next run dies.

Measured: protect `[1.0, 2.0]`, filler `[2.0, 2.2]`, mode `assist`,
`filler_carve_padding_start_s = 0.15`
→ decision `('filler-0001','auto')`, item enabled,
→ `apply_plan` raises `Protected audio protect-0001 would be removed, including configured cut padding`.

Safety is preserved (the protected audio is never actually cut — apply fails
closed), but the engine produces an unrenderable plan and the failure surfaces
two stages later as an opaque `RunError`. Default padding is `0.0`, so this only
bites profiles that set it.

**Fix:** in the rule-1 overlap test, inflate `filler` candidates by
`config.filler_carve_padding_start_s / _end_s` (repeat items stay unpadded, per
`apply.py:236-241`) before comparing against `protected`.

**Repro:** the three-line snippet above; no test covers it.

### M2 — AI suggestions blocked by a protect region leave no trace anywhere
`src/podcast_autopilot/autopilot.py:186` (and `:184` for the cut/fade case)

The implementer's self-declared deviation. The *reason* for it is sound —
`carve_for_cut` (`plan.py:98-125`) would split/delete the filler and repeat
proposals living inside the protected span just to record a decision the engine
was always going to refuse. Dropping the item is the right call.

Dropping the **decision** is not. The human sees no evidence that AI proposed a
cut inside the region they marked untouchable, which is exactly the signal a
"human curates the rest" queue exists to surface: it is how they learn the
protect region is doing work, or that it is drawn too wide.

**Fix (does not require adding an item):** synthesise a decision from the
suggestion itself instead of from a `PlanItem` —
`{"item_id": None, "kind": "cut", "start", "end", "reason", "confidence",
"tier": "rejected", "rules": ["protected"] | ["overlaps an existing cut"],
"consensus", "reviews"}`. Nothing is carved, the plan is unchanged, and the
record gains the missing row. Same treatment for the `:184` overlap drop.

Pair with a frontend change: `web/src/editor/ReviewQueue.tsx:79-80` does
`const item = byId.get(decision.item_id); if (!item) continue;`, so an
item-less decision is silently discarded by the UI today. It needs a row variant
that renders time/reason/rule with no `Accept`/audition buttons.

### M3 — `audit_plan`'s new `source_sha256` is a positional, unvalidated bypass of the only integrity check in the system
`src/podcast_autopilot/audit.py:70,88`

```python
def audit_plan(plan, audio_path, source_sha256: str | None = None):
    ...
    actual_sha256 = source_sha256 if source_sha256 is not None else sha256_of_file(audio_path)
    if actual_sha256 != plan.source.sha256: ...
```

The performance argument is legitimate (one audit per candidate × a 60-minute
WAV). The current caller is correct: `autopilot.py:269` passes
`sha256_of_file(audio_path)` and only when the file exists, so a mismatched plan
still fails (verified by `tests/test_autopilot.py:288` and
`tests/test_editor.py::test_autopilot_returns_422_when_the_result_would_fail_audit`).

The risk is the shape, not today's use: any future caller that passes
`plan.source.sha256`, a plan-file digest, or a cached value from before the audio
was rewritten makes `audit_plan` return `ok=True` for a plan that does not
describe the audio on disk — and every writer in the repo is gated on
`audit_plan`.

**Fix:** make it keyword-only (`def audit_plan(plan, audio_path, *, source_sha256=None)`)
and validate the shape (`re.fullmatch(r"[0-9a-f]{64}", source_sha256)`, else
recompute). Cheap, and it removes the footgun.

### M4 — a `full`/`assist` pipeline rerun re-enables proposals the human deliberately declined
`src/podcast_autopilot/run.py:490-517`, `autopilot.py:307`

`enabled: true` is never flipped to false (`autopilot.py:356-358` only ever
copies `enabled: True` in), so *accepted* human decisions are safe — the task's
first worry is unfounded, and `merge_filler_items`/`merge_repeat_items` preserve
non-filler/non-repeat items verbatim (`transcribe.py:487,524`,
`redundancy.py:161,190`), so `ai-NNNN` cuts survive a `plan-fillers` /
`plan-repeats` rerun and are not duplicated. Idempotence verified empirically
across three consecutive runs including the carve case (see "verified" below).

What is *not* safe is a **declined** proposal. "Skip" in the queue is
`sessionStorage` only (`ReviewQueue.tsx:64`, `autopilot.queue.skipped:<e>:<p>`);
the plan records nothing. So: human runs autopilot in `assist`, skips
`filler-0007`, saves. Later `plan-fillers` reruns for any reason →
`proposals_reran = True` (`run.py:433`) → the autopilot stage reruns → `filler-0007`
clears its threshold again → enabled, and the human's refusal is gone.

**Fix:** persist refusals in the plan (e.g. a `declined: true` flag on `PlanItem`,
stripped when None like `confidence`, honoured as a `rejected`/`review` rule
before the threshold check), or at minimum document that Skip is per-browser and
not durable.

### M5 — `GET .../editor/autopilot` takes the episode edit lock
`src/podcast_autopilot/server/editor.py:298-306`

`@exclusive_edit` (`server/edit_guard.py:10-20`) wraps the handler in
`job_manager.edit_episode(...)` and converts `EpisodeBusyError` into
`HTTPException(409, "Episode is busy...")`. A read-only record fetch therefore
409s for the whole duration of any running pipeline job or concurrent save, and
serialises against every other editor write. The spec only requires the
decoration on `POST` (`docs/AUTOPILOT-SPEC.md:135`). The Queue tab fetches this
on mount (`ReviewQueue.tsx:68-71`), so opening the editor during a run shows a
spurious "Episode is busy".

**Fix:** drop `@exclusive_edit` from `get_autopilot`; `read_record` is already
defensive (missing / unparseable / wrong-schema / symlink → `None` → 404).

**Repro:** start a run job for the episode, `GET .../editor/autopilot` → 409.

### M6 — profile example documents the relaxed flag incorrectly
`profiles/default.example.yaml:125`

`# ai_require_unanimous: true    # only "approved" consensus auto-enables; false also accepts "incomplete"`

`false` also accepts a **missing** consensus (H1), and "incomplete" hides the
all-reviewers-failed case. Defaults themselves are consistent with
`config.py:88-92` (`review` / 0.85 / 0.85 / 20.0 / true) — checked field by field.

**Fix:** reword once H1 is fixed; state that `false` still requires at least one
`approve` vote.

---

## Low

### L1 — endpoints are undocumented in `docs/API.md`
`docs/API.md` gains only the stage name (`:276`, `:363`). `POST`/`GET
/api/episodes/{e}/parts/{p}/editor/autopilot`, the request body, the
`{plan, revision, autopilot}` response and the 400/409/422/500/502 codes appear
nowhere. `docs/AUDIO-EDITOR.md:252-253` has two lines, but that is the B1
frontend doc. **Fix:** add an `### Autopilot` block to `docs/API.md` next to the
other editor routes.

### L2 — README documents neither the `autopilot` CLI command nor the profile keys
`README.md:32-94` (`## 指令`) lists every other subcommand but not `autopilot`;
`README.md:222-232` (`## Profile 設定值`) has no `autopilot.*` row. Note also
that the profile now has two different `filler_min_probability` keys — top-level
(detection threshold, default 0.5) and `autopilot.filler_min_probability`
(auto-enable threshold, default 0.85). Same name, different meaning, different
default; the README table must say so explicitly.

### L3 — `confidence` missing from the frontend `PlanItem` type
`web/src/api/types.ts:111-121` still lists only `gain_db`/`fade_in_s`/`fade_out_s`.
Runtime round-trip is safe (`draft.ts:32,51` use `{...item}` spreads, so the
field survives a save), and `ReviewQueue.tsx:33` casts around it —
`(item as { confidence?: number | null }).confidence`. **Fix:** add
`confidence?: number | null;` and drop the cast.

### L4 — `dry_run` reports `cached` for a stage that would rerun
`src/podcast_autopilot/run.py:499-502`. The dry-run branch checks only
`_cache_hit`; it ignores `proposals_reran`, unlike the live branch at `:503`.
So `--dry-run` after a plan-fillers change says `autopilot: cached` when the real
run would say `ran`. **Fix:** `("cached" if not proposals_reran and ...)`.

### L5 — reason parsing is safe but silently zeroes some legal strings
`autopilot.py:54-55`. `_FILLER_PROBABILITY = r"p=(\d+\.\d+)"` requires a decimal
point. Measured, no `confidence` field, mode `assist`:

```
'filler:那個 p=0.5'                    -> 0.5   review
'filler:um p=1'                       -> 0.0   review   # integer probability lost
'filler:um p=0,91'                    -> 0.0   review   # locale comma, fails safe
'manually edited: keep p=0.99 maybe'  -> 0.99  auto     # any reason containing p=0.NN
'repeat:1'                            -> 0.0   review
'repeat:0.9 (human note repeat:0.1)'  -> 0.9   auto     # first match wins
```

Every deviation fails *toward* `review` except the free-text case, which needs a
human to type `p=0.99` into a filler's reason. The detectors always emit `:.2f`
(`transcribe.py:547`, `redundancy.py:203`), so this only affects hand-edited or
foreign plans. Field-vs-reason conflict: the **field wins** unconditionally
(`autopilot.py:97-99`) — verified: field 0.99 + reason `p=0.10` → 0.99, `auto`.
That is the right precedence, but it is undocumented. **Fix (optional):** accept
`p=(\d+(?:\.\d+)?)`; document the field-wins rule in the docstring.

### L6 — an AI suggestion matching a *pause* cut disappears without a decision
`autopilot.py:170-183` matches a suggestion against **any** `cut` item within 1 ms,
including pause cuts; `autopilot.py:280` then excludes pause cuts from the
candidate list, so `reviewed[<pause id>]` is written and never read. Nothing is
lost (the audio is already cut) but the record shows no row for that suggestion.
**Fix:** skip pause cuts in the `existing` lookup at `:170`.

### L7 — the CLI writes the plan with no history archive and no revision check
`cli.py:578` uses `plan_mod.save_plan` directly, while the endpoint goes through
`editor._write_plan` (`server/editor.py:213-238`), which archives the previous
revision under `history/<revision>.json` first. `python -m podcast_autopilot
autopilot` therefore leaves no undo point and will silently clobber an editor
session's unsaved-then-saved work. Acceptable for an explicit CLI action, but
worth a docstring line. `cli.py:572` reading `HTTPException.detail`
(`getattr(exc, "detail", None) or str(exc)`) works, though `str(detail)` will
print a Python list verbatim if a future helper raises `HTTPException(422, [...])`.

---

## Checked and found correct (what, and how)

* **No path saves or returns an audit-failing plan.** `run_autopilot` re-audits
  the assembled plan (`autopilot.py:360`) and raises `AutopilotError` before
  returning; `editor.py:288-290` maps it to 422 *before* `_write_plan`;
  `run.py:508-510` maps it to `RunError`; `cli.py:576` catches it. Confirmed by
  forcing a sha mismatch (`tests/test_autopilot.py:288`) and by
  `tests/test_editor.py::test_autopilot_returns_422_when_the_result_would_fail_audit`.
* **`plan.json` bytes unchanged on failure.** 409 (stale revision), 400 (mode
  off), 400 (invalid block), 400 (`run_ai` without command) and 422 are all
  asserted with `read_bytes() == original`, not just a status code
  (`tests/test_editor.py:465,477,489,503,553`). The 502 path (AI CLI failure,
  `routes.py:602`) also raises before `_write_plan` — verified by reading, **not**
  covered by a test.
* **Revision check ordering.** `editor.py:271-273` re-reads the plan with
  `_read(path)` and compares `body.revision` to the freshly computed digest
  *after* the read and *before* any write, inside `@exclusive_edit`. Same shape
  as `_candidate` (`editor.py:73-76`).
* **History archiving parity.** `save_editor` and the autopilot POST call the
  same `_write_plan` (`editor.py:213`); the only difference is
  `previous_revision` (`body.revision` vs the just-read `revision`), which are
  equal by the 409 check. Symlinked `history/` still 400s (`editor.py:222`).
* **`autopilot.json` atomic write.** `write_record` (`autopilot.py:402-415`)
  uses `mkstemp` in the target directory + `fsync` + `os.replace`, matching
  `_write_plan`. `allow_nan=False` cannot fire: every confidence path is
  `math.isfinite`-guarded (`autopilot.py:91,97`).
* **GET never reads a symlink.** `read_record` (`autopilot.py:420`) checks
  `path.is_symlink()` before reading and rejects a wrong `schema`.
* **Removal budget uses the audit's rule, strictly.** `autopilot.py:349`
  `(removed + span) / duration >= limit`; `audit.py:196`
  `total_cut / duration >= max_fraction`. Same operator, same numerator
  definition (`enabled and kind in ("cut","filler","repeat")` in both:
  `autopilot.py:345`, `audit.py:187`). Verified at the boundary: two 12.5 s
  fillers on a 100 s part with `max_removed_fraction = 0.25` → the second is
  demoted with rule `removal budget`, `removed_fraction = 0.125`.
* **`off` / `review` enable nothing.** `off` returns `working` untouched
  (`autopilot.py:259-265`, `tests/test_autopilot.py:95`); `review` intercepts
  every survivor at `autopilot.py:335` before `pending` is populated, so
  `enabled_ids` is empty.
* **The engine never disables.** `autopilot.py:356-358` is the only place items
  change, and it only ever sets `enabled: True`. Already-enabled items short-
  circuit at `:307` with rule `already enabled by human or earlier run`.
* **`approved` really means unanimous.** `ai_review.py:55`
  `decisions == {"approve"}` — one `reject` → `disputed`, any `error`,
  `unconfigured` or `abstain` in the set → `incomplete`, empty reviewer list →
  `incomplete`. So with the default `ai_require_unanimous: true` no failed or
  abstaining vote can produce an auto tier (verified: `consensus missing` +
  default flag → `review`). The hole is only the relaxed flag (H1).
* **Idempotence, including the hard case.** Ran three consecutive
  `run_autopilot` passes in mode `full` over a plan whose filler `[59, 61]` is
  carved by an AI suggestion `[60, 65]`: run 1 produces
  `keep-0001-a / filler-0001-a / ai-0001 / keep-0001-b`, runs 2 and 3 are
  byte-identical in `model_dump()` and identical in tiers. The dedupe path
  (`autopilot.py:170-182`) re-matches the item it created and reuses its id and
  consensus.
* **Merge functions preserve foreign items.** `merge_filler_items` partitions on
  `kind != "filler"` (`transcribe.py:487`) and `merge_repeat_items` on
  `kind != "repeat"` (`redundancy.py:161`); both re-emit `non_filler`/`non_repeat`
  unchanged, so `ai-NNNN` cuts and `protect` items survive a proposal rerun and
  are never duplicated. `keep_spans` filtering (`transcribe.py:481,517`) stops a
  filler from being re-proposed inside an AI cut.
* **`carve_for_cut` never touches a protect item.** `plan.py:113`
  `carveable = kind in ("keep","filler","repeat") or (kind == "cut" and not enabled)`.
  `save_plan`'s "refusing to discard protected regions" guard (`plan.py:84-88`)
  is therefore never triggered by an autopilot result.
* **`confidence` survives the editor round-trip.** `_dump_items`/`_dump_plan`
  strip it only when `None` (`editor.py:93,102`), `Draft.items: list[PlanItem]`
  parses it back, and the frontend uses object spreads rather than field-by-field
  reconstruction (`draft.ts:32,36,51`).
* **`run_ai=true` 409 mapping.** `generate_ai_suggestions` re-checks the
  fingerprint and the plan digest after the reviewers return (`routes.py:627-629`)
  and raises `HTTPException(409, "Audio, transcript or edit plan changed; ...")`.
  Under `@exclusive_edit` the plan cannot change mid-flight, so this only fires
  when the *audio or transcript* changed. It propagates unmodified and is
  indistinguishable from the stale-revision 409, whose message tells the user to
  reload — misleading, but the plan is untouched. Consider re-wrapping it with a
  distinct message.
* **Config validation.** All four fields validated, `AutopilotConfigError(ValueError)`,
  missing block → `AutopilotConfig()` defaults, non-mapping rejected
  (`config.py:190-225`). `AppConfig.__post_init__` (`config.py:73-74`) guarantees
  `config.autopilot` is never `None`, so `getattr(config, "autopilot", None) or
  AutopilotConfig()` in `autopilot.py:252` / `run.py:492` is belt-and-braces, not
  a live path.
* **Cache-key soundness.** `_hash_files(clean_wav, transcript_path)` is byte-for-
  byte the plan-fillers key (`run.py:398` vs `run.py:494`); `_cache_hit`
  (`run.py:168-178`) also compares `profile_sha256`, so flipping
  `autopilot.mode` in the profile busts the cache. It does **not** include the AI
  suggestion archive, so a suggest run performed after a pipeline run is not
  picked up until something else busts the key — spec-conformant
  (`AUTOPILOT-SPEC.md:156-158`), worth knowing.

---

## Test-effectiveness spot checks (3 required)

**1. Mutate `autopilot.py:300` — delete the rule-1 `protected` branch entirely.**
→ **RED.** `test_protected_region_rejects_an_overlapping_proposal:144` asserts
`_rules(record, "filler-0001") == ["protected"]`. With the branch gone the
candidate falls through to `audit_with`, `audit.py:174` reports
`item filler-0001: cut overlaps protected audio`, and the rule becomes
`invalid: item filler-0001: cut overlaps protected audio` → assertion fails.
The *outcome* (item not enabled) would still be safe thanks to the audit gate, so
the test is catching the rule and not just the safety property — which is what
you want. Effective.

**2. Mutate `autopilot.py:349` — change `>= limit` to `> limit`.**
→ **GREEN. Real gap.** `test_removal_budget_demotes_in_confidence_order:202-210`
uses two 15 s fillers on a 100 s part with `max_removed_fraction = 0.25`:
30 % is both `>` and `>=` the limit, so the mutant demotes identically. No test
places the running total *exactly* at the limit. Confirmed by construction: two
12.5 s fillers sum to exactly 25.0 %, which `>=` demotes and `>` would enable —
and the mutant would then be caught only by the final `audit_plan` raising
`AutopilotError`, i.e. as a crash rather than an assertion.
**Fix:** add a boundary case with `12.5 + 12.5 / 0.25` asserting the second is
`review` with rule `removal budget`.

**3. Mutate `autopilot.py:283` — `1.0 if consensus == "approved" else 0.5` → `1.0`.**
→ **RED.** `test_ai_cut_needs_unanimous_approval:219` asserts
`disputed.record["decisions"][0]["confidence"] == 0.5`. Effective. (Note this
pins the *record*, not behaviour — AI confidence only affects budget ordering,
never the tier, so the mutant is otherwise harmless.)

### Mock-only test (asked for separately)

`tests/test_editor.py::test_autopilot_with_fresh_ai_uses_the_review_pages_helper:604-628`
monkeypatches `editor_mod.generate_ai_suggestions` with a stub and asserts only
`calls == [(directory, "default")]` — the *arguments*, never the contract. The
stub returns `{"ok": True, "suggestions": [...]}`; the production helper's real
return shape, its 502 on `AISuggestError` (`routes.py:602`) and its 409 on a
changed fingerprint (`routes.py:627`) are never exercised through this endpoint.
If `generate_ai_suggestions` renamed `suggestions` or returned a list, this test
stays green while `editor.py:281` raises `KeyError` → HTTP 500.
**Fix:** add two cases that monkeypatch the helper to `raise HTTPException(502, ...)`
and `raise HTTPException(409, ...)`, asserting the status *and*
`plan.json` bytes unchanged — the same discipline the other five failure tests
already use.

Two smaller gaps in the same family: `tests/test_run.py:668-742` never exercises
`proposals_reran` (only `ran` → `cached`) and never puts an archived suggestion
in front of the run stage, so H2 and the run-stage AI path have no coverage at
all.

---

## Suggested order of fixes before commit

1. H2 (`run.py:650`) — one-line, silent data loss.
2. H1 (`autopilot.py:314` + `tests/test_autopilot.py:224` + example YAML).
3. M2 (rejected decisions for dropped AI candidates, backend + `ReviewQueue.tsx`).
4. M1 (padding-aware protect check), M3 (keyword-only `source_sha256`), M5 (drop
   `@exclusive_edit` from GET).
5. Test gaps: budget boundary, 502/409 endpoint paths, run stage with archived
   suggestions under a non-default profile.
6. Docs: `docs/API.md` endpoints, README command + profile-key rows.

M4 (declined proposals not persisted) is a design decision, not a bug fix —
raise it with the human before committing to a `declined` flag.
