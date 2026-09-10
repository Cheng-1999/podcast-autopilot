import { useState } from "react";
import type { QcReport, QcVariant } from "./qcApi";
import { fetchQc } from "./qcApi";
import { useLocale } from "../i18n";
import { formatCount, formatDecimal, formatTimeTenths } from "../lib/format";
import "./inspector.css";

export interface QCPanelProps {
  id: string; part: string; disabled: boolean; editedAvailable: boolean;
  onSelect: (range: { start: number; end: number }) => void;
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

export function QCPanel({ id, part, disabled, editedAvailable, onSelect }: QCPanelProps) {
  const { t, locale } = useLocale();
  const [variant, setVariant] = useState<QcVariant | null>(null);
  const [report, setReport] = useState<QcReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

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
    </section>
  );
}
