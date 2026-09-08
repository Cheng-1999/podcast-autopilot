import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchAiSuggestStatus, suggestCutsAI } from "../api/client";
import type { AISuggestedCut } from "../api/types";
import { useLocale } from "../i18n";
import { formatTimeTenths } from "../lib/format";

export function AISuggestions({ id, part, profile, disabled, onAccept, onSelect }: {
  id: string; part: string; profile: string; disabled: boolean;
  onAccept: (suggestion: AISuggestedCut) => boolean;
  onSelect: (suggestion: AISuggestedCut) => void;
}) {
  const { t, locale } = useLocale();
  const status = useQuery({ queryKey: ["ai-suggest-status", profile], queryFn: () => fetchAiSuggestStatus(profile) });
  const [suggestions, setSuggestions] = useState<AISuggestedCut[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const ready = status.data?.configured && status.data.executable_available;
  async function request() {
    setLoading(true); setError("");
    try {
      const result = await suggestCutsAI(id, part, profile);
      if (mounted.current) setSuggestions(result.suggestions);
    } catch (err) { if (mounted.current) setError((err as Error).message); }
    finally { if (mounted.current) setLoading(false); }
  }
  return <section className="editor-surface">
    <h2>{t("review.aiSuggest")}</h2>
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
    {suggestions?.length === 0 && <p>{t("review.aiSuggestNone")}</p>}
    {suggestions?.map((suggestion, index) => <div className="editor-item" key={index}>
      <button className="editor-range" onClick={() => onSelect(suggestion)}>
        <span className="mono">{formatTimeTenths(suggestion.start, locale)} – {formatTimeTenths(suggestion.end, locale)}</span>
        <span>{suggestion.reason}</span>
      </button>
      {!suggestion.valid && <span>{suggestion.errors.join("; ")}</span>}
      <button className="dense-btn" disabled={disabled || !suggestion.valid} onClick={() => {
        if (onAccept(suggestion)) setSuggestions(current => current!.filter((_, i) => i !== index));
      }}>{t("review.aiSuggestAccept")}</button>
      <button className="dense-btn" onClick={() => setSuggestions(current => current!.filter((_, i) => i !== index))}>{t("review.aiSuggestDismiss")}</button>
    </div>)}
  </section>;
}
