import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchAiSuggestStatus, fetchEpisode, fetchPeaks, fetchTranscript, mediaUrl, parseReapplyOptions, runEpisode } from "../api/client";
import { useLocale } from "../i18n";
import { registerNavigationGuard } from "../lib/navigationGuard";
import { formatTimeTenths } from "../lib/format";
import { loadEditor, saveEditor, loadSavedVersion, backupProjectDraft, auditionSplice, type EditorSnapshot } from "./api";
import { cutlistUrl, startExportJob, startPreviewJob, useRenderJob } from "./renderJobs";
import { SavedVersions } from "./SavedVersions";
import { AIReviewHistory } from "./AIReviewHistory";
import { ChannelMonitor, type MonitorMode } from "./channelMonitor";
import { isSplitError, acceptRows, addSplit, canRevertItem, changeItems, changeSplits, crossfadeCurveOf, cutSelectionResult, editId, isDirty, liftStored, nextEpisodeNumber, numberedSplits, storedHistoryOf, undo, redo, protectSelection, restoreHistory, revertItem, toggleEdit, updateItem, type History, type Selection } from "./draft";
import { Timeline } from "./Timeline";
import { Overview } from "./Overview";
import { EpisodesPanel } from "./EpisodesPanel";
import { EditorTranscript } from "./EditorTranscript";
import { AISuggestions } from "./AISuggestions";
import { ReviewQueue } from "./ReviewQueue";
import { deliverChapters, editorialQueryKey, fetchEditorial, marksOfKind, sectionsOf, type EditorialChapter } from "./editorialApi";
import { QCPanel } from "./QCPanel";
import { JoinStrip } from "./JoinStrip";
import { draftKey, parseDraft, canRestore, type StoredDraft } from "./recovery";
import { REMOVABLE_KINDS, type PlanItemMode } from "../api/types";
import "./editor.css";

export function AudioEditorPage() {
  const { id = "" } = useParams();
  const { t } = useLocale();
  const navigate = useNavigate();
  const { data: episode, error } = useQuery({ queryKey: ["episode", id], queryFn: () => fetchEpisode(id) });
  const [part, setPart] = useState("");
  const guard = useRef<() => boolean>(() => true);
  const parts = episode?.parts_detail?.map(p => p.stem) ?? episode?.parts.map(p => p.replace(/\.[^.]+$/, "")) ?? [];
  const active = parts.includes(part) ? part : parts[0] ?? "";
  const exported = Boolean(episode?.parts_detail?.find(detail => detail.stem === active)?.loudness_after);
  // One header row: identity on the left, part on the right, draft actions last.
  const identity = <>
    <div className="editor-title">
      <button className="dense-btn" onClick={() => { if (guard.current()) navigate(`/episodes/${id}`); }}>{t("nav.back")}</button>
      <h1>{t("editor.title")}</h1><span>{episode?.title}</span>
    </div>
    <select aria-label={t("editor.title")} value={active} onChange={event => { if (guard.current()) setPart(event.target.value); }}>
      {parts.map(stem => <option key={stem}>{stem}</option>)}
    </select>
  </>;
  return <section className="audio-editor">
    {error && <p role="alert">{error.message}</p>}
    {!episode ? <><header className="editor-header">{identity}</header><p>{t("editor.loading")}</p></> :
      !active ? <><header className="editor-header">{identity}</header><p>{t("editor.prepare")}</p></> :
        <EditorSession key={`${id}/${active}`} id={id} part={active} reapply={episode.reapply_command} exported={exported}
          baseEpisode={episode.episode ?? 1} baseTitle={episode.title ?? ""}
          identity={identity} setGuard={fn => { guard.current = fn; }} />}
  </section>;
}

const TABS = ["queue", "edits", "episodes", "ai", "versions", "qc", "preview"] as const;
type Tab = typeof TABS[number];
const TAB_STORAGE = "autopilot.editor.tab";

function storedTab(): Tab {
  try {
    const stored = sessionStorage.getItem(TAB_STORAGE);
    return TABS.includes(stored as Tab) ? stored as Tab : "queue";
  } catch { return "queue"; }
}

