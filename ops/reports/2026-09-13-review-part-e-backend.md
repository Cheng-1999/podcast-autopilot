# Adversarial review — Part E backend (E1 absorption + E2 episode splitting)

Reviewer: fresh-context Claude session. Date: 2026-09-13.
Target: uncommitted working tree vs HEAD `fa7843c`. Contract: `docs/PART-E-SPEC.md`.
Strictly read-only: no repo file created/modified/deleted except this report; no git state changed.

Test runs (all green, so every finding below is a gap the suite does **not** catch):

```
tests/test_absorb_cuts.py tests/test_splits.py            51 passed
tests/test_plan.py test_autopilot.py test_cli.py test_editor.py  198 passed
tests/test_server.py test_server_media.py test_run.py      89 passed (6:01)
```

**Verdict: fix_first.** Two defects write state the product cannot recover from
(a plan the editor can never save again; two episodes silently overwriting one
MP3). Everything else is medium/low and could ship, but #1 and #2 must not.

---

## Findings

### 1. HIGH — absorbing a cut twice produces duplicate item ids, and the plan it saves can never be saved again

`src/podcast_autopilot/plan.py:352`

When a new removal sits *inside* an older cut, both remnants survive: the head
keeps the original id and the tail is renamed `<id>-b`. Do it twice on the same
cut and the second head-split emits `<id>-b` again, colliding with the first
tail. `audit_plan` has **no** duplicate-item-id check (only
`audit.py:70` for splits), so `POST .../plan/cuts` returns 200 and writes the
plan. From then on every `PUT .../editor` and every draft backup is refused
with `Edit identifiers must be unique.` (`server/editor.py:197`, `:401`) — the
part is locked out of the editor until a human hand-edits `plan.json`.

Fix: derive remnant ids from ids already present (e.g. `f"{item.id}-b{n}"`
with `n` the first free suffix), and add a duplicate-item-id check to
`audit_plan` so the gate is fail-closed.

Repro (verified):

```
.\.venv\Scripts\python.exe -c "from podcast_autopilot.plan import PlanItem, absorb_for_cut; items=[PlanItem(id='keep-0001',kind='keep',start=0,end=10,reason='k'),PlanItem(id='cut-0001',kind='cut',start=10,end=40,reason='p'),PlanItem(id='keep-0002',kind='keep',start=40,end=60,reason='k')]; a=absorb_for_cut(items,30,32).items; b=absorb_for_cut(a,15,17).items; print([i.id for i in b])"
# ['keep-0001', 'cut-0001', 'cut-0001-b', 'cut-0001-b', 'keep-0002']   <-- duplicate
```

### 2. HIGH — two episodes may claim the same number, and the second silently overwrites the first

`src/podcast_autopilot/run.py:847` (and `audit.split_errors`, which never checks it)

`SplitPoint.episode` is free-form; nothing rejects a split whose `episode`
equals the manifest's own number (or another split's, or an auto-assigned one).
`episode_ranges` then returns two ranges with the same number, both of which
resolve to `out/<ep>/ep09/ep09.mp3`. `render_episode_splits` writes the first,
then overwrites it with the second; `RUN_REPORT.md` lists two rows pointing at
one file; `expected` in the cache check contains the same path twice, so the
next run is a false cache hit. No error anywhere.

Fix: in `audit.split_errors`, reject a split whose resolved episode number
collides with the manifest's number or with another split's (the resolution
rule is already in `episode_ranges`; lift it into a shared helper).

Repro (verified):

```
.\.venv\Scripts\python.exe -c "from pathlib import Path; from podcast_autopilot import run as r; from podcast_autopilot.assemble import EpisodeManifest; from podcast_autopilot.plan import SplitPoint; m=EpisodeManifest.model_validate({'title':'T','episode':9,'parts':['p.wav']}); s=[{'source_start':0,'source_end':600,'output_start':0,'output_end':600}]; p=r.PartSplits(stem='p',edited_wav=Path('p.edited.wav'),segments=s,splits=[SplitPoint(id='split-0001',at=200,episode=9)],edited_duration=600); print([f'ep{x.episode:02d}' for x in r.episode_ranges(m,[p])])"
# ['ep09', 'ep09']
```

### 3. MEDIUM — chapters are selected on the wrong timeline (intro duration and inter-part gaps ignored)

`src/podcast_autopilot/run.py:877` (`rebase_chapters`), fed by `run.py:839`

