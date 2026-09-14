# Lead session notes — 2026-09-10

## Commits
- b0422bf — agy T-0028 continuation, committed from session-start snapshot (513/219/tsc green).
- e5f6377 — fix(render): audit findings H1/H2/H4/M1/M3/M9 of b0422bf.
- 763219b — feat(autopilot): policy engine, endpoint, CLI, run stage.
- 3050821 — feat(editor): workspace, ReviewQueue, QCPanel, EditorTranscript, Overview.
- Combined tree verified before committing: pytest 580, vitest 267, e2e 6/6, tsc/build/impeccable clean.

## Visual polish queued (lead's own read of e2e screenshots)
- Native <audio controls> widget in the transport looks amateur: hide controls, custom play/pause + mono time; keep the element (e2e drives audio.play()).
- Merge the two header rows (title/part select + Undo/Redo/status/Save) into one.
- Shortcut legend: kbd chips (.kbd-hint) instead of a two-line mono paragraph.

## Running (2026-09-11)
- Adversarial reviews: backend autopilot (ops/reports/2026-09-11-review-autopilot-backend.md), editor frontend (ops/reports/2026-09-11-review-editor-frontend.md).
- Docs agent: PRO-EDITOR-ROADMAP.md, CHANGELOG.md, README.md from research report.

## Deferred fixes (after workflow releases these files)
- H3 AudioEditorPage.tsx: crossfade curve must participate in `dirty`, project backup, navigation guard (spec: include `render` in draft identity).
- M5 AudioEditorPage.tsx: docs promise A/B shortcuts → workspace agent adds Shift+A/Shift+B; verify docs match.
- M6 AudioEditorPage.tsx: `selectedItemId` never cleared when selection moves; clear on manual selection change.
- M7 server/editor.py: `SplicePreviewRequest.items` needs `max_length=20000` like Draft.
- M8 server/routes.py: QC endpoint holds `@exclusive_edit` for the whole scan → hash-check before/after already exists; drop the lock or make it short.
- M10 plan.py: `crossfade_curve` always emitted → strip when "tri" (default) so existing plan.json bytes/revisions are stable; or bump apply stage version deliberately.
- M4 docs/AUDIO-EDITOR.md: splice-preview API line documents nonexistent fields (`draft`, `cut_start_s`, `render`); real body is `{revision, cut_id|start+end, pre_roll_s, post_roll_s, mode, crossfade_ms, crossfade_curve, items}`.
- e2e: no coverage of audition buttons, inspector gain/fade, curve select → add to editor.e2e.ts.
- LOW: splice-preview `mode` string reflected into response header unvalidated → 422 on unknown mode; curve validation at apply boundary (allowlist in apply too); three conflicting pre-roll ranges (UI 0.1–10 step 0.5, docs 0.1–5, server clamp 0.1–10) → unify to 0.1–5.

## Next phases
1. Wait for workflow + fix agent. Run full pytest/vitest/tsc/build/e2e.
2. Adversarial review of the new autopilot + workspace (fresh opus), then fix round including deferred list.
3. Commit in order: fix(b0422bf audit) → feat(autopilot engine) → feat(editor workspace) → docs.
4. Update README/API.md/PRO-EDITOR-ROADMAP.md from research report.

## 2026-09-11 later — Part B / Part A (docs/SPLICE-EDITORIAL-SPEC.md)
- User asked: AI analyzes the text, marks keep/remove, human approves marks, auto edit "sounds right". Built in sequence: B (splice engine) then A (editorial pass).
- Workflow wf_b57b5d1d-5aa: B backend ∥ B frontend → reviews → fixes. After it: full verification, EP5 live check (audition a cut, inspect Join strip + QC Joins), commit.
- Then Part A workflow with the same shape. Then docs/roadmap/changelog update and ledger.
- 2026-09-11 result: Part B (df519b2/b2cd584) and Part A (afba1fe/bc415a6) committed. EP5 real editorial run: 4m48s, 137 marks, 61 dropped (60 tighten "no silence longer than target_ms" → follow-up: tighten conversion too strict or silence_db -45 too low for this recording; check target_ms vs measured pauses). Queue shows candidates after the 8766 server restart.
- 2026-09-12: Part C (docs/PART-C-SPEC.md) workflow running: C1 async render jobs, C2 tighten recovery, C3 mute mode, C4 honest benchmark, C5 cut-list export. After it: full verification, EP5 live check (preview job + cancel, export job → QC current, cutlist download), commit per slice, README/CHANGELOG/roadmap update. User kept ai_suggest.timeout_s 600; backup removed.
- 2026-09-12 result: Part C committed (bbc5489 / f2a8888 / 5401e70). EP5 live: preview async + cancel clean; export 49 s, QC current, cut-0002 flagged click (real finding); EDL ok. Observed: preview first progress tick ~40 s while pytest ran concurrently — re-observe on a quiet machine. Next candidates: FCPXML export, per-join decode clustering, human-scored corpus from real Queue decisions (`corpus export` now exists), loudness presets, dual-mono compensation, server-persisted undo.
- 2026-09-12 Part D (docs/PART-D-SPEC.md) workflow running: D1 join guard, D2 loudness presets/dual-mono, D3 cross-session undo, D4 loudness meter, D5 perf, D6 status. After: verification, EP5 check (autopilot with guard, loudness meter on export, undo after reload), commits, docs.
- 2026-09-13: fa7843c search navigation. Part E (docs/PART-E-SPEC.md) running: E1 cut absorption, E2 episode splits. After: verification, EP5 check (two-episode split assembled for real), commits, docs (README/CHANGELOG/ROADMAP).
- 2026-09-13/14: Part E committed (0dcee05 / 1cd54f7 / 4ae7d2d). INCIDENT: profile edit → whole-file profile sha → full rerun → plan-pauses overwrote the human plan (recovered from editor-history/c1f41e22). Part F fix committed 1899d91 (merge+archive, per-stage fingerprints, cache rekey, plan/evidence migrate, clean deterministic); review found 3 high (carved keeps, unsafe rekey, mute→cut) all fixed. EP5: two episodes rendered (ep09 32:44, ep10 33:13); AI evidence migrated. EP5 needs one more `run` (~8 min, apply+assemble) to be fully cached after the fingerprint fixes.
- Lesson: never edit profiles/default.yaml on a project with curated plans without first running `cache rekey`/checking `run --dry-run`; and never trust a pipeline stage that rewrites plan.json without archiving.
