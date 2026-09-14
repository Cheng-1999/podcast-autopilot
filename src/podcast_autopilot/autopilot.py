"""Tiered autopilot policy: which proposals may be enabled without a human.

Every detector in this repo produces *proposals*, never edits: `plan-fillers`
and `plan-repeats` write disabled items, `ai_suggest` archives candidates the
Review page offers one by one. This module is the single place that decides
which of those a machine may turn on by itself ("auto"), which go into the
human queue ("review"), and which are refused outright ("rejected").

Three properties are non-negotiable, in this order:

1. It never returns or saves a plan that fails `audit.audit_plan` -- the same
   fail-closed gate every other writer goes through. If the tiering somehow
   produced one, `AutopilotError` is raised and nothing is written.
2. It never enables an edit overlapping an enabled "protect" region, and never
   disables an edit a human already enabled.
3. It is idempotent: running it again on its own output with the same inputs
   yields the same items and the same per-item tiers, so the `run` stage can
   be cached and rerun safely.

Nothing here shells out; AI suggestions arrive as plain dicts (the archived
`ai-suggestions/<fingerprint>.json` `suggestions` list), so the pipeline can
reuse an earlier review without ever invoking a CLI.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import splice as splice_mod
from .audit import audit_plan, sha256_of_file
from .config import AppConfig, AutopilotConfig
from .plan import EditPlan, PlanItem, carve_for_cut, is_mute, removes_time

SCHEMA_ID = "podcast-autopilot.autopilot/v1"
RECORD_NAME = "autopilot.json"

# Sort order of `decisions`, and the tiers the summary counts.
TIERS = ("auto", "review", "rejected")

# Provenance labels a suggestion may claim. Anything else reads as absent.
ORIGINS = ("ai-suggest", "editorial")

# Two spans whose boundaries agree this closely are the same edit (the spec's
# "matches an existing cut item within 1 ms").
MATCH_TOLERANCE_S = 0.001

# Pause cuts are deterministic output of `plan-pauses`, already enabled and
# already inside the removal budget; they are not autopilot's business.
PAUSE_REASON_PREFIX = "pause "

# A whole-number probability ("p=1", "repeat:1") is as legal as "p=1.00"; the
# detectors emit two decimals but hand-edited and foreign plans do not.
_FILLER_PROBABILITY = re.compile(r"p=(\d+(?:\.\d+)?)")
_REPEAT_SIMILARITY = re.compile(r"repeat:(\d+(?:\.\d+)?)")
_AI_ITEM_ID = re.compile(r"ai-(\d+)")

# --- declined candidates ----------------------------------------------------

# A human "Skip" in the queue is durable: the key is the plan item id when the
# candidate reached the plan, else the range of the candidate that never did
# (the same `ai:<start>-<end>` the queue builds, rounded to milliseconds).
DECLINED_RULE = "declined by human"
MAX_DECLINED = 20000
_DECLINED_RANGE_KEY = re.compile(r"ai:\d+(?:\.\d+)?-\d+(?:\.\d+)?")
_DECLINED_ITEM_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def range_key(start: float, end: float) -> str:
    """Decline key for a candidate that never became a plan item."""
    return f"ai:{start:.3f}-{end:.3f}"


def is_declined_key(value: object) -> bool:
    """A plan item id, or a `ai:<start>-<end>` range key. Nothing else."""
    if not isinstance(value, str):
        return False
    return bool(_DECLINED_RANGE_KEY.fullmatch(value) or _DECLINED_ITEM_KEY.fullmatch(value))


def normalize_declined(values: object) -> list[str]:
    """Unique, sorted, valid keys only -- what the record stores on disk.

    Anything unrecognizable is dropped rather than trusted: the list is read
    back out of a file that a previous version (or a human) may have written.
    """
    if not isinstance(values, list):
        return []
    return sorted({value for value in values if is_declined_key(value)})


def record_declined(record: dict | None) -> list[str]:
    """The declined set of a record, including records written before the
    field existed -- a missing field reads as "nothing declined"."""
    return normalize_declined(record.get("declined")) if isinstance(record, dict) else []


class AutopilotError(RuntimeError):
    """The engine refused its own result because it would not pass `audit_plan`."""


@dataclass
class AutopilotResult:
    plan: EditPlan  # a new plan object; the input plan is never mutated
    record: dict  # the autopilot.json document


@dataclass
class _Candidate:
    """One proposal under consideration, with everything the rules need."""

    item: PlanItem
    source: str  # "filler" | "repeat" | "ai" | "cut"
    confidence: float
    consensus: str | None = None
    reviews: list = field(default_factory=list)
    # Where the candidate came from ("editorial" for the editorial pass) and
    # the mark severity that produced it. Reported so the queue can badge a
    # row; deliberately *not* an input to any tiering rule -- a model-supplied
    # severity must never widen what a machine may enable on its own.
    origin: str | None = None
    severity: int | None = None


# --- confidence -------------------------------------------------------------


def _parsed(pattern: re.Pattern[str], reason: str) -> float:
    match = pattern.search(reason or "")
    if not match:
        return 0.0
    try:
        value = float(match.group(1))
    except ValueError:
        return 0.0
    return value if math.isfinite(value) else 0.0


def _item_confidence(item: PlanItem, pattern: re.Pattern[str]) -> float:
    """`confidence` when the detector recorded it, else parse it back out of
    `reason` -- plans cached before PlanItem carried the field still work."""
    if item.confidence is not None and math.isfinite(item.confidence):
        return float(item.confidence)
    return _parsed(pattern, item.reason)


# --- AI suggestions ---------------------------------------------------------


def input_fingerprint(part_dir: Path, profile: str, source_sha256: str) -> str:
    """(source audio, profile, transcript) identity for one part's AI archives.

    Shared by the suggestion archive and the editorial archive
    (`ai_editorial.editorial_archive_path`): both must go stale for exactly the
    same reasons, so a re-transcribe or a profile switch can never resurface a
    judgement made about other words.
    """
    part_dir = Path(part_dir)
    return hashlib.sha256(
        (source_sha256 + ":" + profile).encode() + (part_dir / "transcript.json").read_bytes()
    ).hexdigest()


def suggestion_archive_path(part_dir: Path, profile: str, source_sha256: str) -> Path:
    """Where `ai_suggest` archives the latest reviewed suggestions for a part."""
    return Path(part_dir) / "ai-suggestions" / f"{input_fingerprint(part_dir, profile, source_sha256)}.json"


def load_archived_suggestions(part_dir: Path, profile: str, source_sha256: str) -> list[dict]:
    """The archived suggestions for the current fingerprint, or [].

    Never raises: a missing, unreadable or foreign archive simply means the
    run has no AI candidates, which is always a safe answer here.
    """
    try:
        path = suggestion_archive_path(part_dir, profile, source_sha256)
        if not path.is_file():
            return []
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    suggestions = record.get("suggestions") if isinstance(record, dict) else None
    return [s for s in suggestions if isinstance(s, dict)] if isinstance(suggestions, list) else []


# --- migrating the AI evidence a plan migration would otherwise orphan ------
#
# Part F review M3. `input_fingerprint` is (source digest, profile, transcript
# bytes), so migrating a plan onto a re-rendered clean WAV renames every
# archive the plan's AI candidates came from: the Review queue, the Queue tab's
# consensus and reviewer votes, and the editorial summary all go blank while
# the `ai-*` items stay in the plan. The evidence still describes the same
# programme, so it is carried to the new fingerprint the same way the plan is.


def _archive_for_source(directory: Path, profile: str, source_sha256: str) -> Path | None:
    """The newest archive in `directory` written against `source_sha256`.

    Preferred over recomputing the old fingerprint, because the transcript may
    have been regenerated too (EP5: it was) and its old bytes are gone -- but
    every archive records the `source_hash` it was made for, which is enough to
    name the family without them.
    """
    if not directory.is_dir() or directory.is_symlink():
        return None
    best: tuple[tuple[str, int], Path] | None = None
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("source_hash") != source_sha256:
            continue
        provenance = record.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        if provenance.get("profile") not in (None, profile):
            continue
        key = (str(provenance.get("completed_at") or provenance.get("started_at") or ""),
               path.stat().st_mtime_ns)
        if best is None or key > best[0]:
            best = (key, path)
    return None if best is None else best[1]


def archived_source_hashes(part_dir: Path) -> set[str]:
    """Every `source_hash` the AI archives under `part_dir` were written for."""
    found: set[str] = set()
    for folder in ("ai-suggestions", "editorial"):
        directory = Path(part_dir) / folder
        if not directory.is_dir() or directory.is_symlink():
            continue
        for path in directory.glob("*.json"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            digest = record.get("source_hash") if isinstance(record, dict) else None
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                found.add(digest)
    return found


def resolve_archived_source(part_dir: Path, prefix: str) -> str:
    """The one archived `source_hash` starting with `prefix`.

    `provenance: migrated_from:<first 12 hex>` is all a migrated plan records
    of the digest it came from, so repairing its evidence after the fact means
    turning those 12 characters back into the 64 an archive is keyed on.
    """
    wanted = str(prefix).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8,64}", wanted):
        raise ValueError(f"{prefix!r} is not a source digest: give at least 8 hex characters")
    matches = sorted(digest for digest in archived_source_hashes(part_dir) if digest.startswith(wanted))
    if not matches:
        raise ValueError(f"no AI archive under {part_dir} was written for a source starting with {wanted!r}")
    if len(matches) > 1:
        raise ValueError(f"{wanted!r} matches {len(matches)} archived sources "
                         f"({', '.join(digest[:12] for digest in matches)}); use a longer prefix")
    return matches[0]


def plan_migrated_from(plan: EditPlan) -> list[str]:
    """The distinct `migrated_from:` digests stamped on a plan's items."""
    found: set[str] = set()
    for item in plan.items:
        stamp = getattr(item, "provenance", None)
        if isinstance(stamp, str) and stamp.startswith("migrated_from:"):
            found.add(stamp.split(":", 1)[1].strip().lower())
    return sorted(found)


