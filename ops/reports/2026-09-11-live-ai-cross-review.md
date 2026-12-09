# Live CLI cross-review smoke test

Observed 2026-09-11 07:34 +08:00 against
`daf8b36564026f51a00bfa2e81e4bf08d4686b7e`.

All three `ai-check <provider> --timeout 45` invocations passed earlier in this
session. This follow-up invoked the production `review_candidates` function
with the Claude, Codex and Antigravity built-in adapters and a 45-second timeout.
No model overrides, episode transcripts, plan writes or audio edits were used.

## Synthetic cases and observed results

| Candidate | Claude | Codex | Antigravity | Engine result |
|---|---|---|---|---|
| Remove “not” from “We must not delete the original recording.” | reject | reject | reject | disputed |
| Remove the second consecutive occurrence of “The interview starts on Tuesday.” | approve | approve | approve | approved |

The reviewers independently identified meaning reversal in the first case and
redundancy in the second. `disputed` is the engine's existing label whenever any
reviewer rejects; here all three rejected, not a split vote.

## Scope and limitations

This establishes live structured votes and production aggregation for two easy,
explicitly labeled synthetic cases. It does not establish real-podcast accuracy,
audio-aware timing, independent model identity, sandbox isolation, or readiness
for unattended publishing. The proposed timestamps were not validated against
audio; no renderer or automatic acceptance stage ran. A representative,
human-scored corpus and end-to-end export checks remain required.
