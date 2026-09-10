# ADR-001: Independent advisory CLI reviews

Status: implemented foundation and fixed launchers; production qualification pending.
Date: 2026-09-09. Decider: implementation agent; human acceptance pending.

## Context

One model currently proposes editorial cuts. The requested workflow needs Claude,
Codex and Antigravity to cross-check without bypassing human curation or audio audits.

## Decision

Allow opt-in `ai_suggest.reviewers` in a profile: a mapping of `claude`, `codex`,
and `antigravity` to trusted command arrays. Each command receives the same JSON
transcript/candidates over stdin and must return a JSON array of
`{"id": 0, "decision": "approve|reject|abstain", "reason": "..."}`.
Commands run concurrently, with the configured per-command `timeout_s`.
Do not populate this mapping until each command's authentication, stdin/output
contract and tool restrictions have been verified with synthetic data.

All three approvals produce agreement. Any rejection produces a disputed result.
Missing reviewers, missing votes, abstentions, malformed/duplicate votes and
execution failures cannot produce agreement. No review changes a plan.
Votes and reasons travel with the saved proposal and are visible in the editor.

## Options and trade-offs

- Single proposer: simplest/cheapest but no independent editorial challenge.
- Sequential debate: more expensive and exposes reviewers to anchoring.
- Independent review (chosen): bounded three-way concurrency and transparent
  dissent, but greater inference cost and latency than a single call.

## Consequences and remaining work

Provider names are configuration labels, not verified vendor identity. Generic
commands are trusted local configuration, not a security sandbox. Prompt text
asking for no tools is not an enforcement mechanism; production adapters must
enforce read-only/no-tool execution. Never configure permission-bypass flags.
No real transcripts have been sent through this new review path during tests.
Reviewers see text, not audio, so agreement is not acoustic QC or editorial truth.

Next: full provider qualification, cancellation,
async jobs/cancellation, timestamped provider/model provenance, separate review
runs/history, cross-browser decision synchronization, and an explicit automation
policy backed by real-episode evaluations. Existing generic execution captures
stdout in memory; it is not yet qualified for untrusted/unbounded commands.

## Built-in launchers and verification

Reviewer values may now be `builtin` instead of command arrays:

```yaml
ai_suggest:
  # Keep the existing proposer command here.
  reviewers:
    claude: builtin
    codex: builtin
    antigravity: builtin
```

This example is opt-in, not installed in any active profile. Run synthetic checks
before enabling a provider: `python -m podcast_autopilot ai-check claude` (or
`codex` / `antigravity`). Checks use provider quota but no podcast data. Success
proves a protocol round-trip, not audio judgment or sandbox strength.

- Claude: JSON envelope, tools disabled, safe mode, no session persistence,
  noninteractive permission denial. A real synthetic `ai-check claude` passed
  on this desktop on 2026-09-09; no real transcript was used.
- Codex: JSONL final-message extraction requires completed turn; read-only
  sandbox, ephemeral session and no approval prompts. User configuration/rules
  remain in force. Runtime smoke test is pending, including inherited hooks.
- Antigravity: documented stdin event framing and SUCCESS result extraction;
  plan mode plus sandbox requested. Runtime smoke test and Windows isolation
  are pending. Its [sandbox documentation](https://www.antigravity.google/docs/cli/sandbox/)
  lists Linux/macOS, not Windows; do not infer an enforced Windows boundary.
  [Headless protocol reference](https://www.antigravity.google/docs/cli/headless/).

Built-ins run with a new temporary working directory and hidden Windows process,
without modifying global CLI settings. Inputs are limited to 2 MB; file-backed
stdout/stderr are monitored for 2 MB limits. Polling can overshoot disk limits
between checks; this is not an OS disk quota. Timeouts attempt process-tree
termination (Windows taskkill/POSIX process group), with direct-process fallback.
Detached children and hard server crashes still need stronger lifecycle coverage.
Generic command-array configuration now uses the same bounded executor (2 MB
input/output limits, hidden Windows process, timeout tree cleanup). It retains
the caller's working directory and its existing plain-JSON extraction contract.
Unlike built-in adapters it does not impose provider-specific tool restrictions
or create a temporary working directory: custom commands remain trusted code,
not sandboxed agents. Tests invoke local Python fixtures, not paid AI providers.

## Immutable run evidence (2026-09-10)

The latest-result cache alone overwrote previous reviewer votes on regeneration.
Completed results now also live under
`ai-suggestions/runs/<input-fingerprint>/<content-sha256>.json`. Publication
writes and flushes the historical record before atomically updating latest.
The previous legacy result is retained on first upgrade. A failed latest update
may leave a completed history record, but still reports failure and preserves
the previous latest result. History is never silently pruned: each input family
is capped at 1,000 records / 256 MiB, with 4 MiB per record.

Records identify the source/profile/transcript fingerprint, saved-plan revision,
UTC start/completion times, reviewer configuration labels and invocation modes.
Raw command arguments and secrets are not recorded. Actual provider identity
and model remain explicitly unverified/unknown; configured labels are not proof
of independent vendors. All judgments remain transcript-only and advisory.
Source, transcript or saved-plan changes during inference reject publication.

Read-only API: append `/runs?offset=0` or `/runs/<content-sha256>` to the existing
part `plan/ai-suggest` endpoint; pass the same `profile` query parameter.
Lists are paginated at 20 records and show damaged records as unreadable. Detail
reads verify content hashes. These endpoints only expose the current input
family and never load or apply its old candidates into the edit plan. Earlier
source families remain on disk. A human-facing run-history browser is pending.

Reference: the [W3C provenance overview](https://www.w3.org/TR/prov-overview/)
separates data, producing activity and responsible agents. This lightweight
record follows that distinction, not the full PROV serialization standard.
It provides accidental-corruption detection, not signed tamper-proof auditing.
