import { useEffect, useState } from "react";
import type { QcReport, QcVariant } from "./qcApi";
import { fetchQc } from "./qcApi";
import type { Join } from "./splicesApi";
import { fetchLastJoins, joinFlagTitle, listenFirst } from "./splicesApi";
import { useLocale } from "../i18n";
import { formatCount, formatDecimal, formatTimeTenths } from "../lib/format";
import "./inspector.css";

export interface QCPanelProps {
  id: string; part: string; disabled: boolean; editedAvailable: boolean;
  /** True when this plan item is still in the draft, so auditioning it can
   * work. The joins come from the last receipt and outlive the cuts that made
   * them: a deleted cut would 404/422 into the editor's error banner. */
  auditionable: (itemId: string) => boolean;
  /** Bumped by the page after an export job: the joins and the freshness of
   * the measured file both come from the receipt that job just wrote. */
  refreshKey?: number;
  onSelect: (range: { start: number; end: number }, itemId?: string) => void;
  onAudition: (mode: "cut" | "original", itemId: string) => void;
}

type Dot = "green" | "amber" | "red" | "muted";

interface MetricRow {
  key: string;
  label: string;
  value: string;
  target: string;
  dot: Dot;
  status: string;
}

const MISMATCH = ["output", "plan", "source"] as const;

