import React, { useEffect, useReducer, useRef, useState } from "react";
import { Routes, Route, Navigate, useNavigate, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchHealth, fetchEpisodes, createJobEventSource } from "./api/client";
import { runStateReducer, INITIAL_RUN_STATE, findActiveStage } from "./api/sse";
import { StatusBar } from "./components/StatusBar";
import { EpisodesPage } from "./pages/EpisodesPage";
import { EpisodeDetailPage } from "./pages/EpisodeDetailPage";
import { NewEpisodePage } from "./pages/NewEpisodePage";
import { ClipsPage } from "./pages/ClipsPage";
import { ReviewPage } from "./pages/ReviewPage";
import { AudioEditorPage } from "./editor/AudioEditorPage";
import { DeliverablesPage } from "./pages/DeliverablesPage";
import { confirmNavigation } from "./lib/navigationGuard";
import { TourOverlay } from "./tour/TourOverlay";
import { useLocale } from "./i18n";
import type { EpisodeSummary } from "./api/types";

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

  // Lightweight SSE subscription purely to surface the active stage's
  // percent/substep in the status bar -- independent of any per-episode
  // SSE connection a detail page may hold for its own stage grid.
  const [progressState, dispatchProgress] = useReducer(runStateReducer, INITIAL_RUN_STATE);
  const connectedJobIdRef = useRef<string | null>(null);
  const progressCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    if (connectedJobIdRef.current === activeJobId) return;
    connectedJobIdRef.current = activeJobId;

    if (progressCleanupRef.current) {
      progressCleanupRef.current();
      progressCleanupRef.current = null;
    }
    dispatchProgress({ type: "RESET", jobId: activeJobId });

    if (!activeJobId) return;
    const cleanup = createJobEventSource(activeJobId, (evt) => {
      dispatchProgress({ type: "SSE_EVENT", payload: evt });
    });
    progressCleanupRef.current = cleanup;
  }, [activeJobId]);

  useEffect(() => {
    return () => {
      progressCleanupRef.current?.();
    };
  }, []);

  const activeStage = findActiveStage(progressState.stages);
  const activeJob = activeEpisode
    ? {
        id: activeEpisode.job_id!,
        episodeId: activeEpisode.id,
        status: "running",
        startedAt: activeEpisode.last_run_time,
        stage: activeStage?.stage ?? null,
        stageProgress: activeStage?.progress ?? null,
        stageCurrent: activeStage?.current ?? null,
        stageTotal: activeStage?.total ?? null,
      }
    : null;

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
      <StatusBar health={health} activeJob={activeJob} onShutdown={() => setShutDown(true)} />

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
          <Route path="/episodes/:id/review" element={<ReviewPage />} />
          <Route path="/episodes/:id/editor" element={<AudioEditorPage />} />
          <Route path="/episodes/:id/clips" element={<ClipsPage />} />
          <Route path="/episodes/:id/deliverables" element={<DeliverablesPage />} />
          <Route path="*" element={<Navigate to="/episodes" replace />} />
        </Routes>
      </main>

      <TourOverlay />
    </div>
  );
};
