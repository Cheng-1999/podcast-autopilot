# Part E: cuts that absorb smaller cuts, and splitting one recording into several episodes

Status: contract for concurrent implementation. Date: 2026-09-13. Owner: lead session.
Builds on the earlier specs (AUTOPILOT, SPLICE-EDITORIAL, PART-C, PART-D). HEAD at writing: fa7843c.
Baseline: pytest 970 (+1 skipped), vitest 444, Playwright 8/8, tsc/eslint(0)/build/impeccable clean.
Ownership, reporting and verification rules unchanged (backend: `src/**`, `tests/**`, `docs/API.md`,
`docs/AUDIO-QC.md`, `examples/episode.example.yaml`, `profiles/*.example.yaml`; frontend: `web/**`,
`docs/AUDIO-EDITOR.md` outside `## API`). Never `git commit`.

---

## E1 — A new cut absorbs the enabled cuts it covers

### Problem
`cutSelection` (web/src/editor/draft.ts:62) and the manual-cut endpoint refuse any range that overlaps an
enabled cut or fade ("此範圍與既有剪輯或淡化重疊"). On a real part nearly every 30 s span contains a pause
cut, so a larger removal is impossible without first restoring every small cut inside it.

### Rule (identical on both sides)
Given a new removal [s, e] (mode cut or mute):
- enabled `protect` overlap → still refused (`protected`).
- `fade` overlap → still refused (`overlap`, fades are not removals).
- enabled `cut` fully inside [s, e] → removed from the plan (the new cut supersedes it); its id is recorded
  in the new item's `reason` suffix `absorbs: <ids>` and in the undo step (one `change()`).
- enabled `cut` partially overlapping → trimmed to the part outside [s, e] (start or end moved); a cut that
  would be left shorter than 10 ms is absorbed instead.
- enabled `filler`/`repeat` inside [s, e] → left in place but disabled (they are annotations nested in
  keeps; audit requires them inside a keep span, so they are re-parented by the normal carving) — if a
  proposal would end up outside every keep span, drop it with a rule in the result.
- disabled cuts inside the range are removed (their audio is already covered).
- a `mute` new item never absorbs anything: it needs the timing to stay, so overlap with an enabled cut
  is still refused (`overlap`) — muting inside a removed span is meaningless.
Backend: `plan.carve_for_cut` (and `routes._carve_manual_cut`) implements the same absorption; the audit
stays the gate. Frontend: `draft.absorbCut(items, range, id, reason, mode)` used by `cutSelection`; the
error message for the remaining refusals is unchanged; the toast/status names absorbed cuts
("Cut absorbs 3 smaller cuts"). Undo restores everything in one step.
Tests: absorb inside / trim partial / 10 ms rule / fade refused / protect refused / mute refused / proposals
disabled / undo one step; endpoint parity test (same input → same items on both sides).

## E2 — Episode splitting

### Model
Edit the recording once; then mark where episodes begin. `EditPlan.splits: list[SplitPoint]` (optional,
default empty, ignored by older readers):
```json
{"id": "split-0001", "at": 1980.25, "title": "EP10 券商與投行", "episode": 10}
```
`at` is source time; the first episode starts at 0 with the manifest's own `episode`/`title`; each split
starts a new episode at `at` and runs to the next split or the end. Splits must be strictly increasing,
inside (0, duration), not inside an enabled cut/mute or protected region (audit error names the item), and
at least 30 s apart. `save_plan` keeps them; the editor Draft carries them like `render`.

### Rendering
- `apply` renders the whole edited part as today (one `<part>.edited.wav`, one receipt with joins).
- `assemble` gains split awareness. `run.render_episode_splits(...)`: for each episode range in source
  time, compute the edited-time range from the receipt's segment map (the renderer already knows each
  kept segment's source → output offsets; expose them in the receipt as `segments: [{source_start,
  source_end, output_start, output_end}]` — add this to the receipt if not present), cut the edited WAV
  at those output times (sample-accurate `atrim`, 5 ms fades at the ends), and assemble each with the
  manifest's intro/outro/BGM and the chapters that fall inside its range (chapter starts re-based to the
  episode's own timeline; a chapter at exactly the split point starts the new episode). Outputs:
  `out/<ep>/ep<NN>/ep<NN>.mp3` per episode number (the manifest's number for the first, each split's
  `episode` after), each with its own receipt, chapters.json and ID3 tags (title from the split).
  Multi-part manifests: splits are per part and are applied in part order; a split in part 2 starts a
  new episode after part 1's content — keep the arithmetic in one helper with tests.
- `assemble` stage cache key includes the splits; RUN_REPORT lists every episode produced.
- Deliverables API lists `episodes: [{episode, title, mp3, receipt, chapters_json, duration}]` in
  addition to the existing fields; the existing `final_mp3` points at the first episode for compatibility.
- CLI: `python -m podcast_autopilot splits <episode.yaml> [--part] --at 33:00 --title ... --episode 10`
  adds a split through the same validation and `save_plan_with_history`; `--list` prints them.
- HTTP: splits ride along in the editor Draft (`PUT .../editor` and draft backups): `{revision, items,
  render, splits}`; validation errors 422 name the split.

### Editor
- New inspector tab **Episodes** (between Edits and AI): list of episodes derived from the splits
  (number, title, source range, edited duration from the last receipt's segment map when available),
  `Add split at playhead` (dialog-free: inserts with the next episode number and an empty title to edit
  inline), inline title/number edit, `Remove`, `Seek`. Splits render on the overview minimap and detail
  timeline as a white dashed vertical rule with the episode number, and in the transcript as a titled
  rule (reuse the structure rule style with a distinct class `.tx-split`). All undoable (splits live in
  the same history as items: make `History.present` a `{items, splits}` pair or keep a parallel stack —
  choose one, keep `change/undo/redo` semantics and the dirty/backup/guard logic covering splits).
- Editorial block: each structure row gets `Split here`.
- Deliverables page: one row per episode with its MP3, chapters and receipt.
- Playwright: add a split at 30 s in the 60 s mock, see two episodes, undo, redo, save carries `splits`,
  the mocked deliverables show two rows.

### Tests (backend)
split validation (order, spacing, inside cut/protect, bounds); receipt segment map correctness against a
rendered two-cut plan; edited-time mapping for a split that falls inside a removed span (snaps to the
next kept sample) and one inside a kept span; chapters re-based per episode; multi-part arithmetic;
assemble produces N MP3s with correct durations (±50 ms), tags and chapters; cache key changes with
splits; deliverables lists episodes; CLI add/list/exit codes; plan round trip keeps splits and older
plans load with `splits: []`.

---

## Sequencing
One workflow: backend lane E1 then E2; frontend lane E1 then E2 against the shapes above. Fresh-context
adversarial review per lane, fix round, lead verification on EP5 (a two-episode split assembled for
real), commits per slice.
