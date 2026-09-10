import { describe, expect, it } from "vitest";
import { change, crossfadeCurveOf, cutSelection, enableMany, isDirty, protectSelection, toggleEdit, undo, redo, updateItem } from "../src/editor/draft";
import type { PlanItem } from "../src/api/types";

const keep: PlanItem = { id: "keep", kind: "keep", start: 0, end: 60, enabled: true, reason: "" };
describe("editor draft", () => {
  it("protects selected audio and allows explicit undo or disabling", () => {
    const items = protectSelection([keep], { start: 10, end: 15 }, 60, "p", "human");
    expect(items[0]).toEqual(keep);
    expect(() => cutSelection(items, { start: 12, end: 14 }, 60, "cut")).toThrow("protected");
    expect(cutSelection(toggleEdit(items, "p"), { start: 12, end: 14 }, 60, "cut")).toBeDefined();
    expect(undo(change({ past: [], present: [keep], future: [] }, items)).present).toEqual([keep]);
  });
  it("rejects enabling removals that conflict with protection", () => {
    for (const kind of ["cut", "filler", "repeat"]) {
      const removal = { ...keep, id: "remove", kind, start: 12, end: 14, enabled: false };
      const items = protectSelection([keep, removal], { start: 10, end: 15 }, 60, "p", "human");
      expect(() => toggleEdit(items, "remove")).toThrow("protected");
      expect(() => protectSelection([{ ...removal, enabled: true }], { start: 10, end: 15 }, 60, "p", "human")).toThrow("overlap");
    }
  });
  it("undo restores the entire source plan and redo restores the cut", () => {
    const original = [keep];
    const items = cutSelection(original, { start: 10, end: 15 }, 60, "manual-1");
    const edited = change({ past: [], present: original, future: [] }, items);
    expect(items.filter(item => item.kind === "keep").map(item => [item.start, item.end])).toEqual([[0, 10], [15, 60]]);
    expect(undo(edited).present).toEqual(original);
    expect(redo(undo(edited)).present).toEqual(items);
    expect(original).toEqual([keep]);
  });
  it("carves overlapping filler and repeat annotations without losing enabled state", () => {
    const items = [keep, { ...keep, id: "repeat", kind: "repeat", start: 8, end: 18 }, { ...keep, id: "filler", kind: "filler", start: 11, end: 12, enabled: false }];
    const edited = cutSelection(items, { start: 10, end: 15 }, 60, "manual-1");
    expect(edited.filter(item => item.kind === "repeat").map(item => [item.start, item.end, item.enabled])).toEqual([[8, 10, true], [15, 18, true]]);
    expect(edited.some(item => item.kind === "filler")).toBe(false);
  });
  it("rejects invalid ranges and overlaps with active cuts or fades", () => {
    for (const range of [{ start: NaN, end: 3 }, { start: -1, end: 2 }, { start: 2, end: 61 }, { start: 2, end: 2 }]) expect(() => cutSelection([keep], range, 60, "m")).toThrow("range");
    for (const item of [{ ...keep, kind: "cut", start: 10, end: 15 }, { ...keep, kind: "fade", start: 10, end: 15, enabled: false }]) {
      expect(() => cutSelection([item], { start: 12, end: 18 }, 60, "m")).toThrow("overlap");
    }
  });
  it("revises restored audio without re-enabling the unselected remainder", () => {
    const original = [
      { ...keep, end: 10 },
      { ...keep, id: "old", kind: "cut", start: 10, end: 20, enabled: false, reason: "previous decision" },
      { ...keep, id: "after", start: 20 },
    ];
    const revised = cutSelection(original, { start: 12, end: 15 }, 60, "revision");
    expect(revised.filter(item => item.kind === "cut").map(item => [item.start, item.end, item.enabled])).toEqual([
      [10, 12, false], [12, 15, true], [15, 20, false],
    ]);
    expect(undo(change({ past: [], present: original, future: [] }, revised)).present).toEqual(original);
    expect(new Set(revised.map(item => item.id)).size).toBe(revised.length);
  });
  it("enables a whole queue tier in one undoable step", () => {
    const items: PlanItem[] = [
      { ...keep, id: "filler-1", kind: "filler", start: 1, end: 2, enabled: false, reason: "filler:um p=0.91" },
      { ...keep, id: "filler-2", kind: "filler", start: 3, end: 4, enabled: false, reason: "filler:ah p=0.88" },
      { ...keep, id: "filler-3", kind: "filler", start: 5, end: 6, enabled: true, reason: "filler:so p=0.90" },
    ];
    const enabled = enableMany(items, ["filler-1", "filler-2", "filler-3", "missing"]);
    expect(enabled.map(item => item.enabled)).toEqual([true, true, true]);
    expect(items.map(item => item.enabled)).toEqual([false, false, true]);
    const history = change({ past: [], present: items, future: [] }, enabled);
    expect(history.past).toHaveLength(1);
    expect(undo(history).present).toEqual(items);
  });

  it("refuses to bulk-enable a proposal that overlaps protected audio", () => {
    const items: PlanItem[] = [
      { ...keep, id: "protect-1", kind: "protect", start: 0, end: 10, enabled: true, reason: "Protected audio" },
      { ...keep, id: "filler-1", kind: "filler", start: 1, end: 2, enabled: false, reason: "filler:um p=0.91" },
    ];
    expect(() => enableMany(items, ["filler-1"])).toThrow("protected");
  });

  it("updates item properties such as clip gain and fades", () => {
    const original = [keep];
    const updated = updateItem(original, "keep", { gain_db: 3.5, fade_in_s: 0.1 });
    expect(updated[0].gain_db).toBe(3.5);
    expect(updated[0].fade_in_s).toBe(0.1);
    expect(original[0].gain_db).toBeUndefined();
  });
  it("reads the crossfade curve from a plan's render block, defaulting to tri", () => {
    expect(crossfadeCurveOf({ crossfade_curve: "qsin" })).toBe("qsin");
    expect(crossfadeCurveOf({ crossfade_ms: 12 })).toBe("tri");
    expect(crossfadeCurveOf(undefined)).toBe("tri");
    expect(crossfadeCurveOf(null)).toBe("tri");
    expect(crossfadeCurveOf({ crossfade_curve: 5 })).toBe("tri");
  });

  it("counts a changed crossfade curve as an unsaved change, like a changed item", () => {
    const snapshot = { plan: { items: [keep], render: { crossfade_ms: 12 } } };
    expect(isDirty(snapshot, [keep], { crossfadeCurve: "tri" })).toBe(false);
    // Render settings are exported audio, so Save, the guard and the backup
    // must all see this as dirty.
    expect(isDirty(snapshot, [keep], { crossfadeCurve: "qsin" })).toBe(true);
    expect(isDirty(snapshot, [{ ...keep, end: 50 }], { crossfadeCurve: "tri" })).toBe(true);
    // A plan that already stores qsin is clean at qsin and dirty back at tri.
    const curved = { plan: { items: [keep], render: { crossfade_curve: "qsin" } } };
    expect(isDirty(curved, [keep], { crossfadeCurve: "qsin" })).toBe(false);
    expect(isDirty(curved, [keep], { crossfadeCurve: "tri" })).toBe(true);
    expect(isDirty(null, [keep], { crossfadeCurve: "qsin" })).toBe(false);
  });

  it("drops the redo branch when another edit is made", () => {
    const first = change({ past: [], present: [keep], future: [] }, []);
    expect(change(undo(first), [{ ...keep, end: 50 }]).future).toEqual([]);
  });
});
