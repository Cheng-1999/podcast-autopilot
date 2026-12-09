import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listAIRuns, getAIRun } from "./api";
import type { AISuggestedCut } from "../api/types";
import { useLocale } from "../i18n";
import { formatTimeTenths } from "../lib/format";

export function AIReviewHistory({ id, part, profile, disabled, onAccept, onSelect }: {
  id: string;
  part: string;
  profile: string;
  disabled: boolean;
  onAccept: (suggestion: AISuggestedCut) => boolean;
  onSelect: (suggestion: AISuggestedCut) => void;
}) {
  const { t, locale } = useLocale();
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  const runsQuery = useQuery({
    queryKey: ["ai-runs", id, part, profile, offset],
    queryFn: () => listAIRuns(id, part, profile, offset),
    enabled: open,
  });

  const runDetailQuery = useQuery({
    queryKey: ["ai-run-detail", id, part, profile, selectedRunId],
    queryFn: () => getAIRun(id, part, selectedRunId!, profile),
    enabled: open && Boolean(selectedRunId),
  });

  const runs = runsQuery.data?.runs ?? [];
  const total = runsQuery.data?.total ?? 0;
  const detail = runDetailQuery.data;

  return (
    <details className="editor-surface" onToggle={e => {
      if (e.target !== e.currentTarget) return;
      setOpen(e.currentTarget.open);
      if (!e.currentTarget.open) setSelectedRunId(null);
    }}>
      <summary>{t("editor.aiHistory")}{total > 0 ? ` (${total})` : ""}</summary>
      <p>{t("editor.aiHistoryHint")}</p>
      <p>{t("editor.aiRunHint")}</p>

      {runsQuery.isPending && <p role="status">{t("editor.loading")}</p>}
      {runsQuery.isError && <p role="alert">{runsQuery.error.message}</p>}

      {!selectedRunId ? (
        <>
          {runs.length === 0 && !runsQuery.isPending && <p>{t("editor.aiHistoryEmpty")}</p>}
          {runs.map(run => {
            const completedAt = run.provenance?.completed_at
              ? new Date(run.provenance.completed_at).toLocaleString(locale)
              : run.id.slice(0, 8);
            const reviewerNames = run.provenance?.reviewers?.map(r => r.provider).join(", ") || "";
            return (
              <div className="editor-toolbar" key={run.id}>
                <span>
                  {completedAt} · {run.id.slice(0, 8)}
                  {run.suggestion_count !== undefined && ` · ${t("editor.candidatesCount", { count: run.suggestion_count })}`}
                  {reviewerNames && ` · [${reviewerNames}]`}
                </span>
                <button
                  className="dense-btn"
                  disabled={disabled || !run.readable}
                  onClick={() => setSelectedRunId(run.id)}
                >
                  {t(!run.readable ? "editor.runUnreadable" : "editor.loadRun")}
                </button>
              </div>
            );
          })}
          <div className="editor-toolbar">
            <button
              className="dense-btn"
              disabled={disabled || offset === 0}
              onClick={() => setOffset(Math.max(0, offset - 20))}
            >
              {t("editor.previousRuns")}
            </button>
            <button
              className="dense-btn"
              disabled={disabled || offset + 20 >= total}
              onClick={() => setOffset(offset + 20)}
            >
              {t("editor.olderRuns")}
            </button>
            <button
              className="dense-btn"
              disabled={disabled || runsQuery.isFetching}
              onClick={() => void runsQuery.refetch()}
            >
              {t("editor.refreshRuns")}
            </button>
          </div>
        </>
      ) : (
        <section className="editor-run-detail">
          <div className="editor-toolbar">
            <button className="dense-btn" onClick={() => setSelectedRunId(null)}>
              ← {t("editor.backToHistory")}
            </button>
            {runDetailQuery.isFetching && <span role="status">{t("editor.loading")}</span>}
          </div>
          {runDetailQuery.isError && <p role="alert">{runDetailQuery.error.message}</p>}
          {detail && !runDetailQuery.isError && (
            <>
              <p>{t("editor.aiRunUnverified")}</p>
              {detail.provenance && (
                <div className="editor-provenance">
                  <p>
                    <strong>{t("editor.runTimestamp", { time: new Date(detail.provenance.completed_at).toLocaleString(locale) })}</strong>
                    {detail.provenance.proposer && ` · ${t("editor.runProposer", { mode: detail.provenance.proposer.mode })}`}
                  </p>
                  {detail.provenance.reviewers && detail.provenance.reviewers.length > 0 && (
                    <p>
                      {t("editor.reviewersLabel")}:{" "}
                      {detail.provenance.reviewers.map(r => `${r.provider} (${r.mode})`).join(" · ")}
                    </p>
                  )}
                </div>
              )}
              {detail.suggestions.length === 0 ? (
                <p>{t("review.aiSuggestNone")}</p>
              ) : (
                detail.suggestions.map((suggestion, index) => (
                  <div className="editor-item" key={index}>
                    <button className="editor-range" onClick={() => onSelect(suggestion)}>
                      <span className="mono">
                        {formatTimeTenths(suggestion.start, locale)} – {formatTimeTenths(suggestion.end, locale)}
                      </span>
                      <span>{suggestion.reason}</span>
                    </button>
                    {!suggestion.valid && <span>{suggestion.errors.join("; ")}</span>}
                    {suggestion.consensus && (
                      <details>
                        <summary>{t(`editor.consensus.${suggestion.consensus}`)}</summary>
                        <p>{t("editor.reviewAdvisory")}</p>
                        {suggestion.reviews?.map(review => (
                          <p key={review.provider}>
                            {review.provider}: {t(`editor.vote.${review.decision}`)} — {review.reason}
                          </p>
                        ))}
                      </details>
                    )}
                    <button
                      className="dense-btn"
                      onClick={() => onSelect(suggestion)}
                    >
                      {t("editor.inspectCandidate")}
                    </button>
                    <button
                      className="dense-btn primary"
                      disabled={disabled || !suggestion.valid}
                      onClick={() => onAccept(suggestion)}
                    >
                      {t("editor.acceptFromHistory")}
                    </button>
                  </div>
                ))
              )}
            </>
          )}
        </section>
      )}
    </details>
  );
}
