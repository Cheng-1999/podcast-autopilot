import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchAiSuggestStatus } from "../api/client";
import { useLocale } from "../i18n";
import { formatTimeTenths } from "../lib/format";
import type { Selection } from "./draft";
import {
  EDITORIAL_STYLES, chaptersOf, completedAt, editorialQueryKey, fetchEditorial, marksOfKind,
  marksOfUnknownKind, runEditorial, sectionsOf, severityOf,
  type EditorialChapter, type EditorialMark, type EditorialStyle,
} from "./editorialApi";

export interface EditorialBlockProps {
  id: string;
  part: string;
  profile: string;
  revision: string;
  /** The editor holds the edit lock, or a recovery prompt is open. */
  disabled: boolean;
  /** An unsaved draft changes what the confirm has to say, nothing else. */
  dirty: boolean;
  onSelect: (range: Selection) => void;
  onProtect: (range: Selection) => void;
  /** Start a new episode at this structure boundary. */
  onSplit: (at: number) => void;
  onUseChapters: (chapters: EditorialChapter[]) => void;
}

/** Three ticks, the first `severity` of them filled. Small enough to sit in a
 * queue row without a legend; the title says what it counts. */
export function SeverityTicks({ severity, label }: { severity: number; label: string }) {
  const level = severityOf({ severity });
  return (
    <span className="severity-ticks" role="img" data-severity={level} title={label} aria-label={label}>
      {[1, 2, 3].map(step => <i key={step} className={step <= level ? "on" : ""} />)}
    </span>
  );
}

/** What the AI makes of the episode, above the tiers: the summary, how it
 * flows, what to keep, what to check, where the chapters are. Everything here
 * is reading material with one action each; nothing is applied by the pass. */
