import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import type { HealthResponse } from "../api/types";
import { LanguageSelector } from "./LanguageSelector";
import { useLocale } from "../i18n";
import { formatDecimal } from "../lib/format";
import { useTourOptional } from "../tour/context";
import { shutdownServer } from "../api/client";
import { getStageDisplay } from "../api/status";
import { confirmNavigation } from "../lib/navigationGuard";

interface StatusBarProps {
  health?: HealthResponse | null;
  activeJob?: {
    id: string;
    episodeId: string;
    status: string;
    startedAt?: number | null;
    lastActivityAt?: string | null;
    stage?: string | null;
    stageProgress?: number | null;
    stageCurrent?: number | null;
    stageTotal?: number | null;
  } | null;
  /** A preview or export render this tab is following. It is not a pipeline
   * run, so it gets its own row rather than sharing the job badge. */
  renderJob?: {
    jobId: string;
    part: string;
    mode: "preview" | "export";
    progress: number | null;
    cancel: () => void;
  } | null;
  onShutdown?: () => void;
}

/** Longest part stem shown in the status bar before it is clipped. */
const RENDER_PART_MAX = 24;

function shortPart(part: string): string {
  return part.length > RENDER_PART_MAX ? `${part.slice(0, RENDER_PART_MAX - 1)}…` : part;
}

