import { describe, expect, it } from "vitest";
import {
  CHART_INSET,
  SILENCE_FLOOR,
  gridValues,
  loudnessScale,
  overshootMarks,
} from "../src/editor/LoudnessChart";
import type { LoudnessPoint } from "../src/editor/qcApi";

function point(t: number, m: number, s: number, tp = -6): LoudnessPoint {
  return { t, m, s, i: -16, tp };
}

/** 600 x 140 with the standard inset leaves a 548 x 116 plot: x 44..592,
 * y 8..124. Every expectation below is read off that box. */
const WIDTH = 600;
const HEIGHT = 140;

describe("loudness series to pixels", () => {
  const points = [point(0, -16, -16), point(30, -20, -18), point(60, -12, -14)];

  it("maps the first and last second to the plot edges", () => {
    const scale = loudnessScale(points, -16, WIDTH, HEIGHT)!;
    expect([scale.left, scale.right, scale.top, scale.bottom]).toEqual([44, 592, 8, 124]);
    expect(scale.xOf(0)).toBe(44);
    expect(scale.xOf(60)).toBe(592);
    expect(scale.xOf(30)).toBeCloseTo(318, 6);
    // Anything outside the measured span is clamped onto it rather than drawn
    // off the plot.
    expect(scale.xOf(-5)).toBe(44);
    expect(scale.xOf(120)).toBe(592);
  });

  it("puts the target in the middle of a symmetric axis and louder values higher", () => {
    const scale = loudnessScale(points, -16, WIDTH, HEIGHT)!;
    // Values run -12..-20, so the axis keeps its 6 LU margin and rounds out one
    // more: -23 quiet, -9 loud.
    expect([scale.lo, scale.hi]).toEqual([-23, -9]);
    expect(scale.yOf(-9)).toBe(8);
    expect(scale.yOf(-23)).toBe(124);
    expect(scale.yOf(-16)).toBeCloseTo(66, 6);
    // Louder is higher on the chart: a smaller y.
    expect(scale.yOf(-12)).toBeLessThan(scale.yOf(-20));
    expect(scale.yOf(0)).toBe(8);
  });

  it("keeps at least 6 LU of air either side of the target when nothing moves", () => {
    const flat = [point(0, -16, -16), point(10, -16, -16)];
    const scale = loudnessScale(flat, -16, WIDTH, HEIGHT)!;
    expect([scale.lo, scale.hi]).toEqual([-23, -9]);
  });

  it("ignores silence so one gap does not flatten the chart", () => {
    const withGap = [point(0, -16, -16), point(10, SILENCE_FLOOR - 50, -120), point(20, -14, -15)];
    const scale = loudnessScale(withGap, -16, WIDTH, HEIGHT)!;
    expect([scale.lo, scale.hi]).toEqual([-23, -9]);
  });

  it("maps a click back to a second on the part's timeline", () => {
    const scale = loudnessScale(points, -16, WIDTH, HEIGHT)!;
    expect(scale.timeAt(44)).toBe(0);
    expect(scale.timeAt(592)).toBe(60);
    expect(scale.timeAt(318)).toBeCloseTo(30, 6);
    // The axis labels and the padding are not part of the timeline.
    expect(scale.timeAt(0)).toBe(0);
    expect(scale.timeAt(1000)).toBe(60);
    // Round trip: the pixel a second maps to reads back as that second.
    for (const t of [0, 7.5, 41.2, 60]) expect(scale.timeAt(scale.xOf(t))).toBeCloseTo(t, 6);
  });

  it("has nothing to draw with no points or no room", () => {
    expect(loudnessScale([], -16, WIDTH, HEIGHT)).toBeNull();
    expect(loudnessScale(points, -16, CHART_INSET.left + CHART_INSET.right, HEIGHT)).toBeNull();
    expect(loudnessScale(points, -16, WIDTH, CHART_INSET.top + CHART_INSET.bottom)).toBeNull();
  });

  it("gives a single-point series the full width instead of dividing by zero", () => {
    const scale = loudnessScale([point(12, -15, -15)], -16, WIDTH, HEIGHT)!;
    expect([scale.t0, scale.t1]).toEqual([12, 13]);
    expect(Number.isFinite(scale.xOf(12))).toBe(true);
    expect(scale.xOf(12)).toBe(44);
  });
});

describe("true-peak overshoot marks", () => {
  it("marks only the windows above the ceiling, at their own pixel", () => {
    const points = [
      point(0, -16, -16, -3),
      point(10, -16, -16, -0.5),
      point(20, -16, -16, -1),
      point(30, -16, -16, 0.4),
    ];
    const scale = loudnessScale(points, -16, WIDTH, HEIGHT)!;
    const marks = overshootMarks(points, -1, scale);
    // -1 dBTP exactly is not over the ceiling; -0.5 and +0.4 are.
    expect(marks.map(mark => mark.t)).toEqual([10, 30]);
    expect(marks.map(mark => mark.tp)).toEqual([-0.5, 0.4]);
    expect(marks[0].x).toBe(Math.round(scale.xOf(10)));
    expect(marks[1].x).toBe(Math.round(scale.xOf(30)));
  });

  it("collapses a run of overshoots into one tick, keeping the worst peak", () => {
    // Two minutes of 100 ms windows over a 548 px plot put several windows on
    // every column: the chart must not stack them all on one pixel.
    const points = Array.from({ length: 1200 }, (_, index) => point(index * 0.1, -16, -16, -0.9 + index * 0.0005));
    const scale = loudnessScale(points, -16, WIDTH, HEIGHT)!;
    const marks = overshootMarks(points, -1, scale);
    expect(marks.length).toBeLessThan(points.length);
    expect(new Set(marks.map(mark => mark.x)).size).toBe(marks.length);
    const worst = Math.max(...points.map(entry => entry.tp));
    expect(Math.max(...marks.map(mark => mark.tp))).toBeCloseTo(worst, 6);
  });

  it("marks nothing without a scale, without overshoots, or on a non-finite peak", () => {
    const points = [point(0, -16, -16, -3), point(10, -16, -16, Number.NaN)];
    expect(overshootMarks(points, -1, null)).toEqual([]);
    expect(overshootMarks(points, -1, loudnessScale(points, -16, WIDTH, HEIGHT))).toEqual([]);
  });
});

describe("gridlines", () => {
  it("always draws the target and its tolerance band, then 6 LU steps that fit", () => {
    const points = [point(0, -30, -30), point(10, -6, -6)];
    const scale = loudnessScale(points, -16, WIDTH, HEIGHT)!;
    const values = gridValues(scale, -16);
    expect(values).toContain(-16);
    expect(values).toContain(-14);
    expect(values).toContain(-18);
    // Nothing outside the axis is drawn.
    for (const value of values) expect(value).toBeGreaterThanOrEqual(scale.lo);
    for (const value of values) expect(value).toBeLessThanOrEqual(scale.hi);
    expect([...values].sort((a, b) => a - b)).toEqual(values);
  });
});
