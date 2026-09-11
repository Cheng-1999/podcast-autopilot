# Adversarial review — Splice engine (Part B backend), uncommitted working tree

Reviewer: fresh context, read-only. Repo `C:\Users\a8878\OneDrive\桌面\podcast-autopilot`,
working tree vs HEAD `daf8b36`. Contract: `docs\SPLICE-EDITORIAL-SPEC.md` Part B.
Implementer report reviewed but not trusted: `ops\reports\2026-09-11-splice-engine-part-b-backend.md`.

Verdict: **fix_first**. Three defects reach rendered audio or the user-facing contract.

## Verification performed

- `.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` → **712 passed, 1 failed in 201.64s**.
  The single failure is `tests/test_ai_suggest.py::test_boolean_timestamps_are_not_seconds`
  (`module 'podcast_autopilot.ai_suggest' has no attribute '_execute'`) — the other lane's
  pre-existing failure, unrelated to splice. Implementer's claim confirmed.
- Targeted: `tests/test_splice.py tests/test_splice_api.py tests/test_editor.py
  tests/test_apply_filler.py tests/test_reviewed_export.py tests/test_protection.py
  tests/test_restore_cuts.py tests/test_apply_gain_fades.py` → 140 passed.
- Six synthetic-PCM experiments (E1–E6 below), run against the real modules with real ffmpeg.

---

## Findings

### F1 — HIGH — room tone longer than 300 ms splices real speech into the join

`src/podcast_autopilot/splice.py:38` (`ROOM_TONE_S = 0.300`), `:203` (`_room_tone_candidate`
measures a **fixed** 300 ms window), consumed verbatim as a variable-length trim at
`src/podcast_autopilot/apply.py:221` (`atrim=start={start}:end={start + gap}`) and
`src/podcast_autopilot/server/editor.py:546`.

`gap` is `splice.gap_target_ms` (or a per-item `gap_ms`), clamped only to
`[gap_min_ms, gap_max_ms]` — default ceiling **400 ms**, documented as such in
`profiles/default.example.yaml`. Whenever `gap > 300 ms` the atrim runs past the window that
was actually measured quiet, and whatever follows it — usually speech — is inserted at the
join. `measure_joins` cannot catch it: `level_jump` compares 50 ms *before* the join against
50 ms *after* the tone, never the tone interior, so the join still scores 1.0 and never
appears in `listen`.

Repro (E3):

```
layout = speech..1.0 | room 1.0-1.35 | speech..2.0 | room 2.0-2.02 | speech..10.0
cut (2.02, 4.0); config gap_target_ms=400, gap_max_ms=400
-> join.gap_source='room_tone', gap_ms=400.0, room_tone_start=1.0
-> source[1.0 : 1.4] rms=3000.1, peak=12000  (room level is 60, speech level is 12000)
```

Fix: measure a window of length `gap` (or clamp `gap` to `ROOM_TONE_S` and tile the 300 ms
window to fill it); also guard `room_tone_start + gap <= duration`.

### F2 — MEDIUM — splice-preview refines against a budget the export does not have

`src/podcast_autopilot/splice.py:394` + `:417` — `only_ids` skips the joins it is not asked
about, but the removal budget (`:407-409`) is only decremented by joins that are actually
analysed, and `best_tone` (`:429-431`) is only scanned from the windows those joins decoded.
`server/editor.py:443` calls `analyze_joins(..., only_ids={target})` for every `mode: cut`
audition. The spec (Part B, "Render integration") requires the audition to equal the export.

Repro (E2):

```
cuts (2.4,2.8) and (5.4,5.8), max_removed_fraction=0.09, snap_window_ms=400
full analysis          -> cut-b refined (5.400, 5.800)   # cut-a already spent the budget
only_ids={"cut-b"}     -> cut-b refined (5.305, 5.800)
```

The audition and the `X-Splice-Refined-Start/End` headers advertise a 95 ms extension the
export will never make; the room-tone source can differ for the same reason.
`tests/test_splice_api.py:132` only exercises a single-cut plan, so this is untested.
Fix: analyse the whole plan and select the target join, or pre-spend the budget of every
earlier join before refining the target.

### F3 — MEDIUM — colliding refinements erase a segment and leave a join unmeasured

`src/podcast_autopilot/splice.py:751` (`refine_segments` drops the now zero/negative-length
segment) and `src/podcast_autopilot/apply.py:380-392` (`_record_output_times` then finds no
boundary matching that join). Each join's `_right_side` scan runs over the *source*, so it can
reach into the span the next cut removes; nothing clamps join N's refined end to join N+1's
refined start.

Repro (E1):

```
layout: speech..2.0 | room 2.0-2.30 | speech..3.0 | room 3.0-3.04 | speech..10.0
cuts (2.10,3.02) and (3.03,4.00), snap_window_ms=60
-> cut-a refined (2.0400, 3.03506)   output_time=None   # overlaps cut-b's requested span
-> cut-b refined (3.00006, 4.0000)   output_time=2.0275
```

