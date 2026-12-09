import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { PlanItem, PlanItemMode } from "../api/types";
import { REMOVABLE_KINDS } from "../api/types";
import type { AutopilotDecision, AutopilotRecord, AutopilotRunResult, AutopilotTier } from "./autopilotApi";
import { declinedKey, fetchAutopilot, isQueueCandidate, patchDeclined, runAutopilot } from "./autopilotApi";
import { fetchLastJoins, joinFlagTitle, joinsByCutId } from "./splicesApi";
import { editorialBadge, severityOf, type EditorialChapter } from "./editorialApi";
import type { QueueAccept } from "./draft";
import { EditorialBlock, SeverityTicks } from "./EditorialBlock";
import { useLocale } from "../i18n";
import { formatDecimal, formatTimeTenths } from "../lib/format";
import "./inspector.css";

export interface ReviewQueueProps {
  id: string; part: string; profile: string; revision: string; items: PlanItem[];
  disabled: boolean; dirty: boolean; aiReady: boolean;
  onRun: (result: AutopilotRunResult) => void;
  onSelect: (range: { start: number; end: number }, itemId?: string) => void;
  /** Accept one row. `mode` carries the row's Cut/Mute choice; callers written
   * before mute existed still work, and an omitted mode changes nothing. */
  onToggle: (itemId: string, mode?: PlanItemMode) => void;
  /** Accept every pending auto row. Each row carries the same Cut/Mute choice
   * the single-row Accept would send, so bulk accept is not a weaker accept. */
  onAcceptMany: (rows: QueueAccept[]) => void;
  onAudition: (mode: "cut" | "original", itemId: string) => void;
  /** Enable a keep mark as a protected region on the draft, undoably. */
  onProtect: (range: { start: number; end: number }) => void;
  /** Start a new episode at a structure boundary the editorial pass found. */
  onSplit: (at: number) => void;
  /** Hand the editorial chapter points to the page; it copies them out. */
  onUseChapters: (chapters: EditorialChapter[]) => void;
}

const TIERS: AutopilotTier[] = ["auto", "review", "rejected"];
/** Where a predicted join's gap comes from. An unknown source is shown as the
 * backend wrote it rather than hidden. */
const GAP_SOURCES = ["natural", "room_tone", "none"] as const;
const TIER_DOT: Record<AutopilotTier, string> = { auto: "green", review: "amber", rejected: "red" };
const VOTES = ["approve", "reject", "abstain", "error", "unconfigured"] as const;

interface QueueRow {
  /** Identity in the declined set: the plan item id, or the range key of a
   * candidate the tier engine never put into the plan. */
  key: string;
  item: PlanItem | null;
  decision: AutopilotDecision | null;
  tier: AutopilotTier;
  confidence: number;
  start: number;
  end: number;
  kind: string;
  reason: string;
  /** "editorial" when the candidate came from the editorial pass. */
  origin: string | null;
  /** Severity 1-3 of the editorial mark behind it, when it has one. */
  severity: number | null;
}

/** Only a removable kind takes a Cut/Mute mode; one list, read in both the row
 * and the bulk accept. */
function isRemovable(kind: string): boolean {
  return REMOVABLE_KINDS.includes(kind as (typeof REMOVABLE_KINDS)[number]);
}

/** Same rule as the backend: explicit confidence, else parsed from the proposal reason. */
function rowConfidence(item: PlanItem): number {
  const explicit = item.confidence;
  if (typeof explicit === "number" && Number.isFinite(explicit)) return explicit;
  if (item.kind === "filler") {
    const match = /p=(\d+\.\d+)/.exec(item.reason);
    return match ? Number(match[1]) : 0;
  }
  if (item.kind === "repeat") {
    const match = /repeat:(\d+\.\d+)/.exec(item.reason);
    return match ? Number(match[1]) : 0;
  }
  return 0;
}

function readSkipped(key: string): string[] {
  try {
    const raw = sessionStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((entry): entry is string => typeof entry === "string") : [];
  } catch {
    return [];
  }
}

