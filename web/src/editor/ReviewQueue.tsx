import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { PlanItem } from "../api/types";
import type { AutopilotDecision, AutopilotRecord, AutopilotRunResult, AutopilotTier } from "./autopilotApi";
import { fetchAutopilot, isQueueCandidate, runAutopilot } from "./autopilotApi";
import { useLocale } from "../i18n";
import { formatDecimal, formatTimeTenths } from "../lib/format";
import "./inspector.css";

export interface ReviewQueueProps {
  id: string; part: string; profile: string; revision: string; items: PlanItem[];
  disabled: boolean; dirty: boolean; aiReady: boolean;
  onRun: (result: AutopilotRunResult) => void;
  onSelect: (range: { start: number; end: number }, itemId?: string) => void;
  onToggle: (itemId: string) => void;
  onAcceptMany: (itemIds: string[]) => void;
  onAudition: (mode: "cut" | "original", itemId: string) => void;
}

const TIERS: AutopilotTier[] = ["auto", "review", "rejected"];
const TIER_DOT: Record<AutopilotTier, string> = { auto: "green", review: "amber", rejected: "red" };
const VOTES = ["approve", "reject", "abstain", "error", "unconfigured"] as const;

interface QueueRow {
  item: PlanItem;
  decision: AutopilotDecision | null;
  tier: AutopilotTier;
  confidence: number;
}

/** Same rule as the backend: explicit confidence, else parsed from the proposal reason. */
function rowConfidence(item: PlanItem): number {
  const explicit = (item as { confidence?: number | null }).confidence;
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
  const [showSkipped, setShowSkipped] = useState(false);
  const storageKey = `autopilot.queue.skipped:${id}:${part}`;
  const [skipped, setSkipped] = useState<string[]>(() => readSkipped(storageKey));
  const [storageFailed, setStorageFailed] = useState(false);

  const recordQuery = useQuery({
    queryKey: ["autopilot", id, part],
    queryFn: () => fetchAutopilot(id, part),
  });
  const record = ranRecord ?? recordQuery.data ?? null;

  const rows = useMemo<QueueRow[]>(() => {
    const byId = new Map(items.map(item => [item.id, item]));
    const seen = new Set<string>();
    const built: QueueRow[] = [];
    for (const decision of record?.decisions ?? []) {
      const item = byId.get(decision.item_id);
      if (!item) continue;
      seen.add(item.id);
      built.push({ item, decision, tier: decision.tier, confidence: decision.confidence });
    }
    for (const item of items) {
      if (seen.has(item.id) || item.enabled || !isQueueCandidate(item)) continue;
      built.push({ item, decision: null, tier: "review", confidence: rowConfidence(item) });
    }
    return built.sort((a, b) => b.confidence - a.confidence || a.item.start - b.item.start);
  }, [items, record]);

  const visible = showSkipped ? rows : rows.filter(row => !skipped.includes(row.item.id));
  const pendingAuto = rows.filter(row => row.tier === "auto" && !row.item.enabled).map(row => row.item.id);

  async function handleRun() {
    if (dirty && typeof window.confirm === "function" && !window.confirm(t("editor.queue.dirtyConfirm"))) return;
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

  function handleSkip(itemId: string) {
    const next = skipped.includes(itemId) ? skipped : [...skipped, itemId];
    setSkipped(next);
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(next));
    } catch {
      setStorageFailed(true);
    }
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
        return (
          <div key={tier} data-tier={tier}>
            <div className="queue-group-head">
              <span className={`status-dot ${TIER_DOT[tier]}`} />
              <span className="label-caps">{t(`editor.queue.tier.${tier}`)}</span>
              <span className="mono">{t("editor.queue.groupCount", { count: group.length })}</span>
            </div>
            {group.map(({ item, decision, confidence }) => (
              <div className="queue-row" key={item.id} data-item={item.id}>
                <button
                  className="editor-range"
                  title={t("editor.queue.selectRange")}
                  onClick={() => props.onSelect({ start: item.start, end: item.end }, item.id)}
                >
                  <span className="mono">
                    {formatTimeTenths(item.start, locale)} – {formatTimeTenths(item.end, locale)}
                  </span>
                  <span>{decision?.reason ?? item.reason}</span>
                </button>
                <span className="label-caps">{kindLabel(decision?.kind ?? item.kind)}</span>
                <span className="queue-conf" title={t("editor.queue.confidence")}>
                  <span className={`queue-bar${confidence < 0.5 ? " low" : ""}`}>
                    <i style={{ width: `${Math.round(Math.min(Math.max(confidence, 0), 1) * 100)}%` }} />
                  </span>
                  <span className="mono">{formatDecimal(confidence, locale, 2)}</span>
                </span>
                {decision?.consensus && <span className="label-caps">{t(`editor.consensus.${decision.consensus}`)}</span>}
                <button
                  className="dense-btn"
                  aria-label={t("editor.queue.auditionCutLabel")}
                  disabled={disabled}
                  onClick={() => props.onAudition("cut", item.id)}
                >
                  {t("editor.queue.auditionCut")}
                </button>
                <button
                  className="dense-btn"
                  aria-label={t("editor.queue.auditionOriginalLabel")}
                  disabled={disabled}
                  onClick={() => props.onAudition("original", item.id)}
                >
                  {t("editor.queue.auditionOriginal")}
                </button>
                {item.enabled ? (
                  <span className="label-caps">{t("editor.queue.accepted")}</span>
                ) : (
                  <button className="dense-btn primary" disabled={disabled} onClick={() => props.onToggle(item.id)}>
                    {t("editor.queue.accept")}
                  </button>
                )}
                <button className="dense-btn" disabled={disabled} onClick={() => handleSkip(item.id)}>
                  {t("editor.queue.skip")}
                </button>
                {decision && decision.rules.length > 0 && (
                  <span className="queue-meta">{t("editor.queue.rules")}: {decision.rules.join(" · ")}</span>
                )}
                {!decision && <span className="queue-meta">{t("editor.queue.noDecision")}</span>}
                {decision?.reviews && decision.reviews.length > 0 && (
                  <details>
                    <summary>{t("editor.queue.votes")}</summary>
                    <p>{t("editor.reviewAdvisory")}</p>
                    {decision.reviews.map(review => (
                      <p key={review.provider}>{review.provider}: {voteLabel(review.decision)} · {review.reason}</p>
                    ))}
                  </details>
                )}
              </div>
            ))}
          </div>
        );
      })}

      {skipped.length > 0 && (
        <div className="queue-meta">
          <span>{t("editor.queue.skipped", { count: skipped.length })}</span>
          <button className="dense-btn" onClick={() => setShowSkipped(!showSkipped)}>
            {t(showSkipped ? "editor.queue.hideSkipped" : "editor.queue.showSkipped")}
          </button>
        </div>
      )}
      {storageFailed && <p role="alert">{t("editor.queue.storageFailed")}</p>}
    </section>
  );
}