The keep fragment [3.02, 3.03] is silently dropped; cut-a's receipt entry carries `score: null`
and no flags, so `GET .../joins` `listen` and the CLI table can never surface it. The render
does not crash and the budget stays conservative (the overlap is double-charged), but the
receipt is wrong about what was rendered.
Fix: after the per-join loop, clamp `refined[1]` to the next join's `refined[0]` (or merge
colliding joins into one `Join`).

### F4 — LOW — a malformed `splice:` block is a 500 on the endpoints that were not converted

The new helper `src/podcast_autopilot/server/editor.py:129` (`_profile_config`, maps the three
config errors to 400) is used only at `:169` and `:476`. Still raw `load_config`:
`editor.py:402` (`POST .../editor/preview`) and `editor.py:324`;
`server/routes.py:335,683,757` catch `AISuggestConfigError` only. Repro: put
`splice: {gap_min_ms: 300, gap_target_ms: 200}` in the active profile and
`POST /api/episodes/<ep>/parts/<p>/editor/preview` → 500, not 400.
Fix: call `_profile_config` at `editor.py:402` and add `SpliceConfigError` to the routes.py
`except` tuples.

### F5 — LOW — a per-item `gap_ms` override is clamped after the rule line claims it was honoured

`src/podcast_autopilot/splice.py:615-618`: `rules.append(f"gap target overridden to ...")` runs
before `target_ms = min(max(target_ms, cfg.gap_min_ms), cfg.gap_max_ms)`. `audit.py:145-152`
accepts 0–5000 ms; the profile clamp is [60, 400] by default. Repro: item
`splice: {gap_ms: 1000}` with defaults → rules say "overridden to 1000 ms", `join.gap_ms` ≤ 400.
Fix: clamp first, record the effective value (and say it was clamped).

### F6 — LOW — `room_tone: off` flags `gap_too_short` only below `gap_min_ms`

`src/podcast_autopilot/splice.py:660-661`. Rule 4 says flag whenever the gap is left short of
target with room tone off; the implementation only flags below `gap_min_ms`. Defensible
narrowing, but it is a deviation and `tests/test_splice.py:221` only covers the near-zero case.

### F7 — LOW (perf) — no whole-file decode, but ~2 ffmpeg spawns per join

Measured (E4, `decode_pcm_s16le_mono` instrumented): a 3600 s part with 200 three-second cuts →
**200 decode calls, 1400 s decoded total, max 7.0 s per call**. No whole-file decode anywhere:
`splice.py:421-428` windows every join, and `room_tone_window` (`:232`, bounded to 120 s) is not
called by `analyze_joins`. However `measure_joins` (`splice.py:786`) adds one more decode per
join, so a 200-cut export spawns ~400 ffmpeg processes; on Windows that is tens of seconds, not
the spec's "a few seconds". `server/editor.py:405` (`POST .../editor/preview`) now runs the full
`analyze_joins` on every preview click, paying the same per-join cost.

### Nit

`splice.py:352-355` — the `isinstance(override, dict)` branch of `_override` is unreachable:
`PlanItem.splice` is typed `SpliceOverride | None`, so pydantic coerces a dict before it arrives.

---

## Areas checked and found correct, with the method

| Area | How it was checked | Result |
|---|---|---|
| Rule 1 word guard, both sides, with a straddling word | E6: words end 2.10 / straddle 2.20–2.40 / start 2.55; cut (2.30, 2.50), snap 400 ms | refined (2.1000625, 2.550); rules name "the previous word" / "the next word". Never enters a kept word; the straddling word is correctly ignored as the floor (`splice.py:459`). |
| Rule 2 snap window + zero crossing | Re-read `tests/test_splice.py:90`; it verifies the sign change in the *source samples*, not just the reported delta | Correct. `_zero_crossing` (`splice.py:307`) is range-clamped by `low_allowed`/`high_allowed`, so it cannot cross a guard, and `join.refined = (min(...), max(...))` at `:697` prevents the refinement ever shrinking the approved span. |
| Rule 3 breath inside a protected region | E5: protect [2.10, 2.30] covering the left breath, `breath=keep_one`, snap 500 ms | Breath kept; rules: "start extension limited by a protected region", "left breath kept: removing it would cross a guard"; refined start 2.3000625 = protect end. |
| Rule 6 removal-budget arithmetic vs audit | Read `audit.py:210-232` against `splice.py:407-409` | Conservative in the right direction: audit charges *unpadded* filler/repeat spans, splice's `removed` uses the padded ones, and `BUDGET_EPSILON_S` covers audit's strict `>=`. `tests/test_splice.py:313` pins both. |
| Rule 6 protect re-check after refinement | `apply.py:352-354` runs the protected-region containment check on the **refined** segments | Correct — a refinement that somehow reached protected audio fails the render instead of shipping. |
| Rule 8 flags/score | `splice.py:791` keeps an already-set `gap_too_short`; `_PENALTIES` (`:52`) make `level_jump`/`click` alone drop below 0.6 | Matches the spec's "listen" threshold; `listen_joins` (`:841`) and the `listen` list in `routes.py:get_part_joins` agree. |
| Degenerate crossfade (segment < 2·xfade) | `apply.py:149-165` `_join_plan` | `max(0.001, min(base_d, prev/2, dur/2))` — the spec's 1 ms fallback; `base_d == 0` routes to `concat` (`_append_join`, `apply.py:229`), so a 0 ms plan keeps its butt join. |
| `apply_plan` back-compat | `splice.py:117-126` `splice_config()` returns `None` unless `config.splice` is a real `SpliceConfig` | `config=None` and the `SimpleNamespace` configs render byte-identically. **But see below** — with a real `AppConfig` the output *does* change. |
| Receipt additivity / old receipts | `receipts.py:77-79` only adds `joins` + `splice`; `joins=joins if joins else None` at `run.py:628` and `cli.py:137` | `export_freshness.check_export_receipt` still reports current/stale correctly (`tests/test_reviewed_export.py` green); `run.py:_receipt_joins` and `routes.py:get_part_joins` both treat a missing `joins` key as none / 404. |
| `POST .../editor/joins` gate | `editor.py:162` `@exclusive_edit` + `_candidate` (`editor.py:106-118`) → 409 on stale revision, 422 on duplicate ids / audit failure; nothing is written | Correct; `tests/test_splice_api.py:81` covers 409/422 and asserts `plan.json` bytes unchanged. |
| Plan byte-identity | `plan.py:113-131` `strip_optional_item_fields` drops `splice: null` and all-None overrides; `editor.py:121` reuses it | A plan with no override round-trips byte-identically. |