export function ReviewQueue(props: ReviewQueueProps) {
  const { id, part, profile, revision, items, disabled, dirty, aiReady } = props;
  const { t, locale } = useLocale();
  const [ranRecord, setRanRecord] = useState<AutopilotRecord | null>(null);
  const [running, setRunning] = useState(false);
  const [runAi, setRunAi] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [declineError, setDeclineError] = useState<string | null>(null);
  const [showSkipped, setShowSkipped] = useState(false);
  // Per-row Cut/Mute choice, kept until the row is accepted. The default comes
  // from the decision, then from the item, then from "cut".
  const [modes, setModes] = useState<Record<string, PlanItemMode>>({});
  const storageKey = `autopilot.queue.skipped:${id}:${part}`;
  const [localDeclined, setLocalDeclined] = useState<string[]>(() => readSkipped(storageKey));
  const [storageFailed, setStorageFailed] = useState(false);

  const recordQuery = useQuery({
    queryKey: ["autopilot", id, part],
    queryFn: () => fetchAutopilot(id, part),
  });
  const record = ranRecord ?? recordQuery.data ?? null;
  // Joins from the last export, if there is one. A part never exported has no
  // receipt, so a failure here is not news and never shows an error row.
  const joinsQuery = useQuery({
    queryKey: ["joins", id, part],
    queryFn: () => fetchLastJoins(id, part),
    retry: false,
  });
  const joins = useMemo(() => joinsByCutId(joinsQuery.data?.joins), [joinsQuery.data]);

  const rows = useMemo<QueueRow[]>(() => {
    const byId = new Map(items.map(item => [item.id, item]));
    const seen = new Set<string>();
    const built: QueueRow[] = [];
    for (const decision of record?.decisions ?? []) {
      const item = decision.item_id ? byId.get(decision.item_id) ?? null : null;
      // A decision naming an item the draft no longer holds has nothing to act on.
      if (decision.item_id && !item) continue;
      if (item) seen.add(item.id);
      built.push({
        key: declinedKey(decision), item, decision,
        // A candidate that never reached the plan is a rejection whatever tier
        // the policy would otherwise have given it.
        tier: item ? decision.tier : "rejected",
        confidence: decision.confidence,
        start: item?.start ?? decision.start,
        end: item?.end ?? decision.end,
        kind: decision.kind,
        reason: decision.reason,
        origin: decision.origin ?? item?.origin ?? null,
        severity: decision.severity ?? item?.severity ?? null,
      });
    }
    for (const item of items) {
      if (seen.has(item.id) || item.enabled || !isQueueCandidate(item)) continue;
      built.push({
        key: item.id, item, decision: null, tier: "review", confidence: rowConfidence(item),
        start: item.start, end: item.end, kind: item.kind, reason: item.reason,
        origin: item.origin ?? null, severity: item.severity ?? null,
      });
    }
    return built.sort((a, b) => b.confidence - a.confidence || a.start - b.start);
  }, [items, record]);

  // The project record is the durable declined set; the browser copy keeps a
  // decline visible when the PATCH could not be written.
  const declined = useMemo(
    () => new Set<string>([...(record?.declined ?? []), ...localDeclined]),
    [record, localDeclined],
  );
  const visible = showSkipped ? rows : rows.filter(row => !declined.has(row.key));
  const pendingAuto: QueueAccept[] = rows
    .filter(row => row.tier === "auto" && row.item && !row.item.enabled && !declined.has(row.key))
    .map(row => ({ id: row.item!.id, mode: isRemovable(row.item!.kind) ? modeOf(row) : undefined }));

  async function handleRun() {
    // The run replaces the plan on disk, not only the draft, so it always asks.
    if (typeof window.confirm === "function" && !window.confirm(t("editor.queue.dirtyConfirm"))) return;
    setRunning(true);
    setRunError(null);
    try {
      const result = await runAutopilot(id, part, revision, profile, runAi);
      setRanRecord(result.autopilot);
      props.onRun(result);
    } catch (error) {
      setRunError(error instanceof Error ? error.message : String(error));
    } finally {
      setRunning(false);
    }
  }

  function persist(next: string[]) {
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(next));
      setStorageFailed(false);
    } catch {
      setStorageFailed(true);
    }
  }

  async function setDeclinedFor(key: string, next: boolean) {
    const local = next ? [...new Set([...localDeclined, key])] : localDeclined.filter(entry => entry !== key);
    setLocalDeclined(local);
    persist(local);
    setDeclineError(null);
    const target = next ? [...new Set([...declined, key])] : [...declined].filter(entry => entry !== key);
    try {
      setRanRecord(await patchDeclined(id, part, revision, target));
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      setDeclineError(`${t("editor.queue.declineFailed")} ${detail}`);
    }
  }

  function modeOf(row: QueueRow): PlanItemMode {
    return modes[row.key] ?? row.decision?.mode ?? row.item?.mode ?? "cut";
  }

  function kindLabel(kind: string): string {
    if (kind === "filler") return t("editor.queue.kind.filler");
    if (kind === "repeat") return t("editor.queue.kind.repeat");
    if (kind === "cut") return t("editor.queue.kind.cut");
    return t("editor.queue.kind.other");
  }

  function voteLabel(decision: string): string {
    const known = VOTES.find(vote => vote === decision);
    return known ? t(`editor.vote.${known}`) : decision;
  }

  const percent = (fraction: number) => formatDecimal(fraction * 100, locale, 1);
  const loading = recordQuery.isPending;
  const hasBoard = Boolean(record) || rows.length > 0;

  return (
    <section className="editor-queue">
      <EditorialBlock
        id={id} part={part} profile={profile} revision={revision} disabled={disabled} dirty={dirty}
        onSelect={props.onSelect} onProtect={props.onProtect} onSplit={props.onSplit} onUseChapters={props.onUseChapters}
      />

      <div className="queue-head">
        <span className="label-caps">{t("editor.queue.title")}</span>
        <button className="dense-btn primary" disabled={disabled || running} onClick={() => void handleRun()}>
          {running ? t("editor.queue.running") : t("editor.queue.run")}
        </button>
        {aiReady && (
          <label>
            <input type="checkbox" checked={runAi} disabled={disabled || running} onChange={event => setRunAi(event.target.checked)} />
            {t("editor.queue.runAi")}
          </label>
        )}
        <button
          className="dense-btn"
          disabled={disabled || running || pendingAuto.length === 0}
          onClick={() => props.onAcceptMany(pendingAuto)}
        >
          {t("editor.queue.acceptAll")}
        </button>
      </div>

      <p>{t("editor.queue.hint")}</p>
      {runError && <p role="alert">{runError}</p>}
      {declineError && <p role="alert">{declineError}</p>}
      {recordQuery.isError && <p role="alert">{(recordQuery.error as Error).message}</p>}
      {loading && <p role="status">{t("editor.loading")}</p>}

      {record && (
        <div className="queue-meta">
          <span className="label-caps">{t("editor.queue.mode")}</span>
          <span>{t(`editor.queue.mode.${record.mode}`)}</span>
          <span className="mono">
            {t("editor.queue.summary", {
              auto: formatDecimal(record.summary.seconds_auto, locale, 1),
              review: formatDecimal(record.summary.seconds_review, locale, 1),
              removed: percent(record.summary.removed_fraction),
              limit: percent(record.summary.limit_fraction),
            })}
          </span>
          <span className="mono">{t("editor.queue.ran", { time: new Date(record.created).toLocaleString(locale) })}</span>
        </div>
      )}

      {!record && !loading && rows.length === 0 && <p>{t("editor.queue.empty")}</p>}
      {hasBoard && visible.length === 0 && <p>{t("editor.queue.noCandidates")}</p>}

      {hasBoard && TIERS.map(tier => {
        const group = visible.filter(row => row.tier === tier);
        // An empty tier is not news; it only costs a row of height.
        if (group.length === 0) return null;
        return (
          <div key={tier} data-tier={tier}>
            <div className="queue-group-head">
              <span className={`status-dot ${TIER_DOT[tier]}`} />
              <span className="label-caps">{t(`editor.queue.tier.${tier}`)}</span>
              <span className="mono">{t("editor.queue.groupCount", { count: group.length })}</span>
            </div>
            {group.map(row => {
              const { item, decision } = row;
              const reviews = decision?.reviews ?? [];
              const isDeclined = declined.has(row.key);
              const join = item ? joins.get(item.id) ?? null : null;
              const badge = editorialBadge(row);
              return (
                <div className="queue-row" key={row.key} data-item={item?.id ?? row.key}>
                  <button
                    className="editor-range mono"
                    title={t("editor.queue.selectRange")}
                    onClick={() => props.onSelect({ start: row.start, end: row.end }, item?.id)}
                  >
                    {formatTimeTenths(row.start, locale)} – {formatTimeTenths(row.end, locale)}
                  </button>
                  <span className="label-caps queue-kind">{kindLabel(row.kind)}</span>
                  {/* One cell, rendered on every row even when it is empty: the
                      badge and its ticks must not add children to the grid, or a
                      badged row pushes its actions onto a second line. */}
                  <span className="queue-mark">
                    {badge && (
                      <span className={`queue-badge kind ${badge}`} data-kind={badge} title={t("editor.queue.editorialOrigin")}>
                        {t(`editor.queue.editorial.${badge}`)}
                      </span>
                    )}
                    {badge && row.severity !== null && (
                      <SeverityTicks severity={row.severity} label={t("editor.editorial.severity", { level: severityOf({ severity: row.severity }) })} />
                    )}
                  </span>
                  <span className="queue-reason" title={row.reason}>{row.reason}</span>
                  <span className="queue-conf" title={t("editor.queue.confidence")}>
                    <span className={`queue-bar${row.confidence < 0.5 ? " low" : ""}`}>
                      <i style={{ width: `${Math.round(Math.min(Math.max(row.confidence, 0), 1) * 100)}%` }} />
                    </span>
                    <span className="mono">{formatDecimal(row.confidence, locale, 2)}</span>
                    {join && join.score !== null && (
                      <span className="mono queue-join" title={t("editor.queue.joinScore")}>{formatDecimal(join.score, locale, 2)}</span>
                    )}
                    {join && join.flags.length > 0 && (
                      <span className="status-dot amber" data-flags={join.flags.join(" ")} title={joinFlagTitle(join.flags, t)} />
                    )}
                  </span>
                  <span className="queue-consensus">
                    {decision?.consensus && (
                      <span className={`queue-badge ${decision.consensus}`} title={t(`editor.consensus.${decision.consensus}`)}>{t(`editor.consensus.${decision.consensus}`)}</span>
                    )}
                  </span>
                  <span className="queue-actions">
                    {isDeclined ? (
                      <>
                        <span className="queue-state">{t("editor.queue.declined")}</span>
                        <button className="dense-btn wide" disabled={disabled} onClick={() => void setDeclinedFor(row.key, false)}>
                          {t("editor.queue.undecline")}
                        </button>
                      </>
                    ) : (
                      <>
                        {item && (
                          <>
                            <button
                              className="dense-btn narrow"
                              aria-label={t("editor.queue.auditionCutLabel")}
                              disabled={disabled}
                              onClick={() => props.onAudition("cut", item.id)}
                            >
                              {t("editor.queue.auditionCut")}
                            </button>
                            <button
                              className="dense-btn narrow"
                              aria-label={t("editor.queue.auditionOriginalLabel")}
                              disabled={disabled}
                              onClick={() => props.onAudition("original", item.id)}
                            >
                              {t("editor.queue.auditionOriginal")}
                            </button>
                            {item.enabled ? (
                              <span className="queue-state">{t("editor.queue.accepted")}</span>
                            ) : (
                              <>
                                {isRemovable(item.kind) && (
                                  <select
                                    className="queue-mode"
                                    aria-label={t("editor.mode.select")}
                                    title={t("editor.mode.hint")}
                                    value={modeOf(row)}
                                    disabled={disabled}
                                    onChange={event => setModes(current => ({ ...current, [row.key]: event.target.value as PlanItemMode }))}
                                  >
                                    <option value="cut">{t("editor.mode.cut")}</option>
                                    <option value="mute">{t("editor.mode.mute")}</option>
                                  </select>
                                )}
                                <button className="dense-btn primary" disabled={disabled} onClick={() => props.onToggle(item.id, isRemovable(item.kind) ? modeOf(row) : undefined)}>
                                  {t("editor.queue.accept")}
                                </button>
                              </>
                            )}
                          </>
                        )}
                        <button className="dense-btn" disabled={disabled} onClick={() => void setDeclinedFor(row.key, true)}>
                          {t("editor.queue.skip")}
                        </button>
                      </>
                    )}
                  </span>
                  <details className="queue-why">
                    <summary>{reviews.length > 0 ? t("editor.queue.votes") : t("editor.queue.rules")}</summary>
                    {!item && <p>{t("editor.queue.notInPlan")}</p>}
                    {decision && decision.rules.length > 0 && <p>{t("editor.queue.rules")}: {decision.rules.join(" · ")}</p>}
                    {/* What the splice guard predicted for this join before any
                        render: the gap it would need and where from, and the
                        crossfade. Flags here are predictions, not measurements,
                        so they read beside the numbers instead of as a score. */}
                    {decision?.join && (
                      <p className="queue-join-summary mono">
                        {t("editor.queue.joinSummary", {
                          gap: decision.join.gap_ms === null ? t("editor.queue.joinGapNone") : formatDecimal(decision.join.gap_ms, locale, 0),
                          source: decision.join.gap_source
                            ? (GAP_SOURCES.includes(decision.join.gap_source as (typeof GAP_SOURCES)[number])
                              ? t(`editor.queue.joinGap.${decision.join.gap_source as (typeof GAP_SOURCES)[number]}`)
                              : decision.join.gap_source)
                            : t("editor.queue.joinGapNone"),
                          crossfade: decision.join.crossfade_ms === null ? "-" : formatDecimal(decision.join.crossfade_ms, locale, 0),
                          refined: `${formatTimeTenths(decision.join.refined[0], locale)} – ${formatTimeTenths(decision.join.refined[1], locale)}`,
                        })}
                        {decision.join.predicted_flags.length > 0 && (
                          <>
                            {" · "}
                            <span className="queue-join-flags" data-flags={decision.join.predicted_flags.join(" ")}>
                              {t("editor.queue.joinPredictedFlags", { flags: joinFlagTitle(decision.join.predicted_flags, t) })}
                            </span>
                          </>
                        )}
                      </p>
                    )}
                    {!decision && <p>{t("editor.queue.noDecision")}</p>}
                    {reviews.length > 0 && <p>{t("editor.reviewAdvisory")}</p>}
                    {reviews.map(review => (
                      <p key={review.provider}>{review.provider}: {voteLabel(review.decision)} · {review.reason}</p>
                    ))}
                  </details>
                </div>
              );
            })}
          </div>
        );
      })}

      {declined.size > 0 && (
        <div className="queue-meta">
          <span>{t("editor.queue.skipped", { count: declined.size })}</span>
          <button className="dense-btn" onClick={() => setShowSkipped(!showSkipped)}>
            {t(showSkipped ? "editor.queue.hideSkipped" : "editor.queue.showSkipped")}
          </button>
        </div>
      )}
      {storageFailed && <p role="alert">{t("editor.queue.storageFailed")}</p>}
    </section>
  );
}