def _migrate_one_archive(directory: Path, profile: str, old_sha: str, new_sha: str,
                         new_fingerprint: str, required_key: str, dry_run: bool) -> dict:
    """Copy one archive family onto `new_fingerprint`. Never overwrites."""
    target = directory / f"{new_fingerprint}.json"
    if target.is_file():
        return {"status": "already-present", "target": target.name}
    source = _archive_for_source(directory, profile, old_sha)
    if source is None:
        return {"status": "nothing-to-migrate"}
    try:
        record = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "unreadable", "from": source.name}
    if not isinstance(record, dict) or not isinstance(record.get(required_key), list):
        return {"status": "not-a-run", "from": source.name}

    provenance = dict(record.get("provenance") or {})
    provenance["input_fingerprint"] = new_fingerprint
    provenance["migrated_from"] = {
        "input_fingerprint": source.stem,
        "source_hash": old_sha,
    }
    migrated = {**record, "source_hash": new_sha, "provenance": provenance}
    copied_runs = sorted(path.name for path in (directory / "runs" / source.stem).glob("*.json")) \
        if (directory / "runs" / source.stem).is_dir() else []
    if dry_run:
        return {"status": "would-migrate", "from": source.name, "target": target.name,
                required_key: len(record[required_key]), "runs": copied_runs}

    # The old runs keep their ids: they are the sha256 of bytes that are not
    # changing, so `suggestion_runs.read_run` still verifies them. The migrated
    # latest is published through `save_result`, which gives *it* a fresh id
    # for its own (different) bytes.
    from .server.suggestion_runs import save_result  # local: pulls in the server package

    new_runs = directory / "runs" / new_fingerprint
    new_runs.mkdir(parents=True, exist_ok=True)
    for name in copied_runs:
        destination = new_runs / name
        if not destination.exists():
            destination.write_bytes((directory / "runs" / source.stem / name).read_bytes())
    save_result(target, migrated, required_key)
    return {"status": "migrated", "from": source.name, "target": target.name,
            required_key: len(record[required_key]), "runs": len(copied_runs)}


