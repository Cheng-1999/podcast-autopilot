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

## Editorial pass (2026-09-11)

The proposer contract gained a second, larger shape. `ai_suggest` asks for a JSON *array* of cut spans;
the editorial pass (`src/podcast_autopilot/ai_editorial.py`) asks one provider to read the whole transcript
and answer with a JSON *object*: `summary`, `structure`, and up to 200 typed `marks`
(`cut`, `tighten`, `keep`, `chapter`, `flag`). The same bounded executors run it -- `ai_adapters.run_bounded`
for a configured `ai_suggest.command`, `run_adapter` for a built-in `ai_suggest.proposer`
(`claude` | `codex` | `antigravity`); `command` wins when both are set. `decode_response` now takes the JSON
type the caller's contract requires, so an array answer to the editorial question fails closed with the same
opaque message as a broken envelope. All provider caveats above are unchanged: the labels are configuration
claims, not verified vendor identity; prompt text asking for no tools is not enforcement; judgments are
transcript-only and advisory.

Validation is fail closed but never loses a run. A mark with a non-finite or out-of-range time, an unknown
kind, a severity outside 1-3, a `tighten` without a positive `target_ms`, or any string over 500 characters is
dropped with a recorded reason; only a reply that is not a JSON object at all raises, because that means no
editorial pass happened and reporting an empty result would read to a human as "nothing to do here". A
`NaN` / `Infinity` / `-Infinity` literal counts as such a reply: `json.loads` accepts the extension, no record
can hold the value (`allow_nan=False`), and one of them anywhere in the answer would otherwise cost the whole
run at save time. A dropped mark is stored as a normalised copy -- known keys only, strings capped, non-finite
numbers as `null` -- because it is the one value in a record that never passed validation. Boundaries snap to
the nearest transcript word edge within 0.5 s, never onto an edge outside the part, or keep their times and say
`unsnapped`.

The trust boundary is unchanged. `cut` marks and the silence-trimming cuts derived from `tighten` marks become
candidates in exactly the existing suggestion shape plus `origin: "editorial"` and the mark's `severity`, so
the audit gate, the three-reviewer pass, the Queue, the run history and `autopilot` consume them with no new
code path -- and neither new field is an input to a tiering rule. Publication into that shared archive is a
merge: the two producers (quick `ai-suggest`, editorial) each replace only their own previous output, so
neither can delete candidates the other paid for and a human may already be working through. Because one
record-level provenance block can only describe whichever run wrote last, every archived candidate also
carries its own -- "who produced this claim" is the question this ADR exists to answer. `keep` marks become *disabled* `protect`
proposals; autopilot ignores protect items, so enabling one stays a human act. Chapters, flags, structure and
the summary are stored and displayed only; this pass never writes an episode manifest, and `plan.json` is
byte-identical before and after every editorial run, successful or not.

Runs are archived like reviewer runs: `editorial/runs/<input-fingerprint>/<content-sha256>.json` with a latest
pointer, the same 1,000-record / 256 MiB / 4 MiB caps, the same content-hash verification on read, and the same
(source audio, profile, transcript) fingerprint -- shared with the suggestion archive via
`autopilot.input_fingerprint`, so both go stale for exactly the same reasons. Provenance records the proposer
mode and provider label, the style, UTC start/completion, the plan revision and the input fingerprint; model
identity remains explicitly unknown.

Cost is the reason there is no new pipeline stage: the pass is on demand only, from
`POST .../editor/editorial` or `python -m podcast_autopilot editorial <episode.yaml>`.
`python -m podcast_autopilot ai-check <provider> --editorial` round-trips three invented sentences through the
editorial contract and fails if the validator had to drop anything; like the existing check it spends provider
quota, proves a protocol round trip only, and sends no podcast data. Tests drive local Python fixture scripts,
never a paid provider.
