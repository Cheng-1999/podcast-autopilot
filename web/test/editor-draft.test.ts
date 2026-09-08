import { describe, expect, it } from "vitest";
import { change, cutSelection, undo, redo } from "../src/editor/draft";
import type { PlanItem } from "../src/api/types";

const keep: PlanItem = { id: "keep", kind: "keep", start: 0, end: 60, enabled: true, reason: "" };
describe("editor draft", () => {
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
  it("rejects invalid ranges and overlaps including disabled cuts", () => {
    for (const range of [{ start: NaN, end: 3 }, { start: -1, end: 2 }, { start: 2, end: 61 }, { start: 2, end: 2 }]) expect(() => cutSelection([keep], range, 60, "m")).toThrow("range");
    expect(() => cutSelection([{ ...keep, kind: "cut", start: 10, end: 15, enabled: false }], { start: 12, end: 18 }, 60, "m")).toThrow("overlap");
  });
  it("drops the redo branch when another edit is made", () => {
    const first = change({ past: [], present: [keep], future: [] }, []);
    expect(change(undo(first), [{ ...keep, end: 50 }]).future).toEqual([]);
  });
});