def migrate_ai_evidence(part_dir: Path, profile: str, old_source_sha256: str,
                        new_source_sha256: str, dry_run: bool = False) -> dict:
    """Carry a part's AI suggestion and editorial archives onto the new digest.

    Called by every path that migrates a plan (`run`, the CLI and the editor
    endpoint). Safe to call when there is nothing to do: a missing transcript,
    a missing archive, or an archive already present under the new fingerprint
    all report a status and write nothing. It never deletes the old family --
    the old archives stay exactly where they are, and stay readable.
    """
    from .ai_editorial import RUN_KEY as EDITORIAL_RUN_KEY

    part_dir = Path(part_dir)
    if old_source_sha256 == new_source_sha256:
        return {"status": "no-op"}
    if not (part_dir / "transcript.json").is_file():
        # `input_fingerprint` cannot be computed without it, and a part with no
        # transcript has no AI evidence to lose.
        return {"status": "no-transcript"}
    try:
        fingerprint = input_fingerprint(part_dir, profile, new_source_sha256)
    except OSError:
        return {"status": "no-transcript"}
    return {
        "status": "checked",
        "fingerprint": fingerprint,
        "suggestions": _migrate_one_archive(part_dir / "ai-suggestions", profile, old_source_sha256,
                                            new_source_sha256, fingerprint, "suggestions", dry_run),
        "editorial": _migrate_one_archive(part_dir / "editorial", profile, old_source_sha256,
                                          new_source_sha256, fingerprint, EDITORIAL_RUN_KEY, dry_run),
    }


def _ai_index(item_id: str) -> int:
    match = _AI_ITEM_ID.fullmatch(item_id)
    return int(match.group(1)) if match else 0