function EditorSession({ id, part, reapply, exported, baseEpisode, baseTitle, identity, setGuard }: { id: string; part: string; reapply: string | null; exported: boolean; baseEpisode: number; baseTitle: string; identity: ReactNode; setGuard: (fn: () => boolean) => void }) {
  const { t, locale } = useLocale();
  const navigate = useNavigate();
  const [snapshot, setSnapshot] = useState<EditorSnapshot | null>(null);
  const [history, setHistory] = useState<History>({ past: [], present: { items: [], splits: [] }, future: [] });
  // One stack carries both halves of the draft, so a split is exactly as
  // undoable as a cut and the dirty rule, the backup and the guard see both.
  const { items, splits } = history.present;
  // Every read-only view of the splits takes them with the episode numbers
  // already resolved, so a CLI-made split (no `episode` key at all) draws its
  // real number instead of "undefined". The Episodes tab keeps the raw list:
  // it edits the splits, and must not write a number the human never chose.
  const drawnSplits = useMemo(() => numberedSplits(splits, baseEpisode), [splits, baseEpisode]);
  const [selection, setSelection] = useState<Selection>({ start: 0, end: 0 });
  const [time, setTime] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [offset, setOffset] = useState(0);
  // One id per manual window move, plus when it happened: the playhead stops
  // dragging the view for three seconds so page-scroll never fights the user.
  const [viewMoveId, setViewMoveId] = useState(0);
  const movedViewAt = useRef(0);
  const [busy, setBusy] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [tab, setTab] = useState<Tab>(storedTab);
  const [recovery, setRecovery] = useState<StoredDraft | null>(null);
  const [unreadableBackup, setUnreadableBackup] = useState<string | null>(null);
  const [storageFailed, setStorageFailed] = useState(false);
  const [storageAttempt, setStorageAttempt] = useState(0);
  const [projectBackup, setProjectBackup] = useState<"pending" | "saved" | "failed" | "">("");
  const [projectBackupItems, setProjectBackupItems] = useState("");
  const [projectBackupError, setProjectBackupError] = useState("");
  // `blob` separates the old synchronous render (an object URL this tab owns
  // and must revoke) from a job's media URL (owned by the server).
  const [preview, setPreview] = useState<{ url: string; items: string; blob: boolean } | null>(null);
  // The moment the export landed, not a formatted string: the line is formatted
  // at render, so switching the UI language re-reads the same instant instead of
  // re-running the export-done side effects against the current clock.
  const [exportInfo, setExportInfo] = useState<{ at: Date; flagged: number } | null>(null);
  // Bumped after an export so the QC tab re-reads the joins it just wrote.
  const [qcRefresh, setQcRefresh] = useState(0);
  const job = useRenderJob();
  const queryClient = useQueryClient();
  // The draft a running preview job was submitted for: the stale check has to
  // compare against that, not against whatever the draft is when it lands.
  const previewItems = useRef("");
  /** The finished job whose completion has already been acted on. */
  const handledJob = useRef<string | null>(null);
  const [selectedItemId, setSelectedItemId] = useState<string | null>(null);
  const [preRoll, setPreRoll] = useState<number>(1.5);
  const [postRoll, setPostRoll] = useState<number>(1.5);
  const [auditioning, setAuditioning] = useState<"cut" | "original" | null>(null);
  const [auditionUrl, setAuditionUrl] = useState<string | null>(null);
  const auditionAudio = useRef<HTMLAudioElement>(null);
  const [crossfadeCurve, setCrossfadeCurve] = useState<string>("tri");
  const [playing, setPlaying] = useState(false);
  useEffect(() => () => { if (auditionUrl) URL.revokeObjectURL(auditionUrl); }, [auditionUrl]);
  const audio = useRef<HTMLAudioElement>(null);
  const monitor = useRef<ChannelMonitor | null>(null);
  const [monitorMode, setMonitorMode] = useState<MonitorMode>("stereo");
  const [monitorBusy, setMonitorBusy] = useState(false);
  useEffect(() => () => { monitor.current?.dispose(); monitor.current = null; }, []);
  const editedAudio = useRef<HTMLAudioElement>(null);
  const stopAt = useRef<number | null>(null);
  const mounted = useRef(true);
  const loadingGeneration = useRef(0);
  const initializedView = useRef(false);
  // An autopilot run leaves the pre-run recovery draft in place: Undo is the
  // in-app way back, and the stored draft is the way back after a crash.
  const keepDraft = useRef(false);
  const { data: peaks, error: peaksError } = useQuery({ queryKey: ["peaks", id, part], queryFn: () => fetchPeaks(id, part) });
  const { data: transcript } = useQuery({ queryKey: ["transcript", id, part], queryFn: () => fetchTranscript(id, part) });
  // Same query key as the Queue's editorial block: one fetch feeds both, so a
  // new pass paints the transcript without a second request.
  const { data: editorial } = useQuery({
    queryKey: editorialQueryKey(id, part, snapshot?.plan.profile.name ?? ""),
    queryFn: () => fetchEditorial(id, part, snapshot?.plan.profile.name ?? ""),
    enabled: Boolean(snapshot),
    retry: false,
  });
  const editorialKeeps = useMemo(() => marksOfKind(editorial, "keep").map(mark => ({ start: mark.start, end: mark.end })), [editorial]);
  const editorialStructure = useMemo(() => sectionsOf(editorial).map(section => ({ start: section.start, title: section.title })), [editorial]);
  const [chaptersNotice, setChaptersNotice] = useState("");
  /** What the last cut absorbed, tagged with the draft it describes: the line
   * belongs to that one click and disappears with the next edit. */
  const [cutNotice, setCutNotice] = useState<{ key: string; text: string } | null>(null);
  /** The chapter JSON on screen, used whenever the clipboard is unavailable. */
  const [chaptersText, setChaptersText] = useState("");
  const profileName = snapshot?.plan.profile.name ?? "";
  // Same query key as AISuggestions: the status is fetched once and shared.
  const aiStatus = useQuery({ queryKey: ["ai-suggest-status", profileName], queryFn: () => fetchAiSuggestStatus(profileName), enabled: profileName !== "" });
  const aiReady = Boolean(aiStatus.data?.configured && aiStatus.data.executable_available);
  const itemsKey = JSON.stringify(items);
  // The chapter notice describes one click, not the session: the next draft
  // change retires it and the JSON box with it.
  useEffect(() => { setChaptersNotice(""); setChaptersText(""); }, [itemsKey]);
  const backupIdentity = JSON.stringify([snapshot?.revision, itemsKey, JSON.stringify(splits), crossfadeCurve]);
  const backupStatus = projectBackupItems === backupIdentity ? projectBackup : "pending";
  // The crossfade curve is exported audio, not a viewing preference: it counts
  // as an unsaved change everywhere items do.
  const dirty = isDirty(snapshot, history.present, { crossfadeCurve });
  const renderConf = () => ({ ...((snapshot?.plan.render as Record<string, unknown>) ?? {}), crossfade_curve: crossfadeCurve });
  const backupPending = recovery !== null || unreadableBackup !== null;
  const stale = preview !== null && preview.items !== itemsKey;
  const duration = snapshot?.plan.source.duration ?? 0;
  const span = duration / (zoom || 1) || duration;
  const maxOffset = Math.max(0, duration - span);
  const windowStart = Math.min(Math.max(0, offset), maxOffset);
  useEffect(() => {
    if (!snapshot || !dirty || backupPending || busy) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setProjectBackupItems(backupIdentity);
      setProjectBackup("pending");
      void backupProjectDraft(id, part, snapshot.revision, items, splits, { ...((snapshot.plan.render as Record<string, unknown>) ?? {}), crossfade_curve: crossfadeCurve }, history)
        .then(() => { if (!cancelled) setProjectBackup("saved"); })
        .catch(err => { if (!cancelled) { setProjectBackup("failed"); setProjectBackupError((err as Error).message); } });
    }, 1500);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [id, part, snapshot, history.present, backupIdentity, crossfadeCurve, dirty, backupPending, busy, storageAttempt]);
  const validRange = Number.isFinite(selection.start) && Number.isFinite(selection.end) && selection.start >= 0 && selection.end <= duration && selection.end - selection.start >= 0.01;
  const reload = useCallback(async (offerRecovery = true) => {
    const generation = ++loadingGeneration.current;
    setBusy(true); setError("");
    try {
      const result = await loadEditor(id, part);
      if (!mounted.current || generation !== loadingGeneration.current) return;
      setSnapshot(result); setHistory({ past: [], present: { items: result.plan.items, splits: result.plan.splits ?? [] }, future: [] }); setSaved(false);
      setCrossfadeCurve(crossfadeCurveOf(result.plan.render));
      keepDraft.current = false;
      if (!initializedView.current) {
        initializedView.current = true;
        if (result.plan.source.duration > 10) setZoom(result.plan.source.duration / 10);
      }
      setPreview(null);
      try {
        if (offerRecovery) {
          const raw = sessionStorage.getItem(draftKey(id, part));
          const parsed = parseDraft(raw);
          setRecovery(parsed);
          setUnreadableBackup(raw !== null && !parsed ? raw : null);
        } else { sessionStorage.removeItem(draftKey(id, part)); setRecovery(null); setUnreadableBackup(null); }
      } catch { setStorageFailed(true); }
    } catch (err) { if (mounted.current) setError((err as Error).message); }
    finally { if (mounted.current && generation === loadingGeneration.current) setBusy(false); }
  }, [id, part]);
  useEffect(() => { mounted.current = true; void reload(); return () => { mounted.current = false; }; }, [reload]);
  useEffect(() => {
    // Per-tab storage avoids one editor tab overwriting another tab's draft.
    // Keep an offered recovery untouched until the user restores or discards it.
    if (!snapshot || backupPending) return;
    try {
      if (dirty) {
        keepDraft.current = false;
        const data: StoredDraft = { version: 1, revision: snapshot.revision, sourceHash: snapshot.plan.source.sha256, items, splits, render: { crossfade_curve: crossfadeCurve }, history: storedHistoryOf(history) };
        let raw = JSON.stringify(data);
        // The items are what must not be lost: an undo stack that would push
        // the draft past the cap is dropped before the draft itself is.
        if (raw.length > 4_000_000) raw = JSON.stringify({ ...data, history: undefined });
        if (raw.length > 4_000_000) throw new Error("Draft storage limit reached");
        sessionStorage.setItem(draftKey(id, part), raw);
      } else if (!keepDraft.current) sessionStorage.removeItem(draftKey(id, part));
      setStorageFailed(false);
    } catch { setStorageFailed(true); }
  }, [snapshot, history.present, crossfadeCurve, dirty, backupPending, id, part, storageAttempt]);
  useEffect(() => () => { if (preview?.blob) URL.revokeObjectURL(preview.url); }, [preview]);
  useEffect(() => {
    const check = () => !busy && (!dirty || window.confirm(t("review.leaveConfirm")));
    setGuard(check); registerNavigationGuard(check);
    const unload = (event: BeforeUnloadEvent) => { if (dirty || busy) { event.preventDefault(); event.returnValue = ""; } };
    window.addEventListener("beforeunload", unload);
    return () => { registerNavigationGuard(null); setGuard(() => true); window.removeEventListener("beforeunload", unload); };
  }, [dirty, busy, t, setGuard]);
  useEffect(() => { if (stale) editedAudio.current?.pause(); }, [stale]);
  // A finished job is the only thing that moves the player or the QC tab: a
  // preview loads its media URL, an export refreshes what reads the receipt.
  useEffect(() => {
    if (job.status !== "done" || !job.result || !job.jobId) return;
    // Once per job: a re-render with the same finished job must not re-stamp
    // the export time, throw away a QC measurement or refetch anything.
    if (handledJob.current === job.jobId) return;
    handledJob.current = job.jobId;
    if (job.mode === "preview") setPreview({ url: job.result.url, items: previewItems.current, blob: false });
    else {
      setExportInfo({ at: new Date(), flagged: job.result.joins_flagged ?? 0 });
      setQcRefresh(value => value + 1);
      void queryClient.invalidateQueries({ queryKey: ["episode", id] });
      void queryClient.invalidateQueries({ queryKey: ["joins", id, part] });
    }
  }, [job.status, job.mode, job.result, job.jobId, id, part, queryClient]);
  function selectTab(next: Tab) {
    setTab(next);
    // Per-viewer convenience only: a browser that refuses storage still switches.
    try { sessionStorage.setItem(TAB_STORAGE, next); } catch { /* ignore */ }
  }
  /** Every manual way of moving the window goes through here, so the transcript
   * can follow it and playback can leave it alone for a moment. */
  function moveView(next: number) {
    movedViewAt.current = Date.now();
    setOffset(next);
    setViewMoveId(id => id + 1);
  }
  /** `follow` centres the window when the new playhead is outside it: a word
   * clicked at 03:15 must not leave the waveform showing 00:00–00:10. Callers
   * that place the window themselves (focusRange) pass false. */
  function seek(value: number, follow = true) {
    stopAt.current = null;
    if (audio.current) audio.current.currentTime = value;
    setTime(value);
    if (follow && zoom > 1 && duration > 0 && (value < windowStart || value > windowStart + span))
      setOffset(Math.max(0, Math.min(maxOffset, value - span / 2)));
  }
  /** Every manual way of moving the selection releases the pinned item, so the
   * inspector row and its clip gain always describe what is selected now. */
  function selectRange(range: Selection) {
    setSelection(range);
    setSelectedItemId(null);
  }
  function focusRange(range: Selection, itemId?: string) {
    setSelection(range);
    setSelectedItemId(itemId ?? null);
    moveView(Math.max(0, range.start - 1));
    seek(range.start, false);
  }
  /** A keep mark becomes a protected region on the draft: one undo step, and
   * the same conflict messages a manual protect gives. */
  function protectRange(range: Selection) {
    try {
      const token = Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, "0")).join("");
      // Computed here, not inside the updater: an updater can run during render,
      // where an overlap throw escapes this catch and tears down the editor.
      const next = protectSelection(items, range, duration, `protect-${token}`, t("editor.protectedRegion"));
      setHistory(current => changeItems(current, next));
      setSaved(false); setError("");
    } catch (err) {
      const reason = (err as Error).message;
      setError(t(reason === "overlap" ? "editor.overlapError" : reason === "range" ? "editor.rangeError" : "editor.protectedError"));
    }
  }

  /** A structure boundary becomes an episode boundary: the next episode number,
   * an empty title to fill in on the Episodes tab, one undo step. A refused
   * split says why rather than moving the draft. */
  function splitAt(at: number) {
    try {
      // Computed here, not inside the updater: `addSplit` throws on every
      // refusal, and an updater can run during render, where the throw escapes
      // this catch and tears down the editor instead of showing the message.
      const next = addSplit(splits, items, at, duration, editId("split"), nextEpisodeNumber(splits, baseEpisode));
      setHistory(current => changeSplits(current, next));
      setSaved(false); setError(""); setCutNotice(null);
    } catch (err) {
      const reason = (err as Error).message;
      const itemId = (err as { itemId?: string }).itemId ?? "";
      setError(isSplitError(reason) ? t(`editor.split.${reason}`, { item: itemId }) : reason);
    }
  }

  /** Chapter points leave as JSON on the clipboard, or — on the plain-HTTP LAN
   * URL, where there is no clipboard API at all — in a selectable box below the
   * header. Writing the episode manifest stays a separate, deliberate step that
   * nothing here performs. */
  async function copyChapters(chapters: EditorialChapter[]) {
    const { copied, json } = await deliverChapters(chapters);
    setChaptersText(copied ? "" : json);
    setChaptersNotice(copied
      ? t("editor.editorial.chaptersCopied", { count: chapters.length })
      : t("editor.editorial.chaptersCopyFailed", { count: chapters.length }));
  }

  const cut = useCallback(() => {
    if (busy || backupPending) return;
    try {
      // A larger removal supersedes the enabled cuts inside it rather than
      // being refused by them; the status line says how many it took with it.
      const next = cutSelectionResult(items, selection, duration, editId("manual"));
      setHistory(changeItems(history, next.items)); setError(""); setSaved(false);
      setCutNotice(next.absorbed.length ? { key: JSON.stringify(next.items), text: t(next.absorbed.length === 1 ? "editor.absorbedOne" : "editor.absorbed", { count: next.absorbed.length }) } : null);
    } catch (err) { setError(t((err as Error).message === "protected" ? "editor.protectedError" : (err as Error).message === "overlap" ? "editor.overlapError" : "editor.rangeError")); }
  }, [busy, backupPending, history, items, selection, duration, t]);
  async function playSource() {
    if (!audio.current) return;
    editedAudio.current?.pause();
    try { await audio.current.play(); } catch (err) { setError((err as Error).message); }
  }
  function togglePlayback() {
    stopAt.current = null;
    if (audio.current?.paused) void playSource();
    else audio.current?.pause();
  }
  async function handleAudition(mode: "cut" | "original", cutId?: string) {
    if (!snapshot || busy || auditioning !== null) return;
    setAuditioning(mode); setError("");
    audio.current?.pause(); editedAudio.current?.pause();
    try {
      const blob = await auditionSplice(id, part, {
        revision: snapshot.revision,
        cut_id: cutId,
        start: cutId ? undefined : selection.start,
        end: cutId ? undefined : selection.end,
        pre_roll_s: preRoll,
        post_roll_s: postRoll,
        mode,
        crossfade_ms: (snapshot.plan.render as { crossfade_ms?: number } | undefined)?.crossfade_ms,
        crossfade_curve: crossfadeCurve,
        items: items,
      });
      if (mounted.current) {
        if (auditionUrl) URL.revokeObjectURL(auditionUrl);
        const url = URL.createObjectURL(blob);
        setAuditionUrl(url);
        if (auditionAudio.current) {
          auditionAudio.current.src = url;
          await auditionAudio.current.play().catch(() => {});
        }
      }
    } catch (err) {
      if (mounted.current) setError((err as Error).message);
    } finally {
      if (mounted.current) setAuditioning(null);
    }
  }
  // Keyboard shortcuts read the newest playhead and selection without
  // re-registering the listener on every frame of playback.
  const latest = useRef({ time, validRange, audition: handleAudition });
  latest.current = { time, validRange, audition: handleAudition };
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (busy || backupPending || !snapshot || event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement || event.target instanceof HTMLMediaElement || (event.target instanceof HTMLElement && event.target.isContentEditable)) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        event.preventDefault(); setHistory(current => event.shiftKey ? redo(current) : undo(current));
      } else if (event.key === "Delete") { event.preventDefault(); cut(); }
      else if (event.key === "[" || event.key === "]") {
        event.preventDefault();
        const at = latest.current.time;
        setSelectedItemId(null);
        setSelection(current => event.key === "[" ? { start: at, end: Math.max(at, current.end) } : { start: Math.min(current.start, at), end: at });
      } else if (event.shiftKey && (event.key === "A" || event.key === "B")) {
        event.preventDefault();
        if (latest.current.validRange) void latest.current.audition(event.key === "A" ? "cut" : "original");
      } else if (event.key === " " && !(event.target instanceof HTMLButtonElement)) {
        event.preventDefault(); stopAt.current = null;
        if (audio.current?.paused) { editedAudio.current?.pause(); void audio.current.play().catch(err => setError(err.message)); }
        else audio.current?.pause();
      }
    };
    window.addEventListener("keydown", handler); return () => window.removeEventListener("keydown", handler);
  }, [busy, backupPending, snapshot, cut]);
  async function save(apply = false) {
    if (!snapshot || busy || backupPending) return;
    setBusy(true); setError("");
    try {
      const result = await saveEditor(id, part, snapshot.revision, items, renderConf(), splits);
      // The echoed canonical items and render settings make dirty=false,
      // clearing the backup effect.
      keepDraft.current = false;
      setSnapshot(result); setCrossfadeCurve(crossfadeCurveOf(result.plan.render)); setSaved(true);
      if (apply) { await runEpisode(id, parseReapplyOptions(reapply)); navigate(`/episodes/${id}`); }
    } catch (err) { setError((err as Error).message); }
    finally { if (mounted.current) setBusy(false); }
  }
  /** One button, two servers: a server that takes `Prefer: respond-async`
   * answers 202 and the job carries the render; an older one answers 200 with
   * the WAV and the browser keeps the blob as before. */
  async function render() {
    if (!snapshot || busy || job.active) return;
    // The export line describes a file this preview is not: it goes with the
    // preview it preceded, not with the next one.
    setBusy(true); setRendering(true); setError(""); setExportInfo(null);
    audio.current?.pause(); editedAudio.current?.pause(); auditionAudio.current?.pause();
    previewItems.current = itemsKey;
    try {
      const started = await startPreviewJob(id, part, snapshot.revision, items, renderConf());
      if (!mounted.current) return;
      if (started.blob) setPreview({ url: URL.createObjectURL(started.blob), items: itemsKey, blob: true });
      else job.start(started.jobId, "preview", part);
    } catch (err) { if (mounted.current) setError((err as Error).message); }
    finally { if (mounted.current) { setBusy(false); setRendering(false); } }
  }
  /** Renders `<part>.edited.wav` and its receipt from the saved plan. It never
   * sends the draft: a dirty editor has nothing to export yet. */
  async function exportPart() {
    if (!snapshot || busy || dirty || job.active) return;
    setBusy(true); setError(""); setExportInfo(null); selectTab("preview");
    try {
      const jobId = await startExportJob(id, part, snapshot.revision);
      if (mounted.current) job.start(jobId, "export", part);
    } catch (err) { if (mounted.current) setError((err as Error).message); }
    finally { if (mounted.current) setBusy(false); }
  }
  function acceptSuggestion(suggestion: { start: number; end: number; reason: string }): boolean {
    try {
      const id = editId("ai");
      setHistory(current => changeItems(current, cutSelectionResult(current.present.items, suggestion, duration, id, suggestion.reason).items));
      setSaved(false); setError(""); return true;
    } catch (err) { setError(t((err as Error).message === "protected" ? "editor.protectedError" : (err as Error).message === "overlap" ? "editor.overlapError" : "editor.rangeError")); return false; }
  }
  const selectedItem = selectedItemId ? items.find(it => it.id === selectedItemId) : undefined;
  const matchedItem = selectedItem ?? (validRange ? (items.find(it => Math.abs(it.start - selection.start) < 0.01 && Math.abs(it.end - selection.end) < 0.01) ?? items.find(it => it.kind === "keep" && it.start <= selection.start && it.end >= selection.end)) : undefined);
  const editable = ["cut", "filler", "repeat", "protect"];
  const played = duration > 0 ? Math.max(0, Math.min(100, time / duration * 100)) : 0;
  const shortcuts: Array<[string, string]> = [
    ["Space", `${t("editor.play")} / ${t("editor.pause")}`],
    ["Ctrl+Z", t("editor.undo")],
    ["Ctrl+Shift+Z", t("editor.redo")],
    ["Del", t("editor.cut")],
    ["[", t("editor.shortcutIn")],
    ["]", t("editor.shortcutOut")],
    ["Shift+A", t("editor.shortcutAuditionCut")],
    ["Shift+B", t("editor.shortcutAuditionOriginal")],
  ];
  const panel = (name: Tab, children: ReactNode) =>
    <div className="editor-panel" role="tabpanel" id={`editor-panel-${name}`} aria-labelledby={`editor-tab-${name}`} hidden={tab !== name} key={name}>{children}</div>;
  return <>
    <header className="editor-header">
      {identity}
      {/* The undo depth is state a human can only infer from a disabled button;
          naming it here is what lets a test say the restored stack came back. */}
      <div className="editor-actions" data-undo-depth={history.past.length} data-redo-depth={history.future.length}>
        <button className="dense-btn" disabled={busy || !history.past.length} onClick={() => setHistory(undo)}>{t("editor.undo")}</button>
        <button className="dense-btn" disabled={busy || !history.future.length} onClick={() => setHistory(redo)}>{t("editor.redo")}</button>
        <span className="editor-status" role="status">{dirty ? t("review.unsaved") : saved ? t("editor.saved") : ""}</span>
        {dirty && backupStatus && <span className="editor-backup" role={backupStatus === "failed" ? "alert" : "status"}>{t(`editor.projectBackup.${backupStatus}`)}{backupStatus === "failed" && ` ${projectBackupError}`}</span>}
        {dirty && backupStatus === "failed" && <button className="dense-btn" onClick={() => setStorageAttempt(value => value + 1)}>{t("editor.retryBackup")}</button>}
        <button className="dense-btn" disabled={busy || !snapshot || !dirty} onClick={() => void save()}>{t("common.save")}</button>
        <button className="dense-btn" title={t("editor.exportPartHint")} disabled={busy || backupPending || !snapshot || dirty || job.active} onClick={() => void exportPart()}>{t("editor.exportPart")}</button>
        {/* A running render excludes a pipeline run on the server, so the
            button that would start one is disabled rather than answered 409. */}
        <button data-tour="review-reapply" className="dense-btn primary" disabled={busy || backupPending || !snapshot || job.active} onClick={() => void save(true)}>{t("editor.saveApply")}</button>
        <button className="dense-btn" disabled={busy} onClick={() => { if ((!dirty && !backupPending) || window.confirm(t("review.leaveConfirm"))) void reload(false); }}>{t("editor.reload")}</button>
      </div>
    </header>
    {error && <p className="editor-error" role="alert">{error}</p>}
    {chaptersNotice && <p className="editor-notice" role="status">{chaptersNotice}</p>}
    {cutNotice?.key === itemsKey && <p className="editor-notice" role="status">{cutNotice.text}</p>}
    {/* No clipboard on the LAN's plain-HTTP origin: the JSON has to be readable
        and selectable here, or the action delivers nothing at all. */}
    {chaptersText && <textarea className="editor-chapters-json mono" readOnly rows={8} value={chaptersText}
      aria-label={t("editor.editorial.chaptersJson")} onFocus={event => event.currentTarget.select()} />}
    {storageFailed && <div><p role="alert">{t("editor.storageFailed")}</p><button className="dense-btn" onClick={() => setStorageAttempt(value => value + 1)}>{t("editor.retryBackup")}</button></div>}
    {backupPending && snapshot && <section className="editor-surface" aria-label={t("editor.recoveryTitle")}>
      <h2>{t("editor.recoveryTitle")}</h2>
      <p>{unreadableBackup !== null ? t("editor.unreadableBackup") : recovery && canRestore(recovery, snapshot.revision, snapshot.plan.source.sha256) ? t("editor.recoveryHint") : t("editor.recoveryConflict")}</p>
      <div className="editor-toolbar">
        <button className="dense-btn primary" disabled={busy || !recovery || !canRestore(recovery, snapshot.revision, snapshot.plan.source.sha256)} onClick={() => {
          if (!recovery) return;
          // The stack comes back with the items, so Undo works across a reload
          // or a change of browser; the first Undo still undoes the restore.
          const restored = recovery.splits ?? [];
          setHistory(current => restoreHistory(current, { items: recovery.items, splits: restored }, liftStored(recovery.history, restored)));
          // A draft written before render settings joined the draft keeps the
          // saved plan's own curve.
          if (recovery.render) setCrossfadeCurve(crossfadeCurveOf(recovery.render));
          setRecovery(null);
        }}>{t("editor.restoreDraft")}</button>
        <button className="dense-btn" onClick={() => {
          const url = URL.createObjectURL(new Blob([unreadableBackup ?? JSON.stringify(recovery, null, 2)], { type: "application/json" }));
          const link = document.createElement("a"); link.href = url; link.download = `${part}-draft.json`; link.click();
          window.setTimeout(() => URL.revokeObjectURL(url), 1000);
        }}>{t("editor.downloadDraft")}</button>
        <button className="dense-btn" disabled={busy} onClick={() => {
          if (!window.confirm(t("review.leaveConfirm"))) return;
          try { sessionStorage.removeItem(draftKey(id, part)); setRecovery(null); setUnreadableBackup(null); } catch { setStorageFailed(true); }
        }}>{t("editor.discardDraft")}</button>
      </div>
    </section>}
    {!snapshot ? <p>{busy ? t("editor.loading") : t("editor.prepare")}</p> : <>
      <section className="editor-surface editor-stage">
        <div className="editor-toolbar editor-transport">
          <span className="label-caps">{t("editor.source")}</span>
          <button className="dense-btn transport-play" aria-label={playing ? t("editor.pause") : t("editor.play")}
            disabled={busy || duration <= 0} onClick={togglePlayback}>{playing ? "❚❚" : "▶"}</button>
          <output className="mono transport-clock">{formatTimeTenths(time, locale)} / {formatTimeTenths(duration, locale)}</output>
          <input className="transport-seek" type="range" aria-label={t("editor.playhead")} min="0" max={duration || 1} step="0.1"
            value={Math.min(Math.max(time, 0), duration)} disabled={busy || duration <= 0} onChange={event => seek(event.target.valueAsNumber)}
            style={{ background: `linear-gradient(to right, var(--semantic-blue) ${played}%, var(--surface-elevated) ${played}%)` }} />
          <audio ref={audio} preload="metadata" src={mediaUrl(id, `parts/${part}/${part}.clean.wav`)}
            onPlay={() => { setPlaying(true); editedAudio.current?.pause(); void monitor.current?.resume().catch(err => { audio.current?.pause(); setError(err.message); }); }}
            onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)} onError={() => setError(t("editor.audioError"))}
            onTimeUpdate={() => {
              const source = audio.current!, at = source.currentTime; setTime(at);
              if (stopAt.current !== null && at >= stopAt.current) { source.pause(); stopAt.current = null; return; }
              // DAW page-scroll: the playhead reaching the edge turns the page,
              // unless the user moved the window in the last three seconds.
              if (source.paused || zoom <= 1 || duration <= 0 || Date.now() - movedViewAt.current < 3000) return;
              if (at < windowStart || at >= windowStart + span) setOffset(Math.max(0, Math.min(maxOffset, at)));
            }} />
          <button className="dense-btn" disabled={!validRange || busy} onClick={() => { seek(selection.start); stopAt.current = selection.end; void playSource(); }}>{t("editor.listen")}</button>
          <label>{t("editor.window")}<select aria-label={t("editor.window")} value={zoom === 1 ? "all" : [2, 5, 10, 15, 30, 60].find(seconds => Math.abs(duration / zoom - seconds) < 0.001) ?? "custom"} onChange={event => {
            const width = event.target.value === "all" ? duration : Math.min(duration, Number(event.target.value));
            const currentStart = Math.min(offset, Math.max(0, duration - duration / zoom));
            const anchor = time >= currentStart && time <= currentStart + duration / zoom ? time : currentStart;
            setZoom(duration / width); setOffset(Math.max(0, Math.min(duration - width, anchor - width / 2)));
          }}>
            {[2, 5, 10, 15, 30, 60].map(seconds => <option key={seconds} value={seconds} disabled={seconds >= duration}>{t("editor.secondsWindow", { seconds })}</option>)}
            <option value="all">{t("editor.fitAll")}</option><option value="custom" disabled>{t("editor.customWindow")}</option>
          </select></label>
          <button className="dense-btn" disabled={offset <= 0 || zoom === 1} onClick={() => moveView(Math.max(0, windowStart - span))}>{t("editor.previousWindow")}</button>
          <button className="dense-btn" disabled={offset >= duration - duration / zoom || zoom === 1} onClick={() => moveView(Math.min(maxOffset, offset + span))}>{t("editor.nextWindow")}</button>
          <button className="dense-btn" disabled={!validRange} onClick={() => { const width = Math.min(duration, Math.max(2, (selection.end - selection.start) * 1.4)); setZoom(duration / width); moveView(Math.max(0, selection.start - width * 0.15)); }}>{t("editor.fitSelection")}</button>
          {snapshot.plan.source.channels === 2 && <label>{t("editor.sourceMonitor")}
            <select aria-label={t("editor.sourceMonitor")} value={monitorMode} disabled={monitorBusy} onChange={async event => {
              const mode = event.target.value as MonitorMode;
              if (!audio.current) return;
              setMonitorBusy(true);
              try {
                monitor.current ??= new ChannelMonitor(audio.current);
                await monitor.current.setMode(mode);
                if (mounted.current) setMonitorMode(mode);
              } catch (err) { if (mounted.current) setError((err as Error).message); }
              finally { if (mounted.current) setMonitorBusy(false); }
            }}>
              <option value="stereo">{t("editor.monitorStereo")}</option>
              <option value="left">{t("editor.monitorLeft")}</option>
              <option value="right">{t("editor.monitorRight")}</option>
            </select>
          </label>}
        </div>
        {peaksError && <p role="alert">{peaksError.message}</p>}
        <Overview peaks={peaks?.peaks ?? []} duration={duration} items={items} splits={drawnSplits} offset={offset} span={span} time={time} disabled={busy || backupPending} onOffset={moveView} />
        {/* The minimap is the pointer scrubber; this thin range is its keyboard equivalent. */}
        <label className="editor-scroll">{t("editor.position")}<input type="range" min="0" max={Math.max(0, duration - duration / zoom)} step="0.01" value={Math.min(offset, duration - duration / zoom)} onChange={e => moveView(Number(e.target.value))} /></label>
        <Timeline id={id} part={part} peaks={peaks?.peaks ?? []} duration={duration} items={items} splits={drawnSplits} selection={selection} time={time} zoom={zoom} offset={offset} disabled={busy || backupPending} label={t("editor.hint")} onSelect={selectRange} onSeek={seek} />
        <div className="editor-toolbar editor-selection">
          <label>{t("editor.start")}<input type="number" min="0" max={duration} step="0.01" value={Number.isFinite(selection.start) ? selection.start : ""} disabled={busy} onChange={e => selectRange({ ...selection, start: e.target.valueAsNumber })} /></label>
          <label>{t("editor.end")}<input type="number" min="0" max={duration} step="0.01" value={Number.isFinite(selection.end) ? selection.end : ""} disabled={busy} onChange={e => selectRange({ ...selection, end: e.target.valueAsNumber })} /></label>
          <button className="dense-btn primary" disabled={!validRange || busy || backupPending} onClick={cut}>{t("editor.cut")}</button>
          <button className="dense-btn" disabled={!validRange || busy || backupPending} onClick={() => {
            try {
              const token = Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, "0")).join("");
              setHistory(changeItems(history, protectSelection(items, selection, duration, `protect-${token}`, t("editor.protectedRegion"))));
              setSaved(false); setError("");
            } catch { setError(t("editor.protectedError")); }
          }}>{t("editor.protectSelection")}</button>
          <button className="dense-btn" disabled={!validRange || busy || auditioning !== null} onClick={() => void handleAudition("cut")}>{auditioning === "cut" ? t("editor.auditioning") : t("editor.auditionCut")}</button>
          <button className="dense-btn" disabled={!validRange || busy || auditioning !== null} onClick={() => void handleAudition("original")}>{auditioning === "original" ? t("editor.auditioning") : t("editor.auditionOriginal")}</button>
          <label>{t("editor.auditionPreroll")}<input type="number" min="0.1" max="5" step="0.1" value={preRoll} disabled={busy || auditioning !== null} onChange={e => setPreRoll(e.target.valueAsNumber || 1.5)} /></label>
          <label>{t("editor.auditionPostroll")}<input type="number" min="0.1" max="5" step="0.1" value={postRoll} disabled={busy || auditioning !== null} onChange={e => setPostRoll(e.target.valueAsNumber || 1.5)} /></label>
          <label>{t("editor.crossfadeCurve")}
            <select aria-label={t("editor.crossfadeCurve")} value={crossfadeCurve} disabled={busy} onChange={e => { setCrossfadeCurve(e.target.value); setSaved(false); }}>
              <option value="tri">{t("editor.crossfadeCurveTri")}</option>
              <option value="qsin">{t("editor.crossfadeCurveQsin")}</option>
              <option value="esin">{t("editor.crossfadeCurveEsin")}</option>
              <option value="log">{t("editor.crossfadeCurveLog")}</option>
              <option value="hsin">{t("editor.crossfadeCurveHsin")}</option>
            </select>
          </label>
        </div>
        {matchedItem && (
          <div className="editor-toolbar editor-item-inspector">
            <span className="mono">[{matchedItem.kind}] {matchedItem.reason || matchedItem.id}</span>
            <label>{t("editor.clipGain")}
              <input type="number" min="-12" max="12" step="0.5" value={matchedItem.gain_db ?? 0} disabled={busy || backupPending} onChange={e => {
                const val = e.target.valueAsNumber;
                const gain = Number.isFinite(val) ? val : null;
                setHistory(changeItems(history, updateItem(items, matchedItem.id, { gain_db: gain })));
                setSaved(false);
              }} />
            </label>
            <label>{t("editor.fadeIn")}
              <input type="number" min="0" max="5" step="0.01" value={matchedItem.fade_in_s ?? 0} disabled={busy || backupPending} onChange={e => {
                const val = e.target.valueAsNumber;
                setHistory(changeItems(history, updateItem(items, matchedItem.id, { fade_in_s: Number.isFinite(val) && val > 0 ? val : null })));
                setSaved(false);
              }} />
            </label>
            <label>{t("editor.fadeOut")}
              <input type="number" min="0" max="5" step="0.01" value={matchedItem.fade_out_s ?? 0} disabled={busy || backupPending} onChange={e => {
                const val = e.target.valueAsNumber;
                setHistory(changeItems(history, updateItem(items, matchedItem.id, { fade_out_s: Number.isFinite(val) && val > 0 ? val : null })));
                setSaved(false);
              }} />
            </label>
            {/* Cut removes the span; mute keeps its length and replaces the
                audio with room tone. One undo step either way. */}
            {REMOVABLE_KINDS.includes(matchedItem.kind as (typeof REMOVABLE_KINDS)[number]) && (
              <span className="editor-mode" role="group" aria-label={t("editor.mode.label")} title={t("editor.mode.hint")}>
                <span className="label-caps">{t("editor.mode.label")}</span>
                {(["cut", "mute"] as PlanItemMode[]).map(mode => (
                  <button key={mode} type="button" className={`dense-btn${(matchedItem.mode ?? "cut") === mode ? " primary" : ""}`}
                    aria-pressed={(matchedItem.mode ?? "cut") === mode} disabled={busy || backupPending}
                    onClick={() => {
                      // "cut" is the default: it is cleared, not stored, so a
                      // round trip back leaves the plan exactly as it was.
                      setHistory(changeItems(history, updateItem(items, matchedItem.id, { mode: mode === "mute" ? "mute" : undefined })));
                      setSaved(false);
                    }}>{t(`editor.mode.${mode}`)}</button>
                ))}
              </span>
            )}
            {/* What the splice engine will do to this cut, and the three ways
                to overrule it. Undefined clears the override without leaving a
                null behind in the plan. */}
            <JoinStrip id={id} part={part} revision={snapshot.revision} items={items} item={matchedItem}
              render={renderConf()} disabled={busy || backupPending}
              onOverride={splice => {
                setHistory(changeItems(history, updateItem(items, matchedItem.id, { splice: splice ?? undefined })));
                setSaved(false);
              }} />
          </div>
        )}
        <audio ref={auditionAudio} style={{ display: "none" }} />
        <div className="editor-shortcuts" aria-label={t("editor.shortcuts")}>
          {shortcuts.map(([keys, label]) => <span className="shortcut-chip" key={keys}><kbd className="kbd-hint">{keys}</kbd>{label}</span>)}
        </div>
      </section>
      <div className="editor-columns">
        <div className="editor-transcript">
          <EditorTranscript segments={transcript?.segments ?? []} items={items} currentTime={time} disabled={busy || backupPending}
            viewStart={windowStart} viewMoveId={viewMoveId} keeps={editorialKeeps} structure={editorialStructure} splits={drawnSplits}
            onSeek={seek} onSelect={selectRange} onSelectItem={setSelectedItemId} />
        </div>
        <div className="editor-inspector">
          <div className="editor-tabs" role="tablist" aria-label={t("editor.inspector")}>
            {TABS.map(name => <button key={name} type="button" role="tab" id={`editor-tab-${name}`} aria-controls={`editor-panel-${name}`}
              aria-selected={tab === name} className={`dense-btn${tab === name ? " primary" : ""}`} onClick={() => selectTab(name)}>{t(`editor.tab.${name}`)}</button>)}
          </div>
          {panel("queue", <ReviewQueue id={id} part={part} profile={snapshot.plan.profile.name} revision={snapshot.revision} items={items}
            disabled={busy || backupPending} dirty={dirty} aiReady={aiReady}
            onRun={result => {
              // One undo step back to the pre-run draft; the stored recovery
              // draft stays until the next edit or save.
              keepDraft.current = true;
              setSnapshot({ plan: result.plan, revision: result.revision });
              setHistory(current => changeItems(current, result.plan.items));
              setCrossfadeCurve(crossfadeCurveOf(result.plan.render));
              setPreview(null); setSaved(false); setError("");
            }}
            onSelect={(range, itemId) => focusRange(range, itemId)}
            onToggle={(itemId, mode) => {
              try {
                // Accepting from the queue writes the row's mode with the same
                // change, so one undo takes both back.
                const toggled = toggleEdit(items, itemId);
                const next = mode ? updateItem(toggled, itemId, { mode: mode === "mute" ? "mute" : undefined }) : toggled;
                setHistory(current => changeItems(current, next)); setSaved(false); setError("");
              }
              catch { setError(t("editor.protectedError")); }
            }}
            onAcceptMany={rows => {
              try {
                // Same rule as the single-row accept above: enabling the item
                // and writing its removal mode are one change, so one undo
                // takes the whole bulk accept back. Computed from the closure
                // for the same reason as onToggle: acceptRows throws on
                // protected audio and the catch has to see it.
                const next = acceptRows(items, rows);
                setHistory(current => changeItems(current, next)); setSaved(false); setError("");
              }
              catch { setError(t("editor.protectedError")); }
            }}
            onAudition={(mode, itemId) => void handleAudition(mode, itemId)}
            onProtect={range => protectRange(range)}
            onSplit={at => splitAt(at)}
            onUseChapters={chapters => void copyChapters(chapters)} />)}
          {panel("edits", <section data-tour="item-list" className="editor-items"><h2>{t("editor.edits")}</h2>
            {!items.some(item => editable.includes(item.kind)) && <p>{t("editor.empty")}</p>}
            {items.filter(item => editable.includes(item.kind)).map(item => <div className="editor-item" key={item.id}>
              <button className="editor-range" onClick={() => focusRange({ start: item.start, end: item.end }, item.id)}>
                <span className="mono">{formatTimeTenths(item.start, locale)} – {formatTimeTenths(item.end, locale)}</span>
                <span>{item.reason || item.kind}</span>
                {item.gain_db !== undefined && item.gain_db !== null && <span className="mono editor-gain">{item.gain_db > 0 ? `+${item.gain_db}` : item.gain_db} dB</span>}
              </button>
              {item.mode === "mute" && <span className="editor-badge" title={t("editor.mode.hint")}>{t("editor.mode.badge")}</span>}
              {item.kind === "cut" && (
                <div className="editor-ab">
                  <button className="dense-btn" title={t("editor.auditionCut")} disabled={busy || auditioning !== null} onClick={() => void handleAudition("cut", item.id)}>A</button>
                  <button className="dense-btn" title={t("editor.auditionOriginal")} disabled={busy || auditioning !== null} onClick={() => void handleAudition("original", item.id)}>B</button>
                </div>
              )}
              {/* Back to what the saved plan says about this row -- enabled,
                  mode, gain, fades, splice -- as one undoable change. A row the
                  saved plan never had has nothing to revert to and shows no
                  button; one that already matches it shows a disabled one.
                  Restoring an `enabled` that would now sit under a protected
                  region is refused the way the checkbox refuses it. */}
              {snapshot.plan.items.some(saved => saved.id === item.id) && (
              <button className="dense-btn editor-revert" title={t("editor.revertHint")}
                disabled={busy || backupPending || !canRevertItem(items, snapshot.plan.items, item.id)}
                onClick={() => {
                  try {
                    setHistory(changeItems(history, revertItem(items, snapshot.plan.items, item.id)));
                    setSaved(false); setError("");
                  } catch { setError(t("editor.protectedError")); }
                }}>{t("editor.revert")}</button>
              )}
              <label><input type="checkbox" aria-label={`${t(item.kind === "protect" ? "editor.protectEnabled" : item.kind === "cut" ? "editor.cutEnabled" : "editor.proposal")} ${formatTimeTenths(item.start, locale)}`} checked={item.enabled} disabled={busy || backupPending} onChange={() => {
                try { setHistory(changeItems(history, toggleEdit(items, item.id))); setSaved(false); setError(""); }
                catch { setError(t("editor.protectedError")); }
              }} />{t(item.kind === "protect" ? "editor.protectEnabled" : item.kind === "cut" ? "editor.cutEnabled" : "editor.proposal")}</label>
            </div>)}
          </section>)}
          {panel("episodes", <EpisodesPanel splits={splits} items={items} duration={duration} time={time}
            baseEpisode={baseEpisode} baseTitle={baseTitle} disabled={busy || backupPending}
            onChange={next => { setHistory(current => changeSplits(current, next)); setSaved(false); setError(""); }}
            onSeek={seconds => { seek(seconds); moveView(Math.max(0, seconds - span / 2)); }} />)}
          {panel("ai", <>
            <AISuggestions key={`${id}/${part}/${snapshot.plan.profile.name}/${snapshot.plan.source.sha256}`} id={id} part={part} profile={snapshot.plan.profile.name} sourceHash={snapshot.plan.source.sha256} items={items} disabled={busy || backupPending}
              onSelect={suggestion => focusRange(suggestion)} onAccept={acceptSuggestion} />
            <AIReviewHistory key={`history/${id}/${part}/${snapshot.plan.profile.name}`} id={id} part={part} profile={snapshot.plan.profile.name} disabled={busy || backupPending}
              onSelect={suggestion => focusRange(suggestion)} onAccept={acceptSuggestion} />
          </>)}
          {panel("versions", <SavedVersions id={id} part={part} revision={snapshot.revision} disabled={busy || backupPending} onRestore={async (version, drafts) => {
            if (busy || backupPending) return;
            if (dirty && !window.confirm(t("review.leaveConfirm"))) return;
            setBusy(true); setError("");
            try {
              const result = await loadSavedVersion(id, part, version, snapshot.revision, drafts);
              if (!mounted.current) return;
              // A project draft backup carries its undo stack; a saved plan
              // version does not, and restores with an empty one as before.
              const restored = result.splits ?? [];
              setHistory(current => restoreHistory(current, { items: result.items, splits: restored }, liftStored(result.history, restored))); setSaved(false);
            } catch (err) { if (mounted.current) setError((err as Error).message); }
            finally { if (mounted.current) setBusy(false); }
          }} />)}
          {/* Check export measures the saved export on disk, so only a real
              export enables it: a browser preview is never that file. */}
          {panel("qc", <QCPanel id={id} part={part} disabled={busy || backupPending} editedAvailable={exported} refreshKey={qcRefresh}
            auditionable={itemId => items.some(item => item.id === itemId)}
            onSelect={(range, itemId) => focusRange(range, itemId)}
            onSeek={seconds => seek(seconds)}
            onAudition={(mode, itemId) => void handleAudition(mode, itemId)} />)}
          {panel("preview", <section className="editor-preview">
            <div><h2>{t("editor.preview")}</h2><p>{t("editor.previewHint")}</p></div>
            <div className="editor-toolbar">
              <button className="dense-btn primary" disabled={busy || job.active} onClick={() => void render()}>{rendering || (job.active && job.mode === "preview") ? t("editor.rendering") : t("editor.render")}</button>
              {job.active && <button className="dense-btn" onClick={() => job.cancel()}>{t("editor.job.cancel")}</button>}
            </div>
            {/* Only the state word is a live region: a 66-minute render would
                otherwise re-announce the whole row on every progress frame,
                and the progressbar already carries the percent for AT. */}
            {job.active && <div className="render-job">
              <span className="label-caps">{t(job.mode === "export" ? "editor.job.export" : "editor.job.preview")}</span>
              <span className="render-bar" role="progressbar" aria-label={t("editor.job.progress")}
                aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((job.progress ?? 0) * 100)}>
                <i style={{ width: `${Math.round((job.progress ?? 0) * 100)}%` }} />
              </span>
              <span className="mono">{t("editor.job.percent", { percent: Math.round((job.progress ?? 0) * 100) })}</span>
              <span role="status">{t(job.status === "queued" ? "editor.job.queued" : "editor.job.running")}</span>
            </div>}
            {/* An idle hook that still carries an error is a job the editor gave
                up on (a refused cancel, or polls that kept failing). */}
            {(job.status === "failed" || (job.status === "idle" && job.error)) &&
              <p role="alert">{job.error || t("editor.job.failed")}</p>}
            {job.status === "cancelled" && <p role="status">{t("editor.job.cancelled")}</p>}
            {exportInfo && <p className="mono" role="status">{t("editor.exportDone", { time: exportInfo.at.toLocaleTimeString(locale), flagged: exportInfo.flagged })}</p>}
            {stale && <p role="status">{t("editor.stale")}</p>}
            {preview && !stale && <><audio ref={editedAudio} controls src={preview.url} onPlay={() => audio.current?.pause()} />
              <a className="dense-btn" href={preview.url} download={`${part}-edited.wav`}>{t("editor.download")}</a></>}
            {/* The cut list is generated by the server from the saved plan:
                plain links, no blob and nothing rendered here. */}
            <div className="editor-toolbar">
              <span className="label-caps">{t("editor.cutlist")}</span>
              <a className="dense-btn" href={cutlistUrl(id, part, "json")} download={`${part}.cutlist.json`}>{t("editor.cutlistJson")}</a>
              <a className="dense-btn" href={cutlistUrl(id, part, "edl")} download={`${part}.cutlist.edl`}>{t("editor.cutlistEdl")}</a>
            </div>
          </section>)}
        </div>
      </div>
    </>}
  </>;
}