export function QCPanel({ id, part, disabled, editedAvailable, refreshKey = 0, auditionable, onSelect, onAudition }: QCPanelProps) {
  const { t, locale } = useLocale();
  const [variant, setVariant] = useState<QcVariant | null>(null);
  const [report, setReport] = useState<QcReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [joins, setJoins] = useState<Join[]>([]);
  const [joinsError, setJoinsError] = useState<string | null>(null);

  // The joins come from the last render receipt, not from a measurement: they
  // are read once per part and never trigger any analysis.
  useEffect(() => {
    let cancelled = false;
    setJoins([]);
    setJoinsError(null);
    void fetchLastJoins(id, part)
      .then(result => { if (!cancelled) setJoins(result?.joins ?? []); })
      .catch(failure => { if (!cancelled) setJoinsError(failure instanceof Error ? failure.message : String(failure)); });
    // A finished export replaces the file the last measurement described, so
    // that report is retired with the joins it was read beside.
    setReport(null);
    setVariant(null);
    return () => { cancelled = true; };
  }, [id, part, refreshKey]);

  async function check(next: QcVariant) {
    setLoading(true);
    setError(null);
    setVariant(next);
    try {
      setReport(await fetchQc(id, part, next));
    } catch (failure) {
      setReport(null);
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setLoading(false);
    }
  }

  const unknown = t("editor.qc.unknown");
  const advisory = t("editor.qc.advisory");
  const number = (value: number | null, digits: number) =>
    value === null || !Number.isFinite(value) ? unknown : formatDecimal(value, locale, digits);

  function metrics(data: QcReport): MetricRow[] {
    const loudnessDot: Dot = data.integrated_loudness_lufs === null
      ? "muted"
      : Math.abs(data.integrated_loudness_lufs - data.target_loudness_lufs) <= 2 ? "green" : "red";
    const peakDot: Dot = data.true_peak_dbtp === null
      ? "muted"
      : data.true_peak_dbtp <= data.max_true_peak_dbtp + 0.1 ? "green" : "red";
    const clippedDot: Dot = data.clipped_samples === null ? "muted" : data.clipped_samples === 0 ? "green" : "red";
    const dcDot: Dot = data.dc_offset === null ? "muted" : Math.abs(data.dc_offset) > 0.01 ? "amber" : "green";
    const verdict = (dot: Dot) => (dot === "green" ? t("editor.qc.pass") : dot === "red" ? t("editor.qc.fail") : dot === "amber" ? t("editor.qc.warnings") : unknown);
    return [
      {
        key: "loudness", label: t("editor.qc.loudness"), value: number(data.integrated_loudness_lufs, 1),
        target: t("editor.qc.targetLoudness", { value: formatDecimal(data.target_loudness_lufs, locale, 1) }),
        dot: loudnessDot, status: verdict(loudnessDot),
      },
      {
        key: "truePeak", label: t("editor.qc.truePeak"), value: number(data.true_peak_dbtp, 1),
        target: t("editor.qc.targetPeak", { value: formatDecimal(data.max_true_peak_dbtp, locale, 1) }),
        dot: peakDot, status: verdict(peakDot),
      },
      {
        key: "range", label: t("editor.qc.range"), value: number(data.loudness_range_lu, 1),
        target: t("editor.qc.targetAdvisory"), dot: "muted", status: advisory,
      },
      {
        key: "peak", label: t("editor.qc.peak"), value: number(data.peak_level_db, 1),
        target: t("editor.qc.targetAdvisory"), dot: "muted", status: advisory,
      },
      {
        key: "rms", label: t("editor.qc.rms"), value: number(data.rms_level_db, 1),
        target: t("editor.qc.targetAdvisory"), dot: "muted", status: advisory,
      },
      {
        key: "clipped", label: t("editor.qc.clipped"),
        value: data.clipped_samples === null ? unknown : formatCount(data.clipped_samples, locale),
        target: t("editor.qc.targetZero"), dot: clippedDot, status: verdict(clippedDot),
      },
      {
        key: "dcOffset", label: t("editor.qc.dcOffset"), value: number(data.dc_offset, 3),
        // Amber is a warning, never a failure: the dot and the words agree.
        target: t("editor.qc.targetZero"), dot: dcDot, status: verdict(dcDot),
      },
    ];
  }

  const receipt = report?.render_receipt;
  const receiptDot: Dot = receipt?.status === "current" ? "green" : receipt?.status === "stale" ? "amber" : "muted";

  return (
    <section className="editor-qc">
      <div className="qc-head">
        <span className="label-caps">{t("editor.qc.title")}</span>
        <button className="dense-btn" disabled={disabled || loading} onClick={() => void check("source")}>
          {t("editor.qc.checkSource")}
        </button>
        <button
          className="dense-btn"
          disabled={disabled || loading || !editedAvailable}
          title={editedAvailable ? undefined : t("editor.qc.exportUnavailable")}
          onClick={() => void check("edited")}
        >
          {t("editor.qc.checkExport")}
        </button>
      </div>

      <p>{t("editor.qc.hint")}</p>
      {!editedAvailable && <p>{t("editor.qc.exportUnavailable")}</p>}
      {loading && <p role="status">{t("editor.qc.loading")}</p>}
      {error && <p role="alert">{error}</p>}
      {!report && !loading && !error && <p>{t("editor.qc.idle")}</p>}

      {report && !loading && (
        <>
          <div className="qc-meta">
            <span className={`status-dot ${report.compliant ? "green" : "red"}`} />
            <span>{report.compliant ? t("editor.qc.compliant") : t("editor.qc.notCompliant")}</span>
            <span className="mono">
              {t("editor.qc.analyzed", {
                variant: t(`editor.qc.variant.${report.analyzed_audio.variant}`),
                filename: report.analyzed_audio.filename,
              })}
            </span>
          </div>

          <div className="qc-table-wrap">
            <table className="qc-table">
              <thead>
                <tr>
                  <th>{t("editor.qc.metric")}</th>
                  <th className="qc-num">{t("editor.qc.value")}</th>
                  <th className="qc-num">{t("editor.qc.target")}</th>
                  <th>{t("editor.qc.status")}</th>
                </tr>
              </thead>
              <tbody>
                {metrics(report).map(row => (
                  <tr key={row.key} data-metric={row.key}>
                    <td>{row.label}</td>
                    <td className="qc-num">{row.value}</td>
                    <td className="qc-num">{row.target}</td>
                    <td>
                      <span className="qc-status">
                        <span className={`status-dot ${row.dot}`} />
                        <span>{row.status}</span>
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div>
            <span className="label-caps">{t("editor.qc.silence")}</span>
            <p>{t("editor.qc.silenceHint")}</p>
            {report.silence_spans.length === 0 ? (
              <p>{t("editor.qc.silenceEmpty")}</p>
            ) : (
              <ul className="qc-list">
                {report.silence_spans.map(span => (
                  <li key={`${span.start}-${span.end}`}>
                    <span className="status-dot muted" />
                    <button className="qc-span mono" onClick={() => onSelect({ start: span.start, end: span.end })}>
                      {formatTimeTenths(span.start, locale)} – {formatTimeTenths(span.end, locale)} ·{" "}
                      {t("editor.qc.silenceSpan", { duration: formatDecimal(span.duration, locale, 1) })}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {report.warnings.length > 0 && (
            <div>
              <span className="label-caps">{t("editor.qc.warnings")}</span>
              <ul className="qc-list">
                {report.warnings.map(warning => (
                  <li key={warning}>
                    <span className="status-dot amber" />
                    <span>{warning}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {variant === "edited" && (
            <div>
              <span className="label-caps">{t("editor.qc.freshness")}</span>
              <div className="qc-meta">
                <span className={`status-dot ${receiptDot}`} />
                <span>
                  {receipt?.status === "current" && t("editor.qc.freshness.current")}
                  {receipt?.status === "stale" && t("editor.qc.freshness.stale", {
                    names: (receipt.mismatches ?? []).map(name => {
                      const known = MISMATCH.find(entry => entry === name);
                      return known ? t(`editor.qc.mismatch.${known}`) : name;
                    }).join(" · "),
                  })}
                  {(!receipt || receipt.status === "unverified") && t("editor.qc.freshness.unverified", {
                    reason: receipt?.reason ?? t("editor.qc.freshness.unknownReason"),
                  })}
                </span>
              </div>
              <p>{t("editor.qc.receiptHint")}</p>
            </div>
          )}
        </>
      )}

      {/* Joins are evidence from the last export, so they stand on their own:
          no measurement has to be run to read them. */}
      <div className="qc-joins">
        <span className="label-caps">{t("editor.qc.joins")}</span>
        {/* The hint speaks about scores; it stays quiet on a receipt that
            recorded joins before anything was measured. */}
        {joins.some(entry => entry.score !== null) && <p>{t("editor.qc.joinsHint")}</p>}
        {joinsError && <p role="alert">{joinsError}</p>}
        {!joinsError && joins.length === 0 && <p>{t("editor.qc.joinsEmpty")}</p>}
        {joins.length > 0 && (
          <ul className="qc-list qc-joins-list">
            {listenFirst(joins).map(join => {
              const listen = join.flags.length > 0 || (join.score !== null && join.score < 0.6);
              // A flag is a reason to listen whether or not the join was
              // scored: the dot says the same thing the listen-first order does.
              const dot: Dot = listen ? "amber" : join.score === null ? "muted" : "green";
              const width = Math.round(Math.min(Math.max(join.score ?? 0, 0), 1) * 100);
              return (
                <li key={`${join.cut_id ?? "join"}-${join.requested[0]}`} data-join={join.cut_id ?? "unattached"}>
                  <span className={`status-dot ${dot}`} />
                  <button
                    className="qc-span mono"
                    title={t("editor.qc.joinSelect")}
                    onClick={() => {
                      const cutId = join.cut_id && auditionable(join.cut_id) ? join.cut_id : null;
                      onSelect({ start: join.requested[0], end: join.requested[1] }, cutId ?? undefined);
                      if (cutId) onAudition("cut", cutId);
                    }}
                  >
                    {formatTimeTenths(join.requested[0], locale)} – {formatTimeTenths(join.requested[1], locale)}
                  </button>
                  <span className="qc-score" title={t("editor.qc.joinScore")}>
                    <span className="qc-score-bar"><i style={{ width: `${width}%` }} /></span>
                    <span className="mono">{join.score === null ? t("editor.qc.joinUnscored") : formatDecimal(join.score, locale, 2)}</span>
                  </span>
                  {join.flags.length > 0 && (
                    <span className="status-dot amber" data-flags={join.flags.join(" ")} title={joinFlagTitle(join.flags, t)} />
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}