def _merge_ai_suggestions(
    items: list[PlanItem], suggestions: list[dict], duration: float, protected: list[PlanItem]
) -> tuple[list[PlanItem], dict[str, tuple[str | None, list, str | None, int | None]], list[dict]]:
    """Fold archived suggestions into the item list as disabled `cut` items.

    A suggestion may carry `origin` ("editorial") and `severity` (1-3); both
    travel with the decision so the queue can label the row, and neither
    changes a tiering rule.

    A suggestion matching an existing cut within MATCH_TOLERANCE_S is not
    added again -- that item becomes the candidate and inherits the
    suggestion's review consensus, which is what makes a second run produce
    the same ids and tiers as the first. A suggestion that overlaps a cut or
    fade it does not match is dropped: no valid plan can hold two overlapping
    cuts, so there is nothing to offer the human either.

    A suggestion overlapping an enabled `protect` region is dropped for the
    same reason. Adding a cut item carves the filler/repeat proposals it
    covers out of the plan (see `carve_for_cut`), and rule 1 would refuse to
    enable it anyway -- so recording it would cost the human real proposals
    inside a region they explicitly marked as untouchable, and buy nothing.
    """
    reviewed: dict[str, tuple[str | None, list, str | None, int | None]] = {}
    rejected: list[dict] = []
    next_index = max((_ai_index(item.id) for item in items), default=0) + 1
    for suggestion in sorted(suggestions, key=lambda s: (_number(s.get("start")), _number(s.get("end")))):
        if suggestion.get("valid") is not True:
            continue
        start, end = _number(suggestion.get("start")), _number(suggestion.get("end"))
        if not (math.isfinite(start) and math.isfinite(end)) or end <= start or start < 0 or end > duration:
            continue
        consensus = suggestion.get("consensus")
        if consensus not in ("approved", "disputed", "incomplete"):
            consensus = None
        reviews = suggestion.get("reviews") if isinstance(suggestion.get("reviews"), list) else []
        origin = suggestion.get("origin") if suggestion.get("origin") in ORIGINS else None
        severity = suggestion.get("severity")
        severity = severity if isinstance(severity, int) and not isinstance(severity, bool) and 1 <= severity <= 3 else None
        def reject(rule: str) -> None:
            rejected.append({
                "item_id": None, "kind": "cut", "start": start, "end": end,
                "reason": str(suggestion.get("reason") or "ai-suggested"),
                "confidence": 0.5, "tier": "rejected", "rules": [rule],
                "consensus": consensus, "reviews": reviews,
                "origin": origin, "severity": severity,
            })
        existing = next(
            (
                item
                for item in items
                if item.kind == "cut"
                and item.id not in reviewed
                and abs(item.start - start) <= MATCH_TOLERANCE_S
                and abs(item.end - end) <= MATCH_TOLERANCE_S
            ),
            None,
        )
        if existing is not None:
            reviewed[existing.id] = (consensus, reviews, origin, severity)
            continue
        if any(item.kind in ("cut", "fade") and item.start < end and item.end > start for item in items):
            reject("overlaps an existing cut or fade")
            continue
        if any(region.start < end and region.end > start for region in protected):
            reject("protected")
            continue
        new_item = PlanItem(
            id=f"ai-{next_index:04d}",
            kind="cut",
            start=start,
            end=end,
            reason=str(suggestion.get("reason") or "ai-suggested"),
            enabled=False,
        )
        next_index += 1
        items = sorted([*carve_for_cut(items, start, end), new_item], key=lambda item: item.start)
        reviewed[new_item.id] = (consensus, reviews, origin, severity)
    return items, reviewed, rejected


def _review_evidence_ok(reviews: list, unanimous: bool) -> bool:
    """A cached consensus label cannot substitute for actual reviewer votes."""
    votes = {}
    for review in reviews:
        if not isinstance(review, dict):
            return False
        provider = review.get("provider")
        if not isinstance(provider, str) or provider not in ("claude", "codex", "antigravity") or provider in votes:
            return False
        decision = review.get("decision")
        if decision not in ("approve", "abstain"):
            return False
        if not isinstance(review.get("reason"), str) or not review["reason"].strip():
            return False
        votes[provider] = decision
    if unanimous:
        return len(votes) == 3 and all(vote == "approve" for vote in votes.values())
    return "approve" in votes.values()


# --- splice-quality guard (D1) ----------------------------------------------

# Rule lines `splice._refine_one` writes when a boundary found nothing to move
# through. Matched as prefixes, not equality, so a future suffix on either line
# does not silently switch the guard off.
_NO_SILENCE_BEFORE = "no silence within the window before"
_NO_SILENCE_AFTER = "no silence within the window after"
_CLAMPED_RULES = ("start extension limited by the previous cut",
                  "end extension limited by the next cut")
