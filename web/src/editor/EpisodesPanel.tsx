import { useState } from "react";
import type { PlanItem, SplitPoint } from "../api/types";
import { useLocale } from "../i18n";
import { formatTimeTenths } from "../lib/format";
import { isSplitError, addSplit, editId, editedDuration, episodesOf, nextEpisodeNumber, numberedSplits, removeSplit, updateSplit } from "./draft";

export interface EpisodesPanelProps {
  splits: SplitPoint[];
  items: PlanItem[];
  duration: number;
  /** Playhead, which is where a new split goes. */
  time: number;
  baseEpisode: number;
  baseTitle: string;
  disabled: boolean;
  /** One undoable change; the page wraps it in `change()`. */
  onChange: (splits: SplitPoint[]) => void;
  onSeek: (seconds: number) => void;
}

/** Edit the recording once, then mark where the episodes begin. Every row after
 * the first belongs to a split: its number and title are edited in place, its
 * range is read from the splits around it, and Remove takes it back. */
export function EpisodesPanel({ splits, items, duration, time, baseEpisode, baseTitle, disabled, onChange, onSeek }: EpisodesPanelProps) {
  const { t, locale } = useLocale();
  const [error, setError] = useState("");
  // What is being typed, before it is committed. Typing a title one keystroke
  // at a time must not leave twenty steps on the undo stack, so the field is
  // local until it is left or Enter is pressed.
  const [pending, setPending] = useState<{ id: string; field: "title" | "episode"; value: string } | null>(null);
  const episodes = episodesOf(splits, duration, { episode: baseEpisode, title: baseTitle });
  const typed = (id: string, field: "title" | "episode") => pending && pending.id === id && pending.field === field ? pending.value : null;

  /** Every write goes through here: a refused split names its reason and the
   * plan item it collided with, and leaves the draft untouched. */
  function attempt(next: () => SplitPoint[]) {
    try {
      onChange(next());
      setError("");
    } catch (err) {
      const reason = (err as Error).message;
      const itemId = (err as { itemId?: string }).itemId ?? "";
      setError(isSplitError(reason) ? t(`editor.split.${reason}`, { item: itemId }) : reason);
    }
  }

  /** Commit what was typed into one row, as one undoable change. */
  function commit(id: string) {
    const entry = pending;
    setPending(null);
    if (!entry || entry.id !== id) return;
    if (entry.field === "title") {
      if (splits.find(split => split.id === id)?.title === entry.value) return;
      attempt(() => updateSplit(splits, items, id, { title: entry.value }, duration));
      return;
    }
    const episode = Number.parseInt(entry.value, 10);
    const numbered = numberedSplits(splits, baseEpisode);
    if (!Number.isFinite(episode) || episode < 1 || numbered.find(split => split.id === id)?.episode === episode) return;
    // Two episodes with one number assemble to the same `out/<ep>/epNN/epNN.mp3`
    // and one silently overwrites the other, which the plan audit does not
    // catch -- so the number is refused here, where it is typed.
    if (episode === baseEpisode || numbered.some(split => split.id !== id && split.episode === episode)) {
      setError(t("editor.episodes.duplicate", { episode }));
      return;
    }
    attempt(() => updateSplit(splits, items, id, { episode }, duration));
  }

  return <section className="editor-episodes" aria-label={t("editor.episodes.title")}>
    <div className="episodes-head">
      <span className="label-caps">{t("editor.episodes.title")}</span>
      <span className="mono tabular-nums">{t("editor.episodes.count", { count: episodes.length })}</span>
      <button className="dense-btn" disabled={disabled || duration <= 0}
        onClick={() => attempt(() => addSplit(splits, items, time, duration, editId("split"), nextEpisodeNumber(splits, baseEpisode)))}>
        {t("editor.episodes.add")}
      </button>
    </div>
    <p>{t("editor.episodes.hint")}</p>
    {error && <p role="alert">{error}</p>}
    <div className="episodes-rows">
      {episodes.map(episode => <div className="episode-row" key={episode.splitId ?? "manifest"} data-split={episode.splitId ?? ""} data-episode={episode.episode}>
        {episode.splitId
          ? <input className="dense-input episode-number mono tabular-nums" type="number" min="1" step="1" disabled={disabled}
              value={typed(episode.splitId, "episode") ?? String(episode.episode)}
              aria-label={t("editor.episodes.number")}
              onChange={event => setPending({ id: episode.splitId!, field: "episode", value: event.target.value })}
              onBlur={() => commit(episode.splitId!)}
              onKeyDown={event => { if (event.key === "Enter") commit(episode.splitId!); }} />
          : <span className="episode-number mono tabular-nums" aria-label={t("editor.episodes.number")}>{episode.episode}</span>}
        {episode.splitId
          ? <input className="dense-input episode-title" type="text" disabled={disabled}
              value={typed(episode.splitId, "title") ?? episode.title}
              aria-label={t("editor.episodes.titleLabel")} placeholder={t("editor.episodes.untitled")}
              onChange={event => setPending({ id: episode.splitId!, field: "title", value: event.target.value })}
              onBlur={() => commit(episode.splitId!)}
              onKeyDown={event => { if (event.key === "Enter") commit(episode.splitId!); }} />
          : <span className="episode-title">{episode.title || t("editor.episodes.untitled")}</span>}
        <button className="editor-range mono tabular-nums" disabled={disabled} title={t("editor.episodes.seek")}
          onClick={() => onSeek(episode.start)}>
          {formatTimeTenths(episode.start, locale)} / {formatTimeTenths(episode.end, locale)}
        </button>
        <span className="mono tabular-nums episode-edited" title={t("editor.episodes.edited")}>
          {formatTimeTenths(editedDuration(items, episode.start, episode.end), locale)}
        </span>
        {episode.splitId
          ? <button className="dense-btn" disabled={disabled}
              onClick={() => attempt(() => removeSplit(splits, episode.splitId!))}>{t("editor.episodes.remove")}</button>
          : <span className="episode-source">{t("editor.episodes.first")}</span>}
      </div>)}
    </div>
  </section>;
}
