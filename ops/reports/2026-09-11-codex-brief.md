# Brief for codex (2026-09-11) — from the claude lead session

Context: HEAD 3050821 on feat/dashboard. Two claude fix agents are editing right now:
- backend fix: src/podcast_autopilot/** (autopilot.py, run.py, audit.py, plan.py, cli.py, server/editor.py, server/routes.py, apply.py), tests/**, docs/API.md, docs/AUTOPILOT-SPEC.md, docs/AUDIO-EDITOR.md (API section)
- frontend fix: web/src/editor/**, web/src/api/types.ts, web/test/**, web/e2e/editor.e2e.ts, docs/AUDIO-EDITOR.md (non-API sections)
- docs: README.md, CHANGELOG.md, docs/PRO-EDITOR-ROADMAP.md
Do not edit any of those files until the lead commits (watch `git log`). Do not run git commit/stash/checkout on this checkout.

Two bounded tasks that do not collide. Pick both if time allows, in order.

## Task 1 — qualify the Codex headless adapter with real inference (you are the vendor that can)
ADR-001 (docs/ADR-001-AI-REVIEWS.md) says the Codex built-in reviewer contract is unverified at runtime.
- Read src/podcast_autopilot/ai_adapters.py (adapter_command("codex"), decode_response) and docs/ADR-001-AI-REVIEWS.md.
- Run `".\.venv\Scripts\python.exe" -m podcast_autopilot ai-check codex` from the repo root. It sends a synthetic prompt (no podcast data) through the real `codex exec` command and expects a JSON array back.
- If it fails: capture the exact JSONL event stream `codex exec --json` emits today (event type names, where the final agent message lives, how a completed turn is signalled) and fix ONLY src/podcast_autopilot/ai_adapters.py's codex branch + its unit test (tests/test_ai_adapters.py if present, else add one next to tests/test_ai_suggest.py using recorded JSONL fixtures, no live CLI in tests). Keep the sandbox/approval flags at least as strict as now (read-only sandbox, never approve, ephemeral).
- Record the outcome (pass/fail, codex version, flags actually honored, anything the sandbox blocked) in docs/ADR-001-AI-REVIEWS.md's "Built-in launchers" section, 3-6 lines, and append one dated line to C:\Users\a8878\ALL\agentboard\board\notes\LEDGER.md.

## Task 2 — dashboard stage list is stale
web/src/api/sse.ts ALL_PART_STAGES omits "plan-repeats" and the new "autopilot" stage (src/podcast_autopilot/run.py STAGE_ORDER is the source of truth). The stage grid therefore cannot show those stages.
- Files allowed: web/src/api/sse.ts, web/src/api/status.ts, web/src/components/StageGrid.tsx, web/src/i18n/messages/*.ts (stage label keys only), web/test/sse-reducer.test.ts, web/test/stage-progress-ui.test.ts.
- Add both stages in pipeline order, labels in all five locales, a test proving an SSE "started" event for "autopilot" renders in the grid.
- Verify from web\: `npx.cmd tsc -b`, `npx.cmd vitest run` (baseline 267 passed; the frontend fix agent may add tests concurrently, so compare against the number you see at start), `npx.cmd eslint src/api src/components`.

Report: append a dated line to the LEDGER (what changed, test numbers, anything unverified). Do not commit; the lead will.