### Why the existing `apply_plan` duration assertions still pass

Not because the output is unchanged. `AppConfig()` now defaults to `SpliceConfig(enabled=True)`
(`config.py:80,88-89`), so **every caller that passes a real `AppConfig` now renders a different
file** — boundaries move into silence and the join crossfade becomes `crossfade_speech_ms`
(25 ms) instead of `render.crossfade_ms` (20 ms). The old tests survive because each of them
dodges the change:

- `tests/test_apply_gain_fades.py:49,198,212,230,252`, `tests/test_apply_filler.py:160,216,276`,
  `tests/test_restore_cuts.py:32,42,48` pass **no config** → `splice_config(None)` is `None`.
- `tests/test_protection.py:46` passes a `SimpleNamespace` → also `None`.
- `tests/test_reviewed_export.py:45` passes a real `AppConfig`, but sets
  `plan.render.crossfade_ms = 0` (so `splice.py:688` keeps the butt join) over a pure sine with
  no silence anywhere (so `available_left/right` are 0 and `refined == requested`).
- `tests/test_apply_filler.py:110` passes a real `AppConfig` but only asserts `duration < 5.9`,
  which stays true whether or not the boundary moves.

The behaviour change is intended by the spec but is asserted nowhere. A test that renders a plan
with a real `AppConfig` over audio that *does* have silence, and pins the resulting duration,
would be worth adding.

---

## Test-effectiveness spot checks (3)

1. **`tests/test_splice.py:90` `test_snap_moves_the_start_into_silence_and_lands_on_a_zero_crossing` — effective.**
   Break: make `_zero_crossing` (`splice.py:307`) return `target` unconditionally. Refined becomes
   (2.193, 2.407); the assertions at `:104-105` fail, and independently the source-sample check at
   `:109-112` (`samples[i-1] * samples[i] <= 0`) fails. It verifies the claim against the PCM, not
   against the module's own `rules` strings — the right shape of assertion.
2. **`tests/test_splice.py:165` `test_breath_policy_removes_exactly_one_breath[keep_one]` — effective.**
   Break: flip `splice.py:526` to `remove_right_breath = True`. Expected end 3.20 vs actual 3.35 →
   fails. A mutation that removes *both* breaths also fails the end assertion, so the parametrized
   trio really does pin "exactly one, and which one".
3. **`tests/test_splice.py:313` `test_the_removal_budget_caps_the_extension` — effective.**
   Break: set `BUDGET_EPSILON_S = 0` (`splice.py:46`). The budget becomes exactly 0.05 s, the
   extension reaches it, and the assertion at `:324`
   (`(refined[1]-refined[0])/duration < max_removed_fraction`) fails on the strict `<` that mirrors
   audit's strict `>=`. Removing the `take()` cap entirely fails the `extension <= 0.05` assert.

**Coverage gaps these checks expose:** no test has more than one join competing for the budget
with `only_ids` (F2), none uses a gap longer than `ROOM_TONE_S` (F1), and none places two cuts
closer together than the snap window (F3). All three defects live exactly in those gaps.

---

## Must fix before commit

1. **F1** — clamp/tile the room tone to the measured quiet window (`splice.py:203`, `apply.py:221`,
   `editor.py:546`). Silent speech injection into exported audio.
2. **F2** — make `analyze_joins(only_ids=…)` budget- and room-tone-equivalent to the full run
   (`splice.py:394,417,429`); the spec requires audition == export.
3. **F3** — clamp each join's refined end to the next join's refined start, so no segment is
   silently erased and no join loses its score (`splice.py:751`, `apply.py:380`).

Recommended but not blocking: F4 (500 → 400), F5 (misleading rule text), F6 (flag per spec), and
a duration-pinning test for `apply_plan` with a real `AppConfig` over audio with silence.
