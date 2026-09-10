import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listSavedVersions } from "./api";
import { useLocale } from "../i18n";

export function SavedVersions({ id, part, revision, disabled, onRestore }: {
  id: string; part: string; revision: string; disabled: boolean; onRestore: (version: string, drafts: boolean) => void;
}) {
  const { t, locale } = useLocale();
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const [drafts, setDrafts] = useState(false);
  const versions = useQuery({ queryKey: ["editor-history", id, part, revision, offset, drafts], queryFn: () => listSavedVersions(id, part, offset, drafts), enabled: open });
  return <details className="editor-surface" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{t("editor.versions")}</summary>
    <select aria-label={t("editor.backupCollection")} value={drafts ? "drafts" : "saved"} onChange={event => { setDrafts(event.target.value === "drafts"); setOffset(0); }}>
      <option value="saved">{t("editor.versions")}</option><option value="drafts">{t("editor.projectDrafts")}</option>
    </select>
    <p>{t("editor.versionsHint")}</p>
    {versions.isFetching && <p role="status">{t("editor.loading")}</p>}
    {versions.isError && <p role="alert">{versions.error.message}</p>}
    {versions.data?.versions.length === 0 && <p>{t("editor.versionsEmpty")}</p>}
    {versions.data?.versions.map(version => <div className="editor-toolbar" key={version.revision}>
      <span>{new Date(version.archived_at).toLocaleString(locale)} · {version.revision.slice(0, 8)}
        {version.edits !== null && ` · ${t("editor.versionEdits", { count: version.edits })}`}</span>
      <button className="dense-btn" disabled={disabled || !version.compatible || !version.readable} onClick={() => onRestore(version.revision, drafts)}>
        {t(!version.readable ? "editor.versionUnreadable" : !version.compatible ? "editor.versionWrongSource" : "editor.loadVersion")}
      </button>
    </div>)}
    <div className="editor-toolbar">
      <button className="dense-btn" disabled={disabled || offset === 0} onClick={() => setOffset(Math.max(0, offset - 20))}>{t("editor.previousVersions")}</button>
      <button className="dense-btn" disabled={disabled || !versions.data?.has_more} onClick={() => setOffset(offset + 20)}>{t("editor.olderVersions")}</button>
      <button className="dense-btn" disabled={disabled || versions.isFetching} onClick={() => void versions.refetch()}>{t("editor.refreshVersions")}</button>
    </div>
  </details>;
}