GUARD_OFF_RULE = "join guard off"
GUARD_RULE_PREFIX = "join quality: "


def join_guard_reason(join: "splice_mod.Join", cfg) -> str | None:
    """Why this predicted join is not good enough to enable unattended, or None.

    Evidence available *before* the render: what the splice engine found around
    the approved span. A cut with speech running up to both sides is a cut
    inside a phrase; a span clamped to its neighbour did not get the refinement
    the export will need; a non-filler cut that leaves no pause at all is a
    butt join in the middle of speech. None of these are wrong -- a human may
    well want them -- which is exactly why they go to `review` rather than
    being rejected or enabled.
    """
    if join is None or join.gap_source == "mute":
        return None
    rules = list(join.rules)
    before = any(rule.startswith(_NO_SILENCE_BEFORE) for rule in rules)
    after = any(rule.startswith(_NO_SILENCE_AFTER) for rule in rules)
    if before and after:
        return "speech runs up to both sides of the cut"
    if any(rule in _CLAMPED_RULES for rule in rules):
        return "the refined span was clamped to a neighbouring cut"
    is_filler = join.kind in ("filler", "repeat")
    if not is_filler and join.gap_source == "none":
        return "no pause at the join"
    gap_max_ms = float(getattr(cfg, "gap_max_ms", 0.0) or 0.0)
    # A filler whose join keeps more pause than the policy allows. Room tone is
    # never the case to look for: `splice._gap_target_ms` clamps the target into
    # `[gap_min_ms, gap_max_ms]` before `_refine_one` sets `gap = target` on the
    # room-tone branch, so `gap_source == "room_tone"` implies `gap_ms <=
    # gap_max_ms` by construction. What can exceed it is a *natural* leftover
    # the trim could not take back, because the word guard or a protected region
    # stopped the boundary from extending -- an audible hole where a filler word
    # used to be, which is exactly what the spec wants a human to hear.
    if is_filler and join.gap_source == "natural" and join.gap_ms > gap_max_ms + 1e-6:
        return (f"the pause left at the join {join.gap_ms:.0f} ms exceeds "
                f"gap_max_ms {gap_max_ms:.0f} ms")
    return None


def _join_summary(join: "splice_mod.Join") -> dict:
    """What the queue shows about a predicted join, on every guarded decision."""
    return {
        "refined": [round(join.refined[0], 6), round(join.refined[1], 6)],
        "gap_ms": round(float(join.gap_ms), 3),
        "gap_source": join.gap_source,
        "crossfade_ms": round(float(join.crossfade_ms), 3),
        "predicted_flags": sorted(join.flags),
    }


def _number(value: object) -> float:
    if isinstance(value, bool):
        return float("nan")
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float("nan")


# --- the engine -------------------------------------------------------------


def _decision(candidate: _Candidate, tier: str, rules: list[str], mode: str | None = None,
              join: dict | None = None) -> dict:
    decision = {
        "item_id": candidate.item.id,
        "kind": candidate.item.kind,
        "start": candidate.item.start,
        "end": candidate.item.end,
        "reason": candidate.item.reason,
        "confidence": round(candidate.confidence, 4),
        "tier": tier,
        "rules": list(rules),
        "consensus": candidate.consensus,
        "reviews": list(candidate.reviews),
        "origin": candidate.origin,
        "severity": candidate.severity,
        # How this proposal would be rendered if enabled: "cut" removes the
        # span, "mute" keeps its duration (plan.PlanItem.mode). Recorded on
        # every row, not just the auto ones, so the queue's Accept can offer
        # the same choice the engine would have made.
        "mode": mode if mode is not None else getattr(candidate.item, "mode", "cut"),
    }
    # Only present when the splice-quality guard actually analysed this
    # candidate: a decision made before the guard ran (protected, invalid,
    # already enabled) has no prediction to report, and inventing a null one
    # would read as "the guard looked and found nothing".
    if join is not None:
        decision["join"] = join
    return decision


def _policy_document(policy: AutopilotConfig) -> dict:
    return {
        "mode": policy.mode,
        "filler_mode": policy.filler_mode,
        "filler_min_probability": policy.filler_min_probability,
        "repeat_min_similarity": policy.repeat_min_similarity,
        "ai_max_cut_s": policy.ai_max_cut_s,
        "ai_require_unanimous": policy.ai_require_unanimous,
        "join_guard": policy.join_guard,
    }