Manifest chapter times are on the **final assembled** timeline — `assemble.py`
parses them raw and bounds them against the final duration, which is
`intro + parts + gaps + outro` (`assemble.py:481,536`, `_crossfade_join` docstring).
`episode_ranges` builds a *programme* timeline of the edited parts laid end to
end: no intro, and no `ROOM_TONE_GAP_S = 0.5` between parts. `rebase_chapters`
compares the first against the second.

The rebased *value* (`at - start`) happens to be correct, but the **selection
window** is off by the intro length `L` (and by `0.5 s` per preceding part
boundary): every chapter whose manifest time lands in `[P1, P1+L)` is assigned
to the episode *after* the split instead of before it, and placed inside that
episode's intro. With a typical 10–15 s intro that is a 10–15 s window at every
boundary. Invisible to the suite: no split test uses `intro`, `outro` or `bgm`
(`tests/test_splits.py` `_manifest()` sets none; `tests/test_run.py::_make_episode`
sets none).

Fix: offset the programme timeline by the intro duration and by
`ROOM_TONE_GAP_S` per preceding part boundary before comparing chapters (and
add a split test with an intro).

Repro: manifest with a 10 s intro, one 120 s part, split at 60 s, chapter
`"01:05"` (= programme 55 s, i.e. episode 1). It is assigned to episode 2 at
5.0 s, inside episode 2's intro.

### 4. MEDIUM — adding or moving a split re-renders every edited WAV

`src/podcast_autopilot/run.py:619` (`key = _hash_files(plan_path, clean_wav)`)

Splits live in `plan.json`, so touching one changes the apply-stage cache key
and the whole part is re-rendered — minutes of ffmpeg — even though the design
guarantees (and `test_the_edited_render_is_byte_identical_with_and_without_splits`
asserts) the output is byte-identical. `test_run_episode_renders_one_mp3_per_split...`
even re-renders and then asserts the bytes match, so the suite documents the
waste rather than catching it.

Fix: key the apply stage on the plan document with `splits` removed (the same
projection `plan_document` already performs), not on the raw file bytes.

Repro: run an episode, add a split with `python -m podcast_autopilot splits`,
re-run — the `apply` stage reports `ran`, not `cached`.

### 5. MEDIUM — restoring a saved version returns the *current* splits, not that version's

`src/podcast_autopilot/server/editor.py:379,383`

For a real history version (`drafts=False`), `candidate` is built by
`_candidate(path, audio, Draft(revision=..., items=archived.items))`, whose
`body.splits is None` branch keeps the **live** plan's splits. So the `splits`
the endpoint returns are today's, while the comment above it says "restoring a
version that predates an episode boundary has to restore the boundary too".
Worse, `_candidate` runs `audit_plan`: if the archived item set puts a cut where
a current split sits, the restore fails with `422 split-0001: ... is inside
removed item cut-00NN` — an error about a split the user is not restoring.
`tests/test_editor.py::test_draft_backups_carry_splits` only covers the
`drafts=True` path, where `archived` is used directly.

Fix: use `archived.splits` for the non-draft path too (or drop `splits` from
the response and say so), and decide deliberately which side wins.

Repro: save a plan with a split at 40 s, save a later revision with a cut over
40 s, then `GET .../history/<first version>` → 422 naming the split.

### 6. MEDIUM — a `mute` still absorbs *disabled* cuts, against the spec

`src/podcast_autopilot/plan.py:309,315`

Spec (`PART-E-SPEC.md:31`): "a `mute` new item never absorbs anything". The
refusal is gated on `live_cuts`, which filters `it.enabled`. A mute drawn over
a **disabled** cut falls through to the absorption loop and deletes it (the
loop treats enabled and disabled cuts identically, `plan.py:338-357`). The
audio is not removed by a mute, so the user loses a restorable cut for nothing.
`tests/test_absorb_cuts.py::test_a_mute_never_absorbs_and_is_refused_over_an_enabled_cut`
only uses enabled cuts.

Fix: `if mode == "mute"`, take the non-absorbing `_carve` path whenever any
cut (enabled or not) overlaps.

Repro: `absorb_for_cut([keep 0-10, cut 10-10.4 enabled=False, keep 10.4-120], 5, 30, mode="mute").absorbed == ['cut-0001']`.

### 7. MEDIUM — AI-suggestion validity and autopilot folding now disagree

`src/podcast_autopilot/server/routes.py:544,645`

`_carve_manual_cut` is aliased to `carve_for_cut`, which now absorbs. So
`_audit_candidates` marks an AI candidate that overlaps an enabled cut
`valid: true` (the overlapping cuts are absorbed before the audit runs), while
`autopilot._fold_suggestions` still drops it with rule
`"overlaps an existing cut or fade"` (`autopilot.py:257`). The Review queue
offers a suggestion the autopilot will silently refuse, and the suggestion's
archived record no longer records that accepting it deletes N existing cuts.
Not covered by any test in the diff.

