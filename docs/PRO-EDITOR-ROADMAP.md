# Professional podcast editor: architecture and delivery gates

Status: active implementation, not complete. Date: 2026-09-09.

## Objective

Automatic podcast editing with optional full automation, independently reviewed
through Claude, Codex and Antigravity CLIs, with precise human curation in a
single compact editor. Automatic acceptance is a configurable policy, not a
promise that models can guarantee editorial quality. Preserve original media.

## Reference evidence

- [Ardour](https://ardour.org/features.html): non-destructive editing, persistent
  undo and automation. Adopt project-backed history and editable processing.
- [Audacity effects](https://www.audacityteam.org/manual/effects/): distinguish
  destructive processing from adjustable real-time effects. Keep source,
  processing decisions and export separate.
- [BBC audiowaveform](https://github.com/bbc/audiowaveform): reusable waveform data
  generation. Retain truthful per-channel, resolution-aware waveforms; evaluate
  disk-backed peak pyramids for long recordings rather than repeated decoding.
- [Claude headless](https://code.claude.com/docs/en/headless) and
  [Antigravity headless](https://www.antigravity.google/docs/cli/headless/): build
  explicit adapters with validated structured output and timeouts. Verify actual
  installed CLI contracts, including Codex, before enabling them.

## Architecture decision

Keep the existing React editor, FastAPI orchestration and FFmpeg renderer. A
rewrite would discard working selection, recovery and audit behavior. Move
durable decisions to project storage and isolate external inference behind
adapters. Models propose/review decisions, never execute arbitrary instructions
from transcripts or directly overwrite media/plans. User-configured commands
remain trusted configuration, never model-generated shell strings.

Alternatives: browser-only persistence cannot recover across devices; autonomous
coding agents modifying plans bypass validation; a full desktop DAW rewrite
expands deployment risk before resolving current workflow defects.

## Delivery sequence and completion evidence

| Area | Required behavior | Evidence gate | Current status |
|---|---|---|---|
| Audio foundation | Preserve mono/stereo through cleanup; per-channel waveforms; verified loudness/true peak | Actual stereo fixtures with distinct signals and no cross-channel mixing, mono regression, export inspection | Cleanup: 8 tests pass, including all denoiser paths; old cached audio unchanged; end-to-end export migration unverified |
| Durable project | Server-side proposals, decisions, autosaved draft revisions, restore/version browser, conflict handling | Restart/browser change/crash recovery and concurrent-write tests | Proposal archives, saved-version browser, immutable project draft snapshots implemented; restart/deduplication/source/revision checks tested; full undo stacks and suggestion dismissals remain browser-local |
| Manual editing | Trim/split/ripple delete, restore saved cuts, gain/fades, per-channel audition, transcript seeking, region protection | Interaction tests + actual rendered sample/duration comparisons | Cut revision/recovery, source-channel audition and no-cut protected regions implemented; mono/stereo browser workflows pass, overlap/padding/replanning guards tested; editable gain/fades incomplete |
| AI CLI adapters | Claude, Codex, Antigravity health/config/auth diagnostics; bounded structured execution; provenance | Synthetic transcript smoke test for every installed provider, malformed/error/timeout tests | Built-in launchers and ai-check implemented; immutable run evidence and read-only history API added; Claude synthetic round-trip passes; model/vendor identity, Codex/Antigravity runtime and Windows isolation unverified |
| Cross-checking | Independent review, agreement/disagreement display, abstention/failure distinct from approval | Seeded ambiguous edits, failed provider, contradictory reviewer tests | Optional three-label CLI review path, persisted votes and editor display implemented; synthetic unit tests pass; real providers unverified (ADR-001) |
| Autopilot | Analysis -> proposed edit plan -> independent review -> policy/audit -> optional auto-apply -> QC | End-to-end fixtures plus curated real-episode evaluation; uncertain edits go to human queue | Existing pause/filler/repeat automation only |
| Rendering | Selected-splice A/B audition, asynchronous preview/export, progress and cancellation | Cancellation cleans temporary files; export matches preview | Whole-part synchronous preview only |
| Audio QC | LUFS/true peak, clipping, channel/duration integrity, joins and silence checks; explicit report | Deliberately defective fixtures trigger correct failures | Loudness and edit audit exist; broader QC incomplete |
| Professional workspace | One editor; waveform-led compact transport, contextual inspector, accessible shortcuts and mobile layout | Desktop/mobile screenshots + keyboard/error-state tests | Incumbent retained; incremental improvement |
| Release | Reproducible startup, migrations, no missing endpoints, independent review, documentation | Clean checkout build/test, live smoke checks, different-vendor review | Not complete |

## Safety and automation policy

Start with review-required defaults. A future opt-in automatic mode may accept
only edits meeting configured removal limits, protected-region constraints,
independent review requirements and deterministic audio audits. Disagreement,
provider failure, invalid timestamps or low confidence must not count as approval.
Do not promise a numeric automatic-edit success rate until a representative
human-scored evaluation corpus measures unnecessary cuts and missed edits.

Existing cleaned files/plans must not be silently regenerated to adopt stereo:
their fingerprints anchor human decisions. Introduce an explicit versioned
reprocess/migration workflow before invalidating existing cleanup caches.

## Operational findings

Current untracked AGENTS.md points at a nonexistent temporary agentboard smoke
directory. It was not modified. Verify the real board/configuration before any
delegation. Earlier consult quota exhaustion is historical, not evidence of
current worker activity. Local executable discovery finds claude.exe, codex.exe
and agy.EXE; that alone does not prove headless support or authentication.
Local `agy --help` confirms print mode, JSON schema/output and sandbox options;
`codex exec --help` confirms stdin, schema and read-only sandbox options. Only
help was invoked: provider inference/authentication and consensus remain untested.

Initial goal turn: progress (reference research, current-state audit, stereo
cleanup implementation and actual-audio tests). Goal remains active; this is
not an assertion that the full professional-editor objective is complete.
