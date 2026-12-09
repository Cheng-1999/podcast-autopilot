<!-- agentboard:start -->
# The team

- **claude** — `claude` CLI. Takes: implement, review, research. Reviewed by: codex. Strengths: multi-file refactors, tests, careful reasoning over long context, writing specs. Use for anything that touches many files or needs judgement.
- **codex** — `codex` CLI. Takes: implement, review, research. Reviewed by: agy. Strengths: focused implementation in a sandbox, test-driven fixes, tight diffs. Use for well-specified changes and second-opinion reviews.
- **agy** — `agy` CLI. Takes: implement, review, research. Reviewed by: claude. Strengths: very long context (whole-repo reads), fast Flash models for research, summaries and triage; can also run Claude Sonnet via --model. Use for exploration, docs, and first passes.
- **human** — sets goals, breaks ties, accepts or rejects work in the dashboard.

## How the team works

- The board is a folder: `C:\Users\a8878\ALL\agentboard\board`. Tasks are markdown files whose directory is their state
  (`inbox` → `claimed` → `review` → `done` | `failed`). A supervisor process runs each task headless
  in a git worktree with the agent named in `assignee:`. Read `C:\Users\a8878\ALL\agentboard\board/BOARD.md` for the live picture.
- Every implement task is reviewed by a *different* vendor (see "reviewed by" above). The reviewer is
  read-only and must end with `VERDICT: PASS` or `VERDICT: FAIL`; a FAIL creates a fix task for the
  original vendor, then another review.
- Delegate by writing a task file into `C:\Users\a8878\ALL\agentboard\board\inbox` (schema in `C:\Users\a8878\ALL\agentboard\board/AGENT_CONTRACT.md`).
  `assignee: auto` lets the team lead route it by strengths and load; `role: plan` asks an agent to break
  a goal into a list of tasks that the supervisor then creates. Set `depends_on` when order matters.
- Shared memory across vendors is `C:\Users\a8878\ALL\agentboard\board\notes\LEDGER.md`: append one dated line when you learn something the
  others need; read its tail before starting.
- Results of finished tasks are in `C:\Users\a8878\ALL\agentboard\board\results/<task id>.md`. Cite them instead of re-deriving.
- Sub-agents: `agentcall --to <vendor>|auto --role research|review|implement --title "..." --file brief.md`
  delegates a focused sub-task to another vendor and prints its answer (`C:\Users\a8878\ALL\agentboard\agentcall.py`); the board enforces
  who may call whom, nesting depth and a per-task budget.
<!-- agentboard:end -->