Fix: either teach the fold the same absorption rule, or keep
`_audit_candidates` on the non-absorbing carve and surface absorption only at
the manual-cut endpoint. Decide one and state it in `docs/ADR`/API.md.

### 8. LOW — the manual-cut response is not enough to undo in one step

`src/podcast_autopilot/server/routes.py:598-607`

`absorbed` / `trimmed` / `dropped_proposals` are **ids only**. A client that
did not compute the absorption itself cannot restore a trimmed cut's original
`start`/`end` or a dropped proposal at all. The spec's "undo restores
everything in one step" is met only by the frontend, which recomputes locally
(`draft.absorbCut`). Fix: return the pre-carve items for the ids it names, or
document that undo is a client-side responsibility.

### 9. LOW — a legacy part without a segment map uses source time as edited time

`src/podcast_autopilot/run.py:838`, `run.py:794`

`episode_ranges` falls back to `float(split.at)` when `part.segments` is empty,
i.e. a **source** time used directly as an edited offset — wrong by the total
removed duration on any real edit. Reachable whenever the receipt predates
Part E2 and `apply` did not re-run. `get_deliverables` also calls
`read_part_splits(part_dir, edited)` with `config=None` on every request, so
each call may shell out to ffprobe per part. Fix: treat a missing segment map
as "cannot split" (skip splits, warn) rather than guessing, and cache the probe.

### 10. LOW — stale `ep<NN>` directories are never cleaned

Removing or renumbering a split leaves the previous episode's `ep<NN>/` on
disk. `deliverables` and `RUN_REPORT` only list the current ranges, so the
orphan is invisible but still published by `/api/media/`. Fix: prune episode
directories not in the current range set during assemble.

---

## Areas checked and found sound (method)

- **E1 rule-by-rule vs `PART-E-SPEC.md:19-36`**: read `absorb_for_cut`
  (`plan.py:288-370`) line by line against the spec list. Enabled cut inside →
  removed and id recorded (`routes.py:577-579` appends `absorbs: <ids>` to
  `reason`); partial → trimmed; `<10 ms` remnant absorbed
  (`MIN_CUT_REMNANT_S = 0.010`); fade refused as `overlap`; enabled protect
  refused as `protected`; disabled cut removed; proposal with no audio left
  dropped with a rule. All match except #6 above.
- **Audit is still the gate**: `absorb_for_cut` never raises; refusals return
  the pre-absorption `_carve` output and let `audit_plan` produce the error
  (`plan.py:317-319`), and `routes.add_manual_cut` saves only on `result.ok`.
  Verified the refused path leaves `plan.json` untouched
  (`test_add_manual_cut_persists_and_rejects_overlap`, run green).
- **Disabled fade / disabled protect handling**: cross-checked against
  `audit.py:237-247` (overlap is checked for *all* partition items regardless
  of `enabled`; the protect rule only considers enabled protects). The carve's
  enabled-filtering matches the audit in both cases — no divergence.
- **`autopilot._fold_suggestions`** (the other `carve_for_cut` caller):
  it rejects any cut/fade overlap *before* carving (`autopilot.py:257`), so the
  new absorbing behaviour is unreachable there. No regression.
- **Segment-map arithmetic**: compared `segment_map` (`apply.py:295-332`) term
  by term with `_output_duration` (`apply.py:278-293`) and `_join_output_times`
  (`apply.py:181-193`) — the accumulation is identical, so the last row's
  `output_end` is the file duration by construction, confirmed against a real
  render in `test_the_segment_map_matches_the_rendered_file`.
- **`output_time_for_source`**: snap-forward, pass-through, and both clamps are
  covered by tests and re-read; the `min(offset, span)` clamp only bites inside
  a crossfade (≤ 20 ms), well inside the ±50 ms acceptance tolerance.
- **Plan round trip / old plans**: `plan_document` drops empty `splits` and
  `episode: null` (`plan.py:197-203`); `tests/test_plan.py::_legacy_plan` and
  `test_an_older_plan_without_splits_loads_with_an_empty_list_and_round_trips`
  pin byte identity. Re-ran `tests/test_plan.py` green.