export function EditorialBlock(props: EditorialBlockProps) {
  const { id, part, profile, revision, disabled, dirty } = props;
  const { t, locale } = useLocale();
  const queryClient = useQueryClient();
  const [style, setStyle] = useState<EditorialStyle>("natural");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A part that has never been analysed answers 404, which is not an error.
  const runQuery = useQuery({
    queryKey: editorialQueryKey(id, part, profile),
    queryFn: () => fetchEditorial(id, part, profile),
    retry: false,
  });
  // Same query key as AISuggestions: the status is fetched once and shared.
  const status = useQuery({
    queryKey: ["ai-suggest-status", profile],
    queryFn: () => fetchAiSuggestStatus(profile),
    enabled: profile !== "",
  });
  const run = runQuery.data ?? null;
  const keeps = marksOfKind(run, "keep");
  const flags = marksOfKind(run, "flag");
  const sections = sectionsOf(run);
  const chapters = chaptersOf(run);
  const dropped = run?.dropped ?? [];
  // A kind this build does not know about is still work the pass did: show it
  // as text rather than letting it vanish between the groups.
  const others = marksOfUnknownKind(run);
  const candidates = run?.candidates ?? [];

  async function analyze() {
    const provider = status.data?.provider || t("editor.editorial.providerUnknown");
    const lines = [t("editor.editorial.confirm", { provider })];
    // The pass reads the transcript on disk, so an unsaved draft is neither
    // sent nor rewritten. Say it, because the run does write a record.
    if (dirty) lines.push(t("editor.editorial.confirmDirty"));
    // Fail closed: this sends the whole transcript to an external process, so
    // no dialog means no consent, not silent consent.
    if (typeof window.confirm !== "function" || !window.confirm(lines.join("\n"))) return;
    setRunning(true);
    setError(null);
    try {
      const result = await runEditorial(id, part, revision, profile, style);
      queryClient.setQueryData(editorialQueryKey(id, part, profile), result);
      // The cut/tighten candidates the pass derived reach the human through the
      // autopilot board, so the tiers have to be refetched or the run looks
      // like it found nothing.
      await queryClient.invalidateQueries({ queryKey: ["autopilot", id, part] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRunning(false);
    }
  }

  const range = (mark: { start: number; end: number }) => ({ start: mark.start, end: mark.end });
  const rangeButton = (mark: { start: number; end: number }, showEnd = true) => (
    <button
      className="editor-range mono"
      title={t("editor.queue.selectRange")}
      onClick={() => props.onSelect(range(mark))}
    >
      {showEnd
        ? `${formatTimeTenths(mark.start, locale)} – ${formatTimeTenths(mark.end, locale)}`
        : formatTimeTenths(mark.start, locale)}
    </button>
  );
  const markText = (mark: EditorialMark) => mark.title ? `${mark.title}: ${mark.reason}` : mark.reason;

  return (
    <section className="editor-editorial" aria-label={t("editor.editorial.title")}>
      <div className="editorial-head">
        <span className="label-caps">{t("editor.editorial.title")}</span>
        <label>
          {t("editor.editorial.style")}
          <select
            aria-label={t("editor.editorial.style")}
            value={style}
            disabled={disabled || running}
            onChange={event => setStyle(event.target.value as EditorialStyle)}
          >
            {EDITORIAL_STYLES.map(name => (
              <option key={name} value={name}>{t(`editor.editorial.style.${name}`)}</option>
            ))}
          </select>
        </label>
        <button className="dense-btn" disabled={disabled || running} onClick={() => void analyze()}>
          {running ? t("editor.editorial.running") : t("editor.editorial.analyze")}
        </button>
      </div>
      <p>{t("editor.editorial.hint")}</p>
      {error && <p role="alert">{error}</p>}
      {runQuery.isError && <p role="alert">{(runQuery.error as Error).message}</p>}
      {runQuery.isPending && <p role="status">{t("editor.loading")}</p>}
      {!run && !runQuery.isPending && <p className="editorial-empty">{t("editor.editorial.empty")}</p>}

      {run && (
        <>
          <p className="editorial-summary">{run.summary}</p>
          {/* Where the cut and tighten proposals went: into the tiers below, not
             into this block. Without the count a pass that found several reads
             as a pass that found none. */}
          <p className="editorial-candidates">{t("editor.editorial.candidates", { count: candidates.length })}</p>
          {completedAt(run) && (
            <span className="mono editorial-meta">
              {t("editor.editorial.ran", { time: new Date(completedAt(run)!).toLocaleString(locale) })}
            </span>
          )}

          {sections.length > 0 && (
            <div className="editorial-group" data-group="structure">
              <span className="label-caps">{t("editor.editorial.structure")}</span>
              {sections.map((section, index) => (
                <div className="editorial-row" key={`section-${index}`} data-start={section.start}>
                  {rangeButton(section, false)}
                  <span className="editorial-text">{section.title}</span>
                  {/* The pass already found where the topic turns; an episode
                      boundary is the same point, one click away. */}
                  <button
                    className="dense-btn"
                    title={t("editor.editorial.splitHint")}
                    disabled={disabled}
                    onClick={() => props.onSplit(section.start)}
                  >
                    {t("editor.editorial.splitHere")}
                  </button>
                </div>
              ))}
            </div>
          )}

          {keeps.length > 0 && (
            <div className="editorial-group" data-group="keep">
              <span className="label-caps">{t("editor.editorial.keep")}</span>
              {keeps.map((mark, index) => (
                <div className="editorial-row" key={`keep-${index}`} data-start={mark.start}>
                  {rangeButton(mark)}
                  <span className="editorial-text">{markText(mark)}</span>
                  <SeverityTicks severity={severityOf(mark)} label={t("editor.editorial.severity", { level: severityOf(mark) })} />
                  <button
                    className="dense-btn"
                    title={t("editor.editorial.protectTitle")}
                    disabled={disabled}
                    onClick={() => props.onProtect(range(mark))}
                  >
                    {t("editor.editorial.protect")}
                  </button>
                </div>
              ))}
            </div>
          )}

          {flags.length > 0 && (
            <div className="editorial-group" data-group="flag">
              <span className="label-caps">{t("editor.editorial.flag")}</span>
              {flags.map((mark, index) => (
                <div className="editorial-row" key={`flag-${index}`} data-start={mark.start}>
                  {rangeButton(mark)}
                  <span className="editorial-text">{markText(mark)}</span>
                  <SeverityTicks severity={severityOf(mark)} label={t("editor.editorial.severity", { level: severityOf(mark) })} />
                </div>
              ))}
            </div>
          )}

          {chapters.length > 0 && (
            <div className="editorial-group" data-group="chapter">
              <span className="label-caps">{t("editor.editorial.chapters")}</span>
              {chapters.map((chapter, index) => (
                <div className="editorial-row" key={`chapter-${index}`} data-start={chapter.start}>
                  {rangeButton({ start: chapter.start, end: chapter.start }, false)}
                  <span className="editorial-text">{chapter.title}</span>
                </div>
              ))}
              <div className="editorial-row">
                <button className="dense-btn" disabled={disabled} onClick={() => props.onUseChapters(chapters)}>
                  {t("editor.editorial.useChapters")}
                </button>
                <span className="editorial-text">{t("editor.editorial.chaptersHint")}</span>
              </div>
            </div>
          )}

          {others.length > 0 && (
            <div className="editorial-group" data-group="other">
              <span className="label-caps">{t("editor.editorial.other")}</span>
              {others.map((mark, index) => (
                <div className="editorial-row" key={`other-${index}`} data-start={mark.start}>
                  {rangeButton(mark)}
                  <span className="editorial-text">{mark.kind}: {markText(mark)}</span>
                </div>
              ))}
            </div>
          )}

          {dropped.length > 0 && (
            <details className="editorial-dropped">
              <summary>{t("editor.editorial.dropped", { count: dropped.length })}</summary>
              {dropped.map((entry, index) => (
                <p key={`dropped-${index}`}>
                  <span className="mono">
                    {formatTimeTenths(entry.mark.start, locale)} – {formatTimeTenths(entry.mark.end, locale)}
                  </span>
                  {" "}{entry.mark.kind}: {entry.reason}
                </p>
              ))}
            </details>
          )}
        </>
      )}
    </section>
  );
}
