import React, { lazy, Suspense, useEffect, useReducer, useRef, useState, useSyncExternalStore } from "react";
import { Routes, Route, Navigate, useNavigate, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchHealth, fetchEpisodes, fetchJob, createJobEventSource } from "./api/client";
import { runStateReducer, INITIAL_RUN_STATE, findActiveStage } from "./api/sse";
import { getActiveRender, getServerActiveRender, subscribeActiveRender } from "./api/activeRender";
import { StatusBar } from "./components/StatusBar";
import { EpisodesPage } from "./pages/EpisodesPage";
import { EpisodeDetailPage } from "./pages/EpisodeDetailPage";
import { NewEpisodePage } from "./pages/NewEpisodePage";
import { ClipsPage } from "./pages/ClipsPage";
import { DeliverablesPage } from "./pages/DeliverablesPage";
import { confirmNavigation } from "./lib/navigationGuard";
import { TourOverlay } from "./tour/TourOverlay";
import { useLocale } from "./i18n";
import type { EpisodeSummary } from "./api/types";

const AudioEditorPage = lazy(() => import("./editor/AudioEditorPage").then(module => ({ default: module.AudioEditorPage })));

export const App: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { t } = useLocale();
  const [shutDown, setShutDown] = useState(false);

  // Fetch health data for top status bar
  const { data: health } = useQuery({
    queryKey: ["health"],
    queryFn: fetchHealth,
    refetchInterval: 10000,
  });

  // Query episodes to find active job if any
  const { data: episodes } = useQuery<EpisodeSummary[]>({
    queryKey: ["episodes"],
    queryFn: fetchEpisodes,
    refetchInterval: 5000,
  });

  const activeEpisode = episodes?.find((e) => e.status === "running" && e.job_id);
  const activeJobId = activeEpisode?.job_id ?? null;
  // Read the server heartbeat, including activity before this page was opened.
  const { data: jobState } = useQuery({
    queryKey: ["job", activeJobId],
    queryFn: () => fetchJob(activeJobId!),
    enabled: !!activeJobId,
    refetchInterval: 5000,
  });

  // Lightweight SSE subscription purely to surface the active stage's
  // percent/substep in the status bar -- independent of any per-episode
  // SSE connection a detail page may hold for its own stage grid.
  const [progressState, dispatchProgress] = useReducer(runStateReducer, INITIAL_RUN_STATE);

  useEffect(() => {
    dispatchProgress({ type: "RESET", jobId: activeJobId });
    if (!activeJobId) return;
    const cleanup = createJobEventSource(activeJobId, (evt) => {
      dispatchProgress({ type: "SSE_EVENT", payload: evt });
    });
    return cleanup;
  }, [activeJobId]);

  const activeStage = findActiveStage(progressState.stages);
  const activeJob = activeEpisode
    ? {
        id: activeEpisode.job_id!,
        episodeId: activeEpisode.id,
        status: jobState?.status ?? "running",
        startedAt: jobState?.started_at ?? activeEpisode.last_run_time,
        lastActivityAt: jobState?.last_activity_at,
        stage: activeStage?.stage ?? null,
        stageProgress: activeStage?.progress ?? null,
        stageCurrent: activeStage?.current ?? null,
        stageTotal: activeStage?.total ?? null,
      }
    : null;

  // A render started in the editor keeps its line in the status bar wherever
  // the user navigates next; the editor publishes it, this only reads it.
  const renderJob = useSyncExternalStore(subscribeActiveRender, getActiveRender, getServerActiveRender);

  // Global keyboard sequence handler: "g" followed by "e" -> navigate to /episodes
  const lastKeyRef = useRef<{ key: string; time: number }>({ key: "", time: 0 });

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        e.target instanceof HTMLSelectElement
      ) {
        return;
      }

      const now = Date.now();
      const prev = lastKeyRef.current;

      if (prev.key === "g" && e.key === "e" && now - prev.time < 1000) {
        e.preventDefault();
        lastKeyRef.current = { key: "", time: 0 };
        if (location.pathname !== "/episodes" && confirmNavigation()) {
          navigate("/episodes");
        }
        return;
      }

      lastKeyRef.current = { key: e.key.toLowerCase(), time: now };
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [navigate, location.pathname]);

  if (shutDown) {
    return (
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          gap: "8px",
          minHeight: "100vh",
          backgroundColor: "var(--surface-bg)",
          color: "var(--text-primary)",
        }}
      >
        <span className="mono" style={{ fontSize: "15px" }}>
          {t("shutdown.stopped")}
        </span>
        <span style={{ color: "var(--text-muted)", fontSize: "var(--font-size-sm)" }}>
          {t("shutdown.stoppedHint")}
        </span>
      </div>
    );
  }

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        minHeight: "100vh",
        backgroundColor: "var(--surface-bg)",
      }}
    >
      <StatusBar health={health} activeJob={activeJob} renderJob={renderJob} onShutdown={() => setShutDown(true)} />

      <main
        style={{
          flex: 1,
          padding: "16px",
          maxWidth: "1440px",
          width: "100%",
          margin: "0 auto",
          boxSizing: "border-box",
        }}
      >
        <Routes>
          <Route path="/" element={<Navigate to="/episodes" replace />} />
          <Route path="/episodes" element={<EpisodesPage />} />
          <Route path="/episodes/new" element={<NewEpisodePage />} />
          <Route path="/episodes/:id" element={<EpisodeDetailPage />} />
          <Route path="/episodes/:id/review" element={<Navigate to="../editor" relative="path" replace />} />
          <Route path="/episodes/:id/editor" element={<Suspense fallback={<p>{t("editor.loading")}</p>}><AudioEditorPage /></Suspense>} />
          <Route path="/episodes/:id/clips" element={<ClipsPage />} />
          <Route path="/episodes/:id/deliverables" element={<DeliverablesPage />} />
          <Route path="*" element={<Navigate to="/episodes" replace />} />
        </Routes>
      </main>

      <TourOverlay />
    </div>
  );
};