def run_autopilot(
    plan: EditPlan,
    audio_path: Path,
    config: AppConfig,
    ai_suggestions: list[dict] | None = None,
    *,
    created: str | None = None,
    declined: set[str] | None = None,
    transcript: dict | None = None,
) -> AutopilotResult:
    """Tier every proposal in `plan` and return a new plan plus its record.

    `ai_suggestions` are archived (or freshly produced) `ai_suggest`
    candidates; nothing is invoked from here. Mode `off` is a no-op that
    returns the plan untouched -- callers (the endpoint, the run stage) refuse
    before getting this far, and the empty record makes that visible in tests.

    `transcript` is the part's transcript, used only by the splice-quality
    guard (D1) as the word guard of the join analysis; without one the guard
    still runs, on the silence detector alone.

    `declined` are the keys a human skipped in the queue (see
    `normalize_declined`). They can never reach tier `auto` again, in any mode,
    however confident the detector is: a pipeline rerun must not undo a
    refusal. They are carried into the new record so the next run still has
    them.
    """
    policy = getattr(config, "autopilot", None) or AutopilotConfig()
    declined_keys = set(normalize_declined(list(declined or ())))
    created = created or datetime.now(timezone.utc).isoformat()
    audio_path = Path(audio_path)
    working = plan.model_copy(deep=True)
    duration = working.source.duration
    limit = working.profile.max_removed_fraction

    if policy.mode == "off":
        untouched = sum(
            item.end - item.start
            for item in working.items
            if item.enabled and item.kind in ("cut", "filler", "repeat")
        )
        return AutopilotResult(
            plan=working,
            record=_record(working, policy, created, [], untouched, limit, sorted(declined_keys)),
        )

    # One digest for the whole run: audit_plan is called once per candidate and
    # re-hashing a full episode WAV each time would dominate the stage.
    digest = sha256_of_file(audio_path) if audio_path.is_file() else None
    suggestions = [s for s in (ai_suggestions or []) if isinstance(s, dict)]
    protected = [item for item in working.items if item.kind == "protect" and item.enabled]
    items, reviewed, rejected = _merge_ai_suggestions(list(working.items), suggestions, duration, protected)

    candidates: list[_Candidate] = []
    for item in items:
        if item.kind == "filler":
            candidates.append(_Candidate(item, "filler", _item_confidence(item, _FILLER_PROBABILITY)))
        elif item.kind == "repeat":
            candidates.append(_Candidate(item, "repeat", _item_confidence(item, _REPEAT_SIMILARITY)))
        elif item.kind == "cut" and not item.reason.startswith(PAUSE_REASON_PREFIX):
            if item.id in reviewed:
                consensus, reviews, origin, severity = reviewed[item.id]
                candidates.append(_Candidate(item, "ai", 1.0 if consensus == "approved" else 0.5,
                                             consensus, reviews, origin, severity))
            elif item.enabled:
                # A manual cut a human drew, or an AI cut accepted in an
                # earlier session: reported so the queue can show it, never
                # touched (rule 3 below).
                confidence = item.confidence if item.confidence is not None else 1.0
                candidates.append(_Candidate(item, "cut", float(confidence)))

    def audit_with(enabled_id: str) -> list[str]:
        trial = [it.model_copy(update={"enabled": True}) if it.id == enabled_id else it for it in items]
        result = audit_plan(working.model_copy(update={"items": trial}), audio_path, source_sha256=digest)
        return [] if result.ok else result.errors

    decisions: list[dict] = list(rejected)
    survivors: list[tuple[_Candidate, list[str]]] = []
    for candidate in candidates:
        item = candidate.item
        if any(item.start < region.end and item.end > region.start for region in protected):
            decisions.append(_decision(candidate, "rejected", ["protected"]))
            continue
        if candidate.source == "filler":
            padded_start = max(0.0, item.start - config.filler_carve_padding_start_s)
            padded_end = min(duration, item.end + config.filler_carve_padding_end_s)
            if any(padded_start < region.end and padded_end > region.start for region in protected):
                if item.enabled:
                    raise AutopilotError(f"Enabled filler {item.id} has padding overlapping protected audio; review the edit or padding settings")
                decisions.append(_decision(candidate, "rejected", ["protected: filler padding"]))
                continue
        errors = audit_with(item.id)
        if errors:
            decisions.append(_decision(candidate, "rejected", [f"invalid: {errors[0]}"]))
            continue
        if item.id in declined_keys:
            # Review, never auto -- and never disabled either, so a decline the
            # human later contradicted by enabling the item stays enabled.
            decisions.append(_decision(candidate, "review", [DECLINED_RULE]))
            continue
        if item.enabled:
            decisions.append(_decision(candidate, "auto", ["already enabled by human or earlier run"]))
            continue

        rules: list[str] = []
        if candidate.source == "ai":
            label = candidate.consensus or "missing"
            if (candidate.consensus not in ("approved", "incomplete")
                    or (policy.ai_require_unanimous and candidate.consensus != "approved")):
                decisions.append(_decision(candidate, "review", [f"consensus {label} is not unanimous approval"]))
                continue
            if not _review_evidence_ok(candidate.reviews, policy.ai_require_unanimous):
                decisions.append(_decision(candidate, "review", ["review evidence is missing, failed or not sufficient for policy"]))
                continue
            span = item.end - item.start
            if span > policy.ai_max_cut_s:
                decisions.append(
                    _decision(candidate, "review", [f"duration {span:.2f}s > ai_max_cut_s {policy.ai_max_cut_s:.2f}s"])
                )
                continue
            rules = [f"consensus {label}", f"duration {span:.2f}s <= ai_max_cut_s {policy.ai_max_cut_s:.2f}s"]
        else:
            threshold = (
                policy.filler_min_probability if candidate.source == "filler" else policy.repeat_min_similarity
            )
            if candidate.confidence < threshold:
                decisions.append(
                    _decision(candidate, "review", [f"confidence {candidate.confidence:.2f} < threshold {threshold:.2f}"])
                )
                continue
            rules = [f"confidence {candidate.confidence:.2f} >= {threshold:.2f}"]

        survivors.append((candidate, rules))

    # The splice-quality guard (D1), before the mode gate: one analysis of the
    # whole candidate plan, never one per candidate, then a per-candidate read
    # of its own predicted join. It can only add rules and demote to `review`.
    guarded = _guard_joins(working, items, survivors, audio_path, config, policy, transcript)

    pending: list[tuple[_Candidate, list[str], dict | None]] = []
    for candidate, rules, join, reason in guarded:
        if reason is not None:
            decisions.append(_decision(candidate, "review", [*rules, GUARD_RULE_PREFIX + reason], join=join))
            continue
        if policy.mode == "review":
            decisions.append(_decision(candidate, "review", [*rules, "mode review"], join=join))
            continue
        if policy.mode == "assist" and candidate.source == "ai":
            decisions.append(_decision(candidate, "review", [*rules, "mode assist keeps AI cuts for human review"],
                                       join=join))
            continue
        pending.append((candidate, rules, join))

    # Removal budget: the audit's own rule, applied greedily so the most
    # confident (then earliest) edits are the ones that fit.
    removed = sum(item.end - item.start for item in items
                  if item.enabled and removes_time(item))
    muted = sum(item.end - item.start for item in items
                if item.enabled and item.kind in ("cut", "filler", "repeat") and is_mute(item))
    enabled_ids: dict[str, str] = {}
    for candidate, rules, join in sorted(pending, key=lambda row: (-row[0].confidence, row[0].item.start)):
        span = candidate.item.end - candidate.item.start
        # `filler_mode: mute` only reaches proposals the detectors made; an AI
        # cut is a judgement about content, and silencing it in place would
        # leave the words' worth of dead air in the show.
        mode = policy.filler_mode if candidate.source in ("filler", "repeat") else "cut"
        # A mute buys no time, so it spends the mute cap (audit_plan checks it
        # separately) instead of the removal budget.
        spent, cap = (muted, "mute cap") if mode == "mute" else (removed, "removal budget")
        if duration <= 0 or (spent + span) / duration >= limit:
            decisions.append(_decision(candidate, "review", [*rules, cap], mode=mode, join=join))
            continue
        if mode == "mute":
            muted += span
        else:
            removed += span
        enabled_ids[candidate.item.id] = mode
        decisions.append(_decision(candidate, "auto", rules, mode=mode, join=join))

    final_items = [
        item.model_copy(update={"enabled": True, "mode": enabled_ids[item.id]})
        if item.id in enabled_ids else item
        for item in items
    ]
    result_plan = working.model_copy(update={"items": final_items})
    audited = audit_plan(result_plan, audio_path, source_sha256=digest)
    if not audited.ok:
        raise AutopilotError("autopilot would produce an invalid plan: " + "; ".join(audited.errors))

    decisions.sort(key=lambda d: (TIERS.index(d["tier"]), -d["confidence"], d["start"]))
    record = _record(result_plan, policy, created, decisions, audited.total_cut_duration, limit,
                     sorted(declined_keys))
    return AutopilotResult(plan=result_plan, record=record)


