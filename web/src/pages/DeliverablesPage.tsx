import React from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchEpisode, fetchDeliverables, fetchReport, fetchJson } from "../api/client";
import type { EpisodeDetail, DeliverablesResponse, ReceiptData, ChapterEntry } from "../api/types";
import { RunReportView } from "../components/RunReportView";
import { formatDecimal, formatTimeTenths } from "../lib/format";
import { useLocale } from "../i18n";

export const DeliverablesPage: React.FC = () => {
  const { id = "" } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const { t, locale } = useLocale();

  const { data: episode } = useQuery<EpisodeDetail>({
    queryKey: ["episode", id],
    queryFn: () => fetchEpisode(id),
    enabled: Boolean(id),
  });

  const { data: deliverables, isLoading } = useQuery<DeliverablesResponse>({
    queryKey: ["deliverables", id],
    queryFn: () => fetchDeliverables(id),
    enabled: Boolean(id),
  });

  const { data: receipt } = useQuery<ReceiptData>({
    queryKey: ["receipt", deliverables?.receipt],
    queryFn: () => fetchJson<ReceiptData>(deliverables!.receipt!),
    enabled: Boolean(deliverables?.receipt),
  });

  const { data: chapters } = useQuery<ChapterEntry[]>({
    queryKey: ["chapters", deliverables?.chapters_json],
    queryFn: () => fetchJson<ChapterEntry[]>(deliverables!.chapters_json!),
    enabled: Boolean(deliverables?.chapters_json),
  });

  const { data: reportContent } = useQuery<string>({
    queryKey: ["report", id],
    queryFn: () => fetchReport(id),
    enabled: Boolean(id && episode?.report_available),
    retry: false,
  });

  // A server built before episode splitting sends none, and the page keeps the
  // single-output panels it always had.
  const episodes = deliverables?.episodes ?? [];
  const duration = receipt?.duration ?? episode?.duration ?? null;
  const lufs = receipt?.loudness.input_i ?? episode?.lufs ?? null;
  const truePeak = receipt?.loudness.input_tp ?? null;
  // Which loudness preset this episode was normalised to, straight from the
  // receipt it was written with. A receipt from before presets has none, and
  // the line is left out rather than guessed at.
  const preset = receipt?.loudness.preset ?? null;
  const presetTarget = receipt?.loudness.target_i_effective ?? null;
  const dualMono = receipt?.loudness.dual_mono_compensated === true;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "10px",
          paddingBottom: "8px",
          borderBottom: "var(--border-subtle)",
        }}
      >
        <button type="button" className="dense-btn" onClick={() => navigate(`/episodes/${id}`)}>
          {t("nav.back")}
        </button>
        <h1 style={{ fontSize: "15px", fontWeight: 600, color: "var(--text-primary)" }}>
          {t("deliverables.heading")} — {episode?.title || id}
        </h1>
      </div>

      {isLoading && (
        <div style={{ padding: "24px", textAlign: "center", color: "var(--text-muted)" }}>{t("deliverables.loading")}</div>
      )}

      {deliverables && !deliverables.final_mp3 && (
        <div
          style={{
            padding: "16px",
            border: "var(--border-subtle)",
            borderRadius: "var(--radius-max)",
            backgroundColor: "var(--surface-panel)",
            color: "var(--text-muted)",
            textAlign: "center",
          }}
        >
          {t("deliverables.none")}
        </div>
      )}

      {deliverables?.final_mp3 && (
        <div
          style={{
            border: "var(--border-subtle)",
            borderRadius: "var(--radius-max)",
            backgroundColor: "var(--surface-panel)",
            padding: "16px",
            display: "flex",
            flexDirection: "column",
            gap: "10px",
          }}
        >
          <span className="label-caps">{t("deliverables.final")}</span>
          <audio controls src={deliverables.final_mp3} style={{ width: "100%" }} />
          <div style={{ display: "flex", gap: "16px", fontSize: "var(--font-size-sm)", flexWrap: "wrap" }}>
            <span className="mono tabular-nums">{t("deliverables.duration", { duration: duration !== null ? formatTimeTenths(duration, locale) : "-" })}</span>
            <span className="mono tabular-nums">LUFS: {lufs !== null ? formatDecimal(lufs, locale, 2) : "-"}</span>
            <span className="mono tabular-nums">{t("deliverables.truePeak", { value: truePeak !== null ? `${formatDecimal(truePeak, locale, 2)} dBTP` : "-" })}</span>
            <a href={deliverables.final_mp3} download className="dense-btn" data-tour="deliverables-download">
              {t("deliverables.downloadMp3")}
            </a>
          </div>
          {preset && (
            <div className="mono tabular-nums" data-testid="deliverables-loudness-preset" style={{ fontSize: "var(--font-size-sm)", color: "var(--text-muted)" }}>
              {t("deliverables.loudnessPreset", {
                preset,
                target: presetTarget !== null ? `${formatDecimal(presetTarget, locale, 1)} LUFS` : "-",
              })}
              {dualMono && ` · ${t("deliverables.dualMono")}`}
            </div>
          )}
        </div>
      )}

      {/* One row per episode the splits produced. A run without splits still
          lists a single row, which is the same file `final_mp3` points at. */}
      {episodes.length > 0 && (
        <div
          style={{
            border: "var(--border-subtle)",
            borderRadius: "var(--radius-max)",
            backgroundColor: "var(--surface-panel)",
            overflow: "hidden",
          }}
        >
          <div style={{ padding: "8px 12px", borderBottom: "var(--border-subtle)", backgroundColor: "var(--surface-elevated)" }}>
            <span className="label-caps">{t("deliverables.episodes")}</span>
          </div>
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "var(--font-size-sm)" }}>
              <thead>
                <tr style={{ height: "26px" }}>
                  <th className="label-caps mono" style={{ padding: "0 12px", textAlign: "left" }}>{t("deliverables.episodeNumber")}</th>
                  <th className="label-caps" style={{ padding: "0 12px", textAlign: "left" }}>{t("deliverables.title")}</th>
                  <th className="label-caps mono" style={{ padding: "0 12px", textAlign: "left" }}>{t("deliverables.durationLabel")}</th>
                  <th className="label-caps" style={{ padding: "0 12px", textAlign: "left" }}>{t("deliverables.downloadMp3")}</th>
                  <th className="label-caps" style={{ padding: "0 12px", textAlign: "left" }}>{t("deliverables.episodeChapters")}</th>
                  <th className="label-caps" style={{ padding: "0 12px", textAlign: "left" }}>{t("deliverables.episodeReceipt")}</th>
                </tr>
              </thead>
              <tbody>
                {episodes.map((entry, index) => (
                  <tr key={`${entry.episode}-${index}`} data-episode={entry.episode} style={{ height: "var(--row-height)", borderTop: "var(--border-subtle)" }}>
                    <td className="mono tabular-nums" style={{ padding: "0 12px" }}>{entry.episode}</td>
                    <td style={{ padding: "0 12px", color: "var(--text-primary)" }}>{entry.title ?? ""}</td>
                    <td className="mono tabular-nums" style={{ padding: "0 12px" }}>
                      {entry.duration !== null && entry.duration !== undefined ? formatTimeTenths(entry.duration, locale) : "-"}
                    </td>
                    <td style={{ padding: "0 12px" }}>
                      {entry.mp3
                        ? <a href={entry.mp3} download className="dense-btn">{t("deliverables.downloadMp3")}</a>
                        : <span style={{ color: "var(--text-muted)" }}>{t("deliverables.notProduced")}</span>}
                    </td>
                    <td style={{ padding: "0 12px" }}>
                      {entry.chapters_json
                        ? <a href={entry.chapters_json} className="dense-btn">{t("deliverables.episodeChapters")}</a>
                        : <span style={{ color: "var(--text-muted)" }}>{t("common.none")}</span>}
                    </td>
                    <td style={{ padding: "0 12px" }}>
                      {entry.receipt
                        ? <a href={entry.receipt} className="dense-btn">{t("deliverables.episodeReceipt")}</a>
                        : <span style={{ color: "var(--text-muted)" }}>{t("common.none")}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {chapters && chapters.length > 0 && (
        <div
          style={{
            border: "var(--border-subtle)",
            borderRadius: "var(--radius-max)",
            backgroundColor: "var(--surface-panel)",
            overflow: "hidden",
          }}
        >
          <div style={{ padding: "8px 12px", borderBottom: "var(--border-subtle)", backgroundColor: "var(--surface-elevated)" }}>
            <span className="label-caps">{t("deliverables.chapters")}</span>
          </div>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "var(--font-size-sm)" }}>
            <thead>
              <tr style={{ height: "26px" }}>
                <th className="label-caps mono" style={{ padding: "0 12px", textAlign: "left" }}>
                  {t("deliverables.start")}
                </th>
                <th className="label-caps" style={{ padding: "0 12px", textAlign: "left" }}>
                  {t("deliverables.title")}
                </th>
              </tr>
            </thead>
            <tbody>
              {chapters.map((ch, i) => (
                <tr key={i} style={{ height: "var(--row-height)", borderTop: "var(--border-subtle)" }}>
                  <td className="mono tabular-nums" style={{ padding: "0 12px" }}>
                    {formatTimeTenths(ch.start, locale)}
                  </td>
                  <td style={{ padding: "0 12px", color: "var(--text-primary)" }}>{ch.title}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {deliverables && deliverables.parts.length > 0 && (
        <div
          style={{
            border: "var(--border-subtle)",
            borderRadius: "var(--radius-max)",
            backgroundColor: "var(--surface-panel)",
            padding: "12px",
          }}
        >
          <div className="label-caps" style={{ marginBottom: "8px" }}>
            {t("deliverables.editedParts")}
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
            {deliverables.parts.map((p) => (
              <div key={p.part} style={{ display: "flex", alignItems: "center", gap: "10px" }}>
                <span className="mono" style={{ width: "140px", color: "var(--text-primary)" }}>
                  {p.part}
                </span>
                {p.edited_wav ? (
                  <a href={p.edited_wav} download className="dense-btn">
                    {t("deliverables.downloadWav")}
                  </a>
                ) : (
                  <span style={{ color: "var(--text-muted)" }}>{t("deliverables.notProduced")}</span>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end" }}>
        <a
          href={`/api/episodes/${encodeURIComponent(id)}/report`}
          target="_blank"
          rel="noreferrer"
          className="dense-btn"
          data-tour="deliverables-report"
        >
          {t("deliverables.openReport")}
        </a>
      </div>

      <RunReportView content={reportContent} />
    </div>
  );
};