export const StatusBar: React.FC<StatusBarProps> = ({ health, activeJob, renderJob, onShutdown }) => {
  const { t, locale } = useLocale();
  const tour = useTourOptional();
  const [now, setNow] = useState(() => Date.now());
  const elapsed = activeJob?.startedAt == null ? 0 : Math.max(0, Math.floor(now / 1000 - activeJob.startedAt));
  const activityAt = Date.parse(activeJob?.lastActivityAt ?? "");
  const inactiveMs = Math.max(0, now - activityAt);
  const stalled = activeJob?.status === "running" && Number.isFinite(activityAt) && inactiveMs >= 5 * 60 * 1000;

  function handleQuit() {
    const confirmed =
      activeJob && activeJob.status === "running"
        ? window.confirm(t("shutdown.confirmActiveJob", { episodeId: activeJob.episodeId }))
        : window.confirm(t("shutdown.confirm"));
    if (!confirmed) return;
    onShutdown?.();
    shutdownServer().catch(() => {
      // the server closing the connection as it exits is the expected outcome here
    });
  }

  useEffect(() => {
    if (activeJob?.status !== "running") return;
    const update = () => setNow(Date.now());
    update();
    const timer = setInterval(update, 1000);
    return () => clearInterval(timer);
  }, [activeJob?.id, activeJob?.status]);

  const hasStageProgress =
    activeJob?.stage &&
    (activeJob.stageProgress != null || (activeJob.stageCurrent != null && activeJob.stageTotal != null));
  const stageDisplay = hasStageProgress
    ? getStageDisplay(
        "running",
        undefined,
        t,
        locale,
        activeJob?.stageProgress,
        activeJob?.stageCurrent,
        activeJob?.stageTotal
      )
    : null;

  const ffmpegOk = health?.ffmpeg_ok ?? false;
  const models = health?.whisper_models || {};
  const modelCount = Object.keys(models).length;
  const cachedCount = Object.values(models).filter(Boolean).length;
  const host = typeof window !== "undefined" ? window.location.host : "localhost:8765";

  return (
    <header
      data-tour="status-bar"
      style={{
        minHeight: "var(--status-bar-height)",
        backgroundColor: "var(--surface-panel)",
        borderBottom: "var(--border-subtle)",
        display: "flex",
        flexWrap: "wrap",
        gap: "8px",
        alignItems: "center",
        justifyContent: "space-between",
        padding: "0 12px",
        fontSize: "var(--font-size-sm)",
        userSelect: "none",
        zIndex: 10,
      }}
    >
      {/* Left side: Brand + Nav */}
      <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
        <Link
          to="/episodes"
          onClick={event => { if (!confirmNavigation()) event.preventDefault(); }}
          style={{
            fontWeight: 600,
            letterSpacing: "0.04em",
            color: "var(--text-primary)",
            display: "flex",
            alignItems: "center",
            gap: "6px",
          }}
        >
          <span className="mono" style={{ color: "var(--semantic-blue)" }}>
            {t("app.brand")}
          </span>
          <span className="label-caps hide-on-mobile" style={{ color: "var(--text-muted)" }}>
            {t("app.brand.sub")}
          </span>
        </Link>

        <nav style={{ display: "flex", alignItems: "center", gap: "10px" }}>
          <Link
            to="/episodes"
            onClick={event => { if (!confirmNavigation()) event.preventDefault(); }}
            style={{
              color: "var(--text-muted)",
              fontSize: "var(--font-size-xs)",
              display: "inline-flex",
              alignItems: "center",
            }}
          >
            {t("nav.episodes")}
            <span className="kbd-hint hide-on-mobile" title={t("nav.episodesShortcutHint")}>
              g e
            </span>
          </Link>
        </nav>
      </div>

      {/* Center: Active job monitor */}
      <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
        {/* A render is the editor's job, not the pipeline's: its own line, with
            the Cancel that ends it, so leaving the editor never hides it. */}
        {renderJob && (
          <div
            data-testid="status-bar-render"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              padding: "2px 8px",
              border: "1px solid rgba(76, 141, 255, 0.3)",
              backgroundColor: "var(--surface-elevated)",
              // Same pill as the pipeline-job badge beside it: one bar, one shape.
              borderRadius: "var(--radius-max)",
            }}
          >
            <span className="status-dot blue" />
            <span className="mono tabular-nums" title={renderJob.part}
              style={{ color: "var(--semantic-blue)", whiteSpace: "nowrap" }}>
              {t("status.render", {
                // A part stem is a file name and can be long: it is clipped
                // here rather than allowed to widen the bar at 390 px, and the
                // full stem stays in the tooltip.
                part: shortPart(renderJob.part),
                percent: formatDecimal(Math.max(0, Math.min(1, renderJob.progress ?? 0)) * 100, locale, 0),
              })}
            </span>
            <button type="button" className="dense-btn" onClick={() => renderJob.cancel()}>
              {t("status.renderCancel")}
            </button>
          </div>
        )}
        {activeJob && activeJob.status === "running" ? (
          <div
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              padding: "2px 8px",
              backgroundColor: "var(--surface-elevated)",
              border: "1px solid rgba(76, 141, 255, 0.3)",
              borderRadius: "var(--radius-max)",
            }}
          >
            <span className={`status-dot ${stalled ? "amber" : "blue"}`} />
            <span className="label-caps hide-on-mobile" style={{ color: "var(--semantic-blue)" }}>
              {t("status.job")}:
            </span>
            <span className="mono" style={{ color: "var(--text-primary)" }}>
              {activeJob.episodeId}
            </span>
            {stageDisplay && (
              <span data-testid="status-bar-stage-progress" className="mono" style={{ color: "var(--semantic-blue)" }}>
                {activeJob.stage} {stageDisplay.label}
              </span>
            )}
            {stalled && (
              <span role="status" data-testid="status-bar-stalled" style={{ color: "var(--semantic-amber)" }}>
                {t("status.stalled", { minutes: Math.floor(inactiveMs / 60000) })}
              </span>
            )}
            <span className="mono" style={{ color: "var(--text-muted)" }}>
              +{elapsed}s
            </span>
          </div>
        ) : (
          <div style={{ display: "inline-flex", alignItems: "center", gap: "6px" }}>
            <span className="status-dot muted" />
            <span className="mono" style={{ color: "var(--text-muted)", fontSize: "var(--font-size-xs)" }}>
              {t("status.idle")}
            </span>
          </div>
        )}
      </div>

      {/* Right side: System health metrics */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          minWidth: 0,
          alignItems: "center",
          gap: "10px",
          color: "var(--text-muted)",
          fontSize: "var(--font-size-xs)",
        }}
      >
        {/* FFmpeg status */}
        <div style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
          <span className={`status-dot ${ffmpegOk ? "green" : "red"}`} />
          <span className="mono">{t("status.ffmpeg", { state: ffmpegOk ? t("status.ok") : t("status.err") })}</span>
        </div>

        {/* Whisper models cached */}
        <div style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
          <span className={`status-dot ${cachedCount > 0 ? "green" : "amber"}`} />
          <span className="mono">{t("status.models", { count: cachedCount, total: modelCount })}</span>
        </div>

        {/* Free disk */}
        {health?.free_disk_gb !== undefined && health.free_disk_gb !== null && (
          <div className="hide-on-tablet" style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
            <span className="mono">{formatDecimal(health.free_disk_gb, locale, 0)}G</span>
          </div>
        )}

        {/* Host / LAN */}
        <div className="hide-on-mobile" style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
          <span className="mono" style={{ color: "var(--text-muted)" }}>
            {t("status.lan")}:{host}
          </span>
        </div>

        <LanguageSelector />

        {tour && (
          <button
            type="button"
            className="dense-btn"
            onClick={() => tour.replay()}
            aria-label={t("tour.replay")}
            title={t("tour.replay")}
          >
            ?
          </button>
        )}

        <button
          type="button"
          className="dense-btn"
          onClick={handleQuit}
          aria-label={t("shutdown.button")}
          title={t("shutdown.button")}
        >
          ⏻
        </button>
      </div>
    </header>
  );
};