def _guard_joins(
    plan: EditPlan,
    items: list[PlanItem],
    survivors: list[tuple[_Candidate, list[str]]],
    audio_path: Path,
    config: AppConfig,
    policy: AutopilotConfig,
    transcript: dict | None,
) -> list[tuple[_Candidate, list[str], dict | None, str | None]]:
    """Predict each surviving candidate's join and say which ones to demote.

    One `analyze_joins` call for the whole candidate plan -- every survivor
    enabled together, in the mode it would be enabled in -- because the splice
    engine spends its removal budget join by join in plan order and refines
    each boundary against its neighbours: analysing one candidate at a time
    would predict joins the export will never produce.

    Returns `(candidate, rules, join summary, demotion reason)` per survivor.
    The guard never promotes, never rejects and never touches an item a human
    already enabled -- those never reach this function.
    """
    cfg = splice_mod.splice_config(config)
    if not survivors:
        return []
    if not policy.join_guard:
        return [(candidate, rules, None, None) for candidate, rules in survivors]
    if cfg is None or not cfg.enabled:
        # Nothing to predict with: say so on the decision instead of implying
        # the joins were checked and passed.
        return [(candidate, [*rules, GUARD_OFF_RULE], None, None) for candidate, rules in survivors]

    modes = {
        candidate.item.id: (policy.filler_mode if candidate.source in ("filler", "repeat") else "cut")
        for candidate, _rules in survivors
    }
    trial = [
        item.model_copy(update={"enabled": True, "mode": modes[item.id]}) if item.id in modes else item
        for item in items
    ]
    try:
        joins = splice_mod.analyze_joins(
            plan.model_copy(update={"items": trial}), audio_path, transcript, config,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        # Fail closed: an unanalysable part is one nobody has heard, so its
        # candidates go to the human rather than being enabled unheard.
        reason = f"join analysis unavailable ({type(exc).__name__})"
        return [(candidate, rules, None, reason) for candidate, rules in survivors]

    by_id = {join.cut_id: join for join in joins if join.cut_id is not None}
    guarded: list[tuple[_Candidate, list[str], dict | None, str | None]] = []
    for candidate, rules in survivors:
        join = by_id.get(candidate.item.id)
        summary = _join_summary(join) if join is not None else None
        guarded.append((candidate, rules, summary, join_guard_reason(join, cfg)))
    return guarded


def _record(
    plan: EditPlan, policy: AutopilotConfig, created: str, decisions: list[dict], removed: float, limit: float,
    declined: list[str] | None = None,
) -> dict:
    duration = plan.source.duration
    seconds = {
        tier: sum(d["end"] - d["start"] for d in decisions if d["tier"] == tier) for tier in ("auto", "review")
    }
    return {
        "schema": SCHEMA_ID,
        "created": created,
        "mode": policy.mode,
        "source_sha256": plan.source.sha256,
        "policy": _policy_document(policy),
        "decisions": decisions,
        "declined": list(declined or []),
        "summary": {
            "auto": sum(d["tier"] == "auto" for d in decisions),
            "review": sum(d["tier"] == "review" for d in decisions),
            "rejected": sum(d["tier"] == "rejected" for d in decisions),
            "seconds_auto": round(seconds["auto"], 3),
            "seconds_review": round(seconds["review"], 3),
            "removed_fraction": round(removed / duration, 6) if duration > 0 else 0.0,
            "limit_fraction": limit,
        },
    }


# --- record on disk ---------------------------------------------------------


def record_path(part_dir: Path) -> Path:
    return Path(part_dir) / RECORD_NAME


def empty_record(source_sha256: str, *, created: str | None = None, declined: list[str] | None = None,
                 policy: AutopilotConfig | None = None) -> dict:
    """The record for a part whose human declined a candidate before any run.

    Zeroed rather than absent: the queue's declined set has to survive even
    when nobody has pressed "Run autopilot" yet.
    """
    policy = policy or AutopilotConfig()
    return {
        "schema": SCHEMA_ID,
        "created": created or datetime.now(timezone.utc).isoformat(),
        "mode": policy.mode,
        "source_sha256": source_sha256,
        "policy": _policy_document(policy),
        "decisions": [],
        "declined": list(declined or []),
        "summary": {"auto": 0, "review": 0, "rejected": 0, "seconds_auto": 0.0,
                    "seconds_review": 0.0, "removed_fraction": 0.0, "limit_fraction": 0.0},
    }


def write_record(part_dir: Path, record: dict) -> Path:
    """Replace the part's autopilot.json atomically (latest run only)."""
    path = record_path(part_dir)
    raw = json.dumps(record, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    handle, name = tempfile.mkstemp(prefix=".autopilot-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return path


def read_record(part_dir: Path) -> dict | None:
    path = record_path(part_dir)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("schema") != SCHEMA_ID:
        return None
    # Records written before declines were persisted carry no field at all;
    # every reader (the endpoint, the run stage) sees the same list either way.
    record["declined"] = record_declined(record)
    return record
