# Autopilot vote-boundary correction

Codex reviewed current `autopilot.py` after commits 763219b / 3050821, using
the prior backend review's H1 as evidence rather than repeating its discovery.

Confirmed and corrected:

- Relaxed full mode allowed missing/error-only review evidence to enable cuts.
- Strict full mode trusted the `approved` summary without requiring three votes.
- Tests mislabeled a single reviewer as unanimous; the fixture now supplies
  Claude, Codex and Antigravity approvals.
- The fresh-AI HTTP test supplied no votes and expected automatic acceptance;
  it now verifies that this stays disabled for human review.

Policy now validates unique known reviewers, explicit approve/abstain outcomes,
and nonempty reasons. Strict mode requires all three approvals; relaxed mode
requires at least one approval and refuses failed/unconfigured/rejecting entries.
Historical already-enabled human decisions remain unchanged.

Remaining: real vendor/model qualification, other findings in the prior review
(notably non-default profile propagation and padding-aware protection), and
independent review of this correction. No live episode was modified.