- **Apply byte-identity with/without splits**: `apply.py` never reads `splits`;
  `test_the_edited_render_is_byte_identical_with_and_without_splits` compares
  actual bytes of two real renders. Sound (but see #4 for the cache cost).
- **Assemble cache key**: `_assemble_cache_key` (`run.py:156-165`) returns the
  pre-E2 key verbatim when no part carries a split, and mixes
  `splits_fingerprint` in otherwise; `test_the_assemble_cache_key_changes_when_a_split_moves`
  asserts both halves including the legacy equality.
- **CLI `splits`**: read `cli.py:836-928`. Uses the same `audit_plan` gate and
  `save_plan_with_history`, exits 1 on unknown part / missing `--at` /
  unparseable timecode / unrun part / audit error, id allocation skips taken
  ids, output sorted by `at`. Covered by five tests in `tests/test_cli.py`,
  run green.
- **Split validation**: `audit.split_errors` (`audit.py:48-95`) checks order,
  30 s spacing, `(0, duration)` bounds, duplicate id, non-finite `at`, negative
  `episode`, inside enabled cut/mute (naming the item), inside enabled protect.
  Half-open `[start, end)` convention matches the rest of the plan. Only the
  episode-number collision (#2) is missing.
- **Deliverables**: `episode_root` is bound at `routes.py:1527` before the new
  loop; `final_mp3`/`chapters_json`/`receipt` fall back to the legacy paths
  when `episodes` is empty; `duration` is read defensively. Covered by
  `test_server_media.py` (run green).

---

## Test-effectiveness spot checks (3)

1. **`tests/test_server.py::test_manual_cut_endpoint_and_carve_produce_the_same_items`** —
   *weak; does not test what its name claims.* It picks
   `start, end` strictly **inside a `keep` item**. Cuts and keeps are partition
   kinds that `audit_plan` forces to be non-overlapping, so no cut can overlap
   that range: `absorbed` and `trimmed` are provably always `[]`, and the
   absorption branch is never exercised by the "endpoint parity" acceptance
   test. It also builds `expected` by calling `absorb_for_cut` — the function
   under test — so it can only catch wiring drift (id/reason/sort), not a wrong
   rule. It would still fail if the endpoint stopped appending
   `absorbs: <ids>` or stopped sorting. Verdict: keep it, but add a case whose
   range covers at least two enabled pause cuts.

2. **`tests/test_splits.py::test_the_segment_map_matches_the_rendered_file`** —
   *genuinely effective for totals, loose per row.* It renders with real ffmpeg
   and asserts `rows[-1]["output_end"] ≈ probed duration (±10 ms)`, which
   catches any accumulation error. But the per-row assertions are only
   "monotonic, overlap in `[0, 0.05]`": charging `d_right` to the previous
   segment instead of the following one shifts every intermediate
   `output_start` by up to the crossfade (20 ms) and still passes, which would
   silently bias `output_time_for_source`. Verdict: effective as a regression
   net for total length; add one assertion pinning `rows[1]["output_start"]` to
   an exact expected number.

3. **`tests/test_absorb_cuts.py::test_carve_for_cut_is_absorb_for_cut_without_the_report`** —
   *tautological, delete or replace.* `carve_for_cut` is a one-line delegation
   to `absorb_for_cut(...).items` (`plan.py:391`), and
   `_carve_manual_cut is carve_for_cut` is an assignment two lines long
   (`routes.py:544`). Both assertions are true by construction and cannot fail
   for any behavioural change. Contrast with the rest of the file, which is
   strong: `test_a_remnant_shorter_than_ten_milliseconds_is_absorbed_instead_of_trimmed`
   pins both sides of the 10 ms boundary, and
   `test_a_protected_region_in_the_way_is_still_refused` follows through to the
   actual `audit_plan` verdict rather than stopping at the carve result.

---

## Must-fix before commit

1. Duplicate `<id>-b` remnant ids (`plan.py:352`) + add a duplicate-item-id
   check to `audit_plan`.
2. Duplicate episode numbers overwriting one MP3 — reject in
   `audit.split_errors` (`run.py:847`).
3. Chapter selection on the wrong timeline: account for intro duration and
   `ROOM_TONE_GAP_S` in `rebase_chapters` / `episode_ranges`, plus a split test
   with an intro (`run.py:839,877`).
4. `mute` must not absorb disabled cuts (`plan.py:315`).
5. Decide and align AI-candidate validation vs `autopilot._fold_suggestions`
   (`routes.py:645` vs `autopilot.py:257`).
6. `load_history` splits: restore the archived version's, or stop returning
   them (`editor.py:379-384`).

Recommended but not blocking: #4 apply-cache key, #8 undo payload, #9 legacy
segment-map fallback, #10 stale episode directories, and the three test
improvements above.
