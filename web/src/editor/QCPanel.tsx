import { useEffect, useMemo, useState } from "react";
import type { LoudnessSeries, QcReport, QcVariant } from "./qcApi";
import { fetchLoudness, fetchQc } from "./qcApi";
import { LoudnessChart } from "./LoudnessChart";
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
  /** Move the playhead. The loudness chart seeks on click; a caller that has
   * no transport can leave it out and the chart simply does not seek. */
  onSeek?: (seconds: number) => void;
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

export function QCPanel({ id, part, disabled, editedAvailable, refreshKey = 0, auditionable, onSelect, onAudition, onSeek }: QCPanelProps) {
  const { t, locale } = useLocale();
  const [variant, setVariant] = useState<QcVariant | null>(null);
  const [report, setReport] = useState<QcReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [joins, setJoins] = useState<Join[]>([]);
  const [joinsError, setJoinsError] = useState<string | null>(null);
  // The loudness meter is its own measurement with its own variant: it is a
  // second ffmpeg pass, so it never rides along with a QC check.
  const [loudnessVariant, setLoudnessVariant] = useState<QcVariant>("source");
  const [loudness, setLoudness] = useState<LoudnessSeries | null>(null);
  const [loudnessLoading, setLoudnessLoading] = useState(false);
  const [loudnessError, setLoudnessError] = useState<string | null>(null);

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
    setLoudness(null);
    setLoudnessError(null);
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

  async function measureLoudness() {
    setLoudnessLoading(true);
    setLoudnessError(null);
    try {
      setLoudness(await fetchLoudness(id, part, loudnessVariant));
    } catch (failure) {
      setLoudness(null);
      setLoudnessError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setLoudnessLoading(false);
    }
  }

  // How many measured windows went over the ceiling. Counted from the series,
  // never from the ticks: the chart collapses a run of overshoots that share a
  // pixel column into one mark, so the drawing depends on the inspector's width
  // and this number must not.
  const overshoots = useMemo(
    () => (loudness ? loudness.points.filter(point => Number.isFinite(point.tp) && point.tp > loudness.target_tp).length : 0),
    [loudness],
  );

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

      {/* Loudness over time: a second ffmpeg pass, so nothing happens until the
          button is pressed. The chart is flat by design -- one line for
          short-term, a muted one for momentary, the target on a blue rule
          inside its tolerance band, overshoots as red ticks on the axis. */}
      <div className="qc-loudness">
        <div className="qc-head">
          <span className="label-caps">{t("editor.qc.loudness.title")}</span>
          <label>
            <select
              aria-label={t("editor.qc.loudness.variant")}
              value={loudnessVariant}
              disabled={disabled || loudnessLoading}
              onChange={event => { setLoudnessVariant(event.target.value as QcVariant); setLoudness(null); setLoudnessError(null); }}
            >
              <option value="source">{t("editor.qc.variant.source")}</option>
              <option value="edited" disabled={!editedAvailable}>{t("editor.qc.variant.edited")}</option>
            </select>
          </label>
          <button className="dense-btn" disabled={disabled || loudnessLoading} onClick={() => void measureLoudness()}>
            {t("editor.qc.loudness.measure")}
          </button>
        </div>
        <p>{t("editor.qc.loudness.hint")}</p>
        {loudnessLoading && <p role="status">{t("editor.qc.loudness.measuring")}</p>}
        {loudnessError && <p role="alert">{loudnessError}</p>}
        {!loudness && !loudnessLoading && !loudnessError && <p>{t("editor.qc.loudness.idle")}</p>}
        {loudness && !loudnessLoading && (loudness.points.length === 0
          ? <p>{t("editor.qc.loudness.empty")}</p>
          : <>
            <LoudnessChart
              points={loudness.points}
              targetI={loudness.target_i}
              targetTp={loudness.target_tp}
              label={t("editor.qc.loudness.chart", { target: formatDecimal(loudness.target_i, locale, 1) })}
              formatTime={seconds => formatTimeTenths(seconds, locale)}
              /* The transport plays the source, so only a source series can
                 seek it: the export's timeline is the source minus every
                 applied cut, and a click at 20:00 there is minutes away in the
                 file the playhead moves through. The select is disabled while a
                 measurement runs and drops the series when it changes, so this
                 variant is always the one on screen. */
              onSeek={loudnessVariant === "source" ? onSeek : undefined}
            />
            <p className="qc-loudness-legend">{t("editor.qc.loudness.legend", { target: formatDecimal(loudness.target_i, locale, 1) })}{loudnessVariant === "source" && ` ${t("editor.qc.loudness.seekHint")}`}</p>
            <div className="qc-loudness-stats" data-overshoots={overshoots}>
              {([
                ["integrated", t("editor.qc.loudness.integrated"), number(loudness.integrated, 1)],
                ["lra", t("editor.qc.loudness.lra"), number(loudness.lra, 1)],
                ["truePeak", t("editor.qc.loudness.maxTruePeak"), number(loudness.true_peak, 1)],
                ["delta", t("editor.qc.loudness.delta"), loudness.integrated === null || !Number.isFinite(loudness.integrated)
                  ? unknown
                  : formatDecimal(loudness.integrated - loudness.target_i, locale, 1)],
              ] as const).map(([key, label, value]) => (
                <span className="qc-loudness-stat" key={key} data-stat={key}>
                  <span className="label-caps">{label}</span>
                  <span className="mono tabular-nums">{value}</span>
                </span>
              ))}
            </div>
            <p className="qc-loudness-overshoots" role="status">
              {t("editor.qc.loudness.overshoots", {
                count: overshoots,
                ceiling: formatDecimal(loudness.target_tp, locale, 1),
              })}
            </p>
            {loudness.dual_mono_compensated && <p>{t("editor.qc.loudness.dualMono")}</p>}
          </>)}
      </div>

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
