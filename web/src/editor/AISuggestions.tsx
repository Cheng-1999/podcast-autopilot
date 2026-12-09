import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchAiSuggestStatus, fetchSavedAISuggestions, suggestCutsAI } from "../api/client";
import type { AISuggestedCut, PlanItem } from "../api/types";
import { suggestionKey, parseSuggestions, serializeSuggestions } from "./suggestionStorage";
import { useLocale } from "../i18n";
import { formatTimeTenths } from "../lib/format";

export function AISuggestions({ id, part, profile, sourceHash, items, disabled, onAccept, onSelect }: {
  id: string; part: string; profile: string; sourceHash: string; items: PlanItem[]; disabled: boolean;
  onAccept: (suggestion: AISuggestedCut) => boolean;
  onSelect: (suggestion: AISuggestedCut) => void;
}) {
  const { t, locale } = useLocale();
  const status = useQuery({ queryKey: ["ai-suggest-status", profile], queryFn: () => fetchAiSuggestStatus(profile) });
  const storageKey = suggestionKey(id, part, profile, sourceHash);
  const [initial] = useState(() => {
    try { return { suggestions: parseSuggestions(localStorage.getItem(storageKey)), failed: false }; }
    catch { return { suggestions: null, failed: true }; }
  });
  const [suggestions, setSuggestions] = useState<AISuggestedCut[] | null>(initial.suggestions);
  const [storageFailed, setStorageFailed] = useState(initial.failed);
  const pending = suggestions?.filter(suggestion => !items.some(item => item.kind === "cut" && item.enabled && Math.abs(item.start - suggestion.start) < 0.000001 && Math.abs(item.end - suggestion.end) < 0.000001));
  function persist(next: AISuggestedCut[]) {
    try { localStorage.setItem(storageKey, serializeSuggestions(next)); setStorageFailed(false); }
    catch { setStorageFailed(true); }
  }
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const ready = status.data?.configured && status.data.executable_available;
  useEffect(() => {
    if (initial.suggestions !== null) return;
    let cancelled = false;
    void fetchSavedAISuggestions(id, part, profile).then(result => {
      if (cancelled || result.source_hash !== sourceHash || !result.suggestions.length) return;
      // A request or dismissal made while recovery was in flight wins.
      setSuggestions(current => current ?? result.suggestions);
    }).catch(err => { if (!cancelled) setError((err as Error).message); });
    return () => { cancelled = true; };
  }, [id, part, profile, sourceHash, initial.suggestions]);
  async function request() {
    setLoading(true); setError("");
    try {
      const result = await suggestCutsAI(id, part, profile);
      // Persist even if navigation unmounted the panel while the CLI ran.
      try { localStorage.setItem(storageKey, serializeSuggestions(result.suggestions)); if (mounted.current) setStorageFailed(false); }
      catch { if (mounted.current) setStorageFailed(true); }
      if (mounted.current) setSuggestions(result.suggestions);
    } catch (err) { if (mounted.current) setError((err as Error).message); }
    finally { if (mounted.current) setLoading(false); }
  }
  return <section className="editor-surface">
    <h2>{t("review.aiSuggest")}</h2>
    <p>{t("editor.suggestionsPersistence")}</p>
    {storageFailed && <div role="alert"><p>{t("editor.suggestionsStorageFailed")}</p>
      {suggestions && <button className="dense-btn" onClick={() => persist(suggestions)}>{t("editor.retryBackup")}</button>}
    </div>}
    {status.isPending ? <p>{t("review.aiSetupChecking")}</p> : status.isError ?
      <p>{t("review.aiSetupCheckFailed", { message: status.error.message })}</p> : !ready && <>
        <p>{t("review.aiSetupUnavailable", { profile })}</p>
        {!status.data.profile_config_found && <p>{t("review.aiSetupMissingProfile", { profile })}</p>}
        {status.data.profile_config_found && !status.data.configured && <p>{t("review.aiSetupMissingCommand", { profile })}</p>}
        {status.data.configured && !status.data.executable_available && <p>{t("review.aiSetupMissingExecutable")}</p>}
        {status.data.reasons.length > 0 && <details><summary>{t("review.aiSetupDetailsLabel")}</summary>{status.data.reasons.map((reason, i) => <p key={i}>{reason}</p>)}</details>}
      </>}
    {!ready && <button className="dense-btn" disabled={status.isFetching} onClick={() => void status.refetch()}>{t(status.isError ? "review.aiSetupRetry" : "review.aiSetupRecheck")}</button>}
    {ready && <button className="dense-btn" disabled={loading || disabled} onClick={() => void request()}>{t(loading ? "review.aiSuggestLoading" : "review.aiSuggest")}</button>}
    {error && <p role="alert">{t("review.aiInvocationFailedPrefix")} {error}</p>}
    {pending?.length === 0 && <p>{t("review.aiSuggestNone")}</p>}
    {pending?.map((suggestion, index) => <div className="editor-item" key={index}>
      <button className="editor-range" onClick={() => onSelect(suggestion)}>
        <span className="mono">{formatTimeTenths(suggestion.start, locale)} – {formatTimeTenths(suggestion.end, locale)}</span>
        <span>{suggestion.reason}</span>
      </button>
      {!suggestion.valid && <span>{suggestion.errors.join("; ")}</span>}
      {suggestion.consensus && <details>
        <summary>{t(`editor.consensus.${suggestion.consensus}`)}</summary>
        <p>{t("editor.reviewAdvisory")}</p>
        {suggestion.reviews?.map(review => <p key={review.provider}>
          {review.provider}: {t(`editor.vote.${review.decision}`)} — {review.reason}
        </p>)}
      </details>}
      <button className="dense-btn" disabled={disabled || !suggestion.valid} onClick={() => {
        // Keep the proposal in the archive. If the draft is undone or lost,
        // it becomes pending again instead of disappearing permanently.
        onAccept(suggestion);
      }}>{t("review.aiSuggestAccept")}</button>
      <button className="dense-btn" onClick={() => {
        const next = suggestions!.filter(candidate => candidate !== suggestion);
        setSuggestions(next); persist(next);
      }}>{t("review.aiSuggestDismiss")}</button>
    </div>)}
  </section>;
}
