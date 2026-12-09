import { describe, expect, it } from "vitest";
import { absorbCut, acceptRows, addSplit, boundHistory, canRevertItem, change, changeItems, changeSplits, checkSplit, crossfadeCurveOf, cutSelection, cutSelectionResult, editedDuration, episodesOf, HISTORY_LIMIT, isDirty, liftStored, MIN_SPLIT_GAP, nextEpisodeNumber, numberedSplits, protectSelection, removeSplit, restoreHistory, revertItem, STORED_FUTURE_LIMIT, STORED_PAST_LIMIT, storedHistoryOf, toggleEdit, undo, redo, updateItem, updateSplit, type History } from "../src/editor/draft";
import type { PlanItem, SplitPoint } from "../src/api/types";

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
  it("rejects invalid ranges and overlaps with a fade", () => {
    for (const range of [{ start: NaN, end: 3 }, { start: -1, end: 2 }, { start: 2, end: 61 }, { start: 2, end: 2 }]) expect(() => cutSelection([keep], range, 60, "m")).toThrow("range");
    // A fade is not a removal, so a cut over one is still refused. An enabled
    // cut is no longer a refusal: it is absorbed or trimmed (see below).
    expect(() => cutSelection([{ ...keep, kind: "fade", start: 10, end: 15, enabled: false }], { start: 12, end: 18 }, 60, "m")).toThrow("overlap");
    expect(cutSelection([{ ...keep, kind: "cut", start: 10, end: 15 }], { start: 12, end: 18 }, 60, "m")
      .filter(item => item.kind === "cut").map(item => [item.start, item.end])).toEqual([[10, 12], [12, 18]]);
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
    const enabled = acceptRows(items, [{ id: "filler-1" }, { id: "filler-2" }, { id: "filler-3" }, { id: "missing" }]);
    expect(enabled.map(item => item.enabled)).toEqual([true, true, true]);
    expect(items.map(item => item.enabled)).toEqual([false, false, true]);
    const history = change({ past: [], present: items, future: [] }, enabled);
    expect(history.past).toHaveLength(1);
    expect(undo(history).present).toEqual(items);
  });

  it("carries each accepted row's removal mode into the same undoable step", () => {
    const items: PlanItem[] = [
      { ...keep, id: "filler-1", kind: "filler", start: 1, end: 2, enabled: false, reason: "filler:um p=0.91" },
      { ...keep, id: "repeat-1", kind: "repeat", start: 3, end: 4, enabled: false, reason: "repeat:0.83" },
      { ...keep, id: "filler-2", kind: "filler", start: 5, end: 6, enabled: false, mode: "mute", reason: "filler:so p=0.90" },
    ];
    // Exactly what Accept all sends: one row muted, one cut, one clearing a
    // mode the plan already carried.
    const accepted = acceptRows(items, [
      { id: "filler-1", mode: "mute" }, { id: "repeat-1", mode: "cut" }, { id: "filler-2", mode: "cut" },
    ]);
    expect(accepted.map(item => [item.enabled, item.mode])).toEqual([[true, "mute"], [true, undefined], [true, undefined]]);
    // One change, one undo: the modes go back with the enabled flags.
    const history = change({ past: [], present: items, future: [] }, accepted);
    expect(history.past).toHaveLength(1);
    expect(undo(history).present).toEqual(items);
    // A row with no mode leaves the item's own mode alone.
    expect(acceptRows(items, [{ id: "filler-2" }])[2].mode).toBe("mute");
  });

  it("refuses to bulk-enable a proposal that overlaps protected audio", () => {
    const items: PlanItem[] = [
      { ...keep, id: "protect-1", kind: "protect", start: 0, end: 10, enabled: true, reason: "Protected audio" },
      { ...keep, id: "filler-1", kind: "filler", start: 1, end: 2, enabled: false, reason: "filler:um p=0.91" },
    ];
    expect(() => acceptRows(items, [{ id: "filler-1", mode: "mute" }])).toThrow("protected");
  });

  it("keeps 200 undo steps in memory instead of 100", () => {
    expect(HISTORY_LIMIT).toBe(200);
    let history: History<PlanItem[]> = { past: [], present: [], future: [] };
    for (let step = 1; step <= 250; step += 1) history = change(history, [{ ...keep, id: `step-${step}` }]);
    expect(history.past).toHaveLength(HISTORY_LIMIT);
    // The oldest steps fall off the bottom; the newest 200 are all still there.
    expect(history.past[0][0].id).toBe("step-50");
    expect(history.past.at(-1)![0].id).toBe("step-249");
  });

  it("bounds the stack that travels with a draft to 30 past and 10 future", () => {
    expect([STORED_PAST_LIMIT, STORED_FUTURE_LIMIT]).toEqual([30, 10]);
    let history: History<PlanItem[]> = { past: [], present: [], future: [] };
    // 31 changes leave 31 past snapshots in memory; only the newest 30 are sent.
    for (let step = 1; step <= 31; step += 1) history = change(history, [{ ...keep, id: `step-${step}` }]);
    expect(history.past).toHaveLength(31);
    const stored = boundHistory(history);
    expect(stored.past).toHaveLength(30);
    expect(stored.past[0][0].id).toBe("step-1");
    expect(stored.past.at(-1)![0].id).toBe("step-30");
    expect(stored.future).toEqual([]);

    // The newest future entries are the ones a Redo reaches first.
    let undone = history;
    for (let step = 0; step < 12; step += 1) undone = undo(undone);
    expect(undone.future).toHaveLength(12);
    const storedUndone = boundHistory(undone);
    expect(storedUndone.future).toHaveLength(10);
    expect(storedUndone.future[0]).toEqual(undone.future[0]);
  });

  it("restores a draft's stack so Undo returns the pre-restore items", () => {
    const onScreen = [{ ...keep, id: "on-screen" }];
    const older = [{ ...keep, id: "older" }];
    const restored = [{ ...keep, id: "restored" }];
    const redoable = [{ ...keep, id: "redoable" }];
    const history = restoreHistory(
      { past: [[{ ...keep, id: "discarded" }]], present: onScreen, future: [] },
      restored,
      { past: [older], future: [redoable] },
    );
    expect(history.present).toEqual(restored);
    // First Undo undoes the restore itself...
    expect(undo(history).present).toEqual(onScreen);
    // ...and the next walks the restored session.
    expect(undo(undo(history)).present).toEqual(older);
    expect(redo(history).present).toEqual(redoable);
  });

  it("keeps this session's own stack when the restored version carried none", () => {
    const earlier = [{ ...keep, id: "earlier" }];
    const onScreen = [{ ...keep, id: "on-screen" }];
    const restored = [{ ...keep, id: "restored" }];
    const before: History<PlanItem[]> = { past: [earlier], present: onScreen, future: [[{ ...keep, id: "dropped" }]] };
    for (const stored of [null, undefined]) {
      // A saved plan version has no stack of its own: loading one is an
      // ordinary undoable edit, exactly as it was before cross-session undo.
      expect(restoreHistory(before, restored, stored)).toEqual(change(before, restored));
      expect(restoreHistory(before, restored, stored)).toEqual({ past: [earlier, onScreen], present: restored, future: [] });
    }
  });

  it("reverts one row to the saved plan as a single undoable change", () => {
    const saved: PlanItem[] = [
      { ...keep, id: "filler-1", kind: "filler", start: 1, end: 2, enabled: false, reason: "filler:um p=0.91" },
      { ...keep, id: "cut-1", kind: "cut", start: 5, end: 6, enabled: true, gain_db: -2, reason: "manual" },
    ];
    const edited = updateItem(
      updateItem(saved, "filler-1", { enabled: true, mode: "mute", gain_db: 3, fade_in_s: 0.2, splice: { gap_ms: 320 } }),
      "cut-1", { enabled: false },
    );
    expect(canRevertItem(edited, saved, "filler-1")).toBe(true);

    const reverted = revertItem(edited, saved, "filler-1");
    expect(reverted[0]).toMatchObject({ enabled: false });
    expect(reverted[0].mode).toBeUndefined();
    expect(reverted[0].gain_db).toBeUndefined();
    expect(reverted[0].fade_in_s).toBeUndefined();
    expect(reverted[0].splice).toBeUndefined();
    // The span and the reason are decisions about audio, not about this row:
    // Revert never moves them.
    expect([reverted[0].start, reverted[0].end, reverted[0].reason]).toEqual([1, 2, "filler:um p=0.91"]);
    // Only the named row moves; the other edit stands.
    expect(reverted[1].enabled).toBe(false);
    expect(JSON.stringify(reverted[0])).toBe(JSON.stringify({ ...saved[0] }));

    const history = change({ past: [], present: edited, future: [] }, reverted);
    expect(history.past).toHaveLength(1);
    expect(undo(history).present).toEqual(edited);
    // A reverted row is no longer revertible, and neither is a row the saved
    // plan never had.
    expect(canRevertItem(reverted, saved, "filler-1")).toBe(false);
    expect(canRevertItem([...reverted, { ...keep, id: "manual-1", kind: "cut" }], saved, "manual-1")).toBe(false);
    expect(revertItem(edited, saved, "manual-1")).toBe(edited);
  });

  // Finding 2: Revert restores `enabled` from the saved plan, so it is another
  // way of enabling a row and answers to the same protected-region rule the
  // checkbox does -- otherwise the draft holds a cut inside protected audio and
  // the apply audit only refuses it at save time.
  it("refuses a revert that would re-enable a cut inside protected audio", () => {
    const saved: PlanItem[] = [
      { ...keep, id: "cut-1", kind: "cut", start: 10, end: 12, enabled: true, reason: "manual" },
    ];
    const disabled = toggleEdit(saved, "cut-1");
    const protectedDraft = protectSelection(disabled, { start: 10, end: 12 }, 60, "protect-1", "human");
    expect(protectedDraft.find(row => row.id === "protect-1")?.enabled).toBe(true);

    expect(() => revertItem(protectedDraft, saved, "cut-1")).toThrow("protected");
    // The same states the checkbox refuses, refused the same way.
    expect(() => toggleEdit(protectedDraft, "cut-1")).toThrow("protected");
    // Nothing was mutated on the way out.
    expect(protectedDraft.find(row => row.id === "cut-1")?.enabled).toBe(false);

    // Disable the protection and the revert goes through again.
    const released = toggleEdit(protectedDraft, "protect-1");
    expect(revertItem(released, saved, "cut-1").find(row => row.id === "cut-1")?.enabled).toBe(true);

    // A revert that leaves `enabled` false is never blocked by a protection.
    const gained = updateItem(protectedDraft, "cut-1", { gain_db: -3 });
    expect(revertItem(gained, saved.map(row => ({ ...row, enabled: false })), "cut-1")
      .find(row => row.id === "cut-1")?.gain_db).toBeUndefined();
  });

  it("updates item properties such as clip gain and fades", () => {
    const original = [keep];
    const updated = updateItem(original, "keep", { gain_db: 3.5, fade_in_s: 0.1 });
    expect(updated[0].gain_db).toBe(3.5);
    expect(updated[0].fade_in_s).toBe(0.1);
    expect(original[0].gain_db).toBeUndefined();
  });
  it("records a mute mode as one undoable, dirty change and clears it on the way back", () => {
    const item: PlanItem = { ...keep, id: "filler-1", kind: "filler", start: 1, end: 2, enabled: true, reason: "filler:um p=0.91" };
    const snapshot = { plan: { items: [item], render: {} } };
    // Exactly what the inspector's Cut/Mute toggle does: updateItem inside change().
    const muted = updateItem([item], "filler-1", { mode: "mute" });
    expect(muted[0].mode).toBe("mute");
    expect(isDirty(snapshot, muted, { crossfadeCurve: "tri" })).toBe(true);
    const history = change({ past: [], present: [item], future: [] }, muted);
    expect(undo(history).present).toEqual([item]);
    expect(redo(undo(history)).present).toEqual(muted);
    // "cut" is the default, so going back clears the field instead of storing
    // it: the plan is byte-identical to the one that was saved.
    const back = updateItem(muted, "filler-1", { mode: undefined });
    expect(back[0].mode).toBeUndefined();
    expect(isDirty(snapshot, back, { crossfadeCurve: "tri" })).toBe(false);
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

const cutRow = (id: string, start: number, end: number, enabled = true): PlanItem =>
  ({ id, kind: "cut", start, end, reason: `pause ${id}`, enabled });
const spans = (items: PlanItem[], kind = "cut") =>
  items.filter(item => item.kind === kind).map(item => [item.start, item.end, item.enabled]);

describe("a cut that absorbs the cuts it covers", () => {
  it("swallows every enabled cut wholly inside it and records their ids", () => {
    const before = [keep, cutRow("pause-1", 12, 12.4), cutRow("pause-2", 18, 18.6)];
    const result = absorbCut(before, { start: 10, end: 20 }, "manual-1");
    expect(result.absorbed).toEqual(["pause-1", "pause-2"]);
    expect(spans(result.items)).toEqual([[10, 20, true]]);
    // The new row says what it took with it, so the plan explains itself.
    expect(result.items.find(item => item.id === "manual-1")!.reason).toBe("manual absorbs: pause-1 pause-2");
    // Nothing was mutated on the way out.
    expect(spans(before)).toEqual([[12, 12.4, true], [18, 18.6, true]]);
  });

  it("trims a cut that only partly overlaps, keeping its identity", () => {
    const result = absorbCut([keep, cutRow("pause-1", 8, 12)], { start: 10, end: 20 }, "manual-1");
    expect(result.absorbed).toEqual([]);
    expect(spans(result.items)).toEqual([[8, 10, true], [10, 20, true]]);
    expect(result.items.filter(item => item.kind === "cut")[0].id).toBe("pause-1");
    // A trim is not an absorb, so the reason stays the plain one.
    expect(result.items.find(item => item.id === "manual-1")!.reason).toBe("manual");
  });

  it("trims the trailing side and splits a cut the new range punches out of", () => {
    expect(spans(absorbCut([keep, cutRow("pause-1", 18, 24)], { start: 10, end: 20 }, "m").items))
      .toEqual([[10, 20, true], [20, 24, true]]);
    const punched = absorbCut([keep, cutRow("wide", 5, 30)], { start: 10, end: 20 }, "m");
    expect(spans(punched.items)).toEqual([[5, 10, true], [10, 20, true], [20, 30, true]]);
    expect(punched.items.filter(item => item.kind === "cut").map(item => item.id)).toEqual(["wide-m-a", "m", "wide-m-b"]);
    expect(punched.absorbed).toEqual([]);
  });

  it("absorbs a cut whose remainder would be shorter than 10 ms", () => {
    // 5 ms of the old cut lies outside the new one: too short to keep, so the
    // whole row goes instead of leaving an unjoinable sliver.
    const thin = absorbCut([keep, cutRow("pause-1", 9.995, 12)], { start: 10, end: 20 }, "m");
    expect(thin.absorbed).toEqual(["pause-1"]);
    expect(spans(thin.items)).toEqual([[10, 20, true]]);
    // A remainder comfortably over the threshold keeps its row: the rule is
    // "shorter than", and 20 ms is not shorter.
    const kept = absorbCut([keep, cutRow("pause-1", 9.98, 12)], { start: 10, end: 20 }, "m");
    expect(kept.absorbed).toEqual([]);
    expect(spans(kept.items)).toEqual([[9.98, 10, true], [10, 20, true]]);
  });

  it("compares the 10 ms remainder the way the backend does, with no epsilon", () => {
    // `plan.absorb_for_cut` writes `head < MIN_CUT_REMNANT_S` on the raw float.
    // 10 - 9.99 is 0.00999999999999979 in binary floating point, so both sides
    // read it as shorter than 10 ms and absorb the row; an epsilon on one side
    // only would make the same edit produce two different plans.
    expect(10 - 9.99).toBeLessThan(0.01);
    const edge = absorbCut([keep, cutRow("pause-1", 9.99, 12)], { start: 10, end: 20 }, "m");
    expect(edge.absorbed).toEqual(["pause-1"]);
    expect(spans(edge.items)).toEqual([[10, 20, true]]);
  });

  it("still refuses a fade and still refuses protected audio", () => {
    expect(() => absorbCut([keep, { ...keep, id: "f", kind: "fade", start: 12, end: 13, enabled: false }], { start: 10, end: 20 }, "m")).toThrow("overlap");
    const guarded = protectSelection([keep], { start: 11, end: 14 }, 60, "p", "human");
    expect(() => absorbCut([...guarded, cutRow("pause-1", 16, 16.4)], { start: 10, end: 20 }, "m")).toThrow("protected");
  });

  it("never lets a mute absorb: it needs the timing it covers to stay", () => {
    const items = [keep, cutRow("pause-1", 12, 12.4)];
    expect(() => absorbCut(items, { start: 10, end: 20 }, "m", "manual", "mute")).toThrow("overlap");
    // With nothing enabled in the way a mute is made, and it carries its mode.
    const muted = absorbCut([keep, cutRow("pause-1", 12, 12.4, false)], { start: 10, end: 20 }, "m", "manual", "mute");
    expect(muted.items.find(item => item.id === "m")!.mode).toBe("mute");
    expect(muted.absorbed).toEqual([]);
  });

  it("drops the filler and repeat proposals whose audio the new removal covers", () => {
    const items: PlanItem[] = [
      keep,
      { ...keep, id: "filler-1", kind: "filler", start: 12, end: 12.3, enabled: true, reason: "filler:um" },
      { ...keep, id: "repeat-1", kind: "repeat", start: 14, end: 15, enabled: true, reason: "repeat:0.8" },
    ];
    const result = absorbCut(items, { start: 10, end: 20 }, "m");
    // Left in place -- even disabled -- the proposal would sit inside no keep
    // span, because this same call carved [10, 20) out of the keep around it,
    // and `audit.py` refuses such an item whatever its `enabled` says. The
    // backend's `absorb_for_cut` drops them for the same reason.
    expect(spans(result.items, "filler")).toEqual([]);
    expect(spans(result.items, "repeat")).toEqual([]);
    expect(result.dropped).toEqual(["filler-1", "repeat-1"]);
    expect(result.absorbed).toEqual([]);
    // Every surviving filler/repeat lies inside a keep: the audit's rule.
    const keeps = result.items.filter(item => item.kind === "keep");
    for (const item of result.items.filter(item => ["filler", "repeat"].includes(item.kind))) {
      expect(keeps.some(span => span.start <= item.start && item.end <= span.end)).toBe(true);
    }
    // A proposal that only half-overlaps still keeps the part outside.
    const partial = absorbCut([keep, { ...keep, id: "repeat-2", kind: "repeat", start: 18, end: 22, enabled: true, reason: "repeat:0.8" }], { start: 10, end: 20 }, "m");
    expect(spans(partial.items, "repeat")).toEqual([[20, 22, true]]);
    expect(partial.dropped).toEqual([]);
  });

  it("removes the disabled cuts inside the range, whose audio is covered anyway", () => {
    const result = absorbCut([keep, cutRow("old", 12, 13, false)], { start: 10, end: 20 }, "m");
    expect(spans(result.items)).toEqual([[10, 20, true]]);
    expect(result.absorbed).toEqual([]);
  });

  it("takes every absorbed cut back in one undo step", () => {
    const before: PlanItem[] = [keep, cutRow("pause-1", 12, 12.4), cutRow("pause-2", 18, 18.6)];
    const history: History<PlanItem[]> = { past: [], present: before, future: [] };
    const result = cutSelectionResult(before, { start: 10, end: 20 }, 60, "manual-1");
    const after = change(history, result.items);
    expect(after.past).toHaveLength(1);
    expect(undo(after).present).toEqual(before);
    expect(redo(undo(after)).present).toEqual(result.items);
  });
});

const split = (id: string, at: number, episode: number, title = ""): SplitPoint => ({ id, at, title, episode });
/** What a split made by `podcast_autopilot splits --at ...` looks like on the
 * wire: `--episode` defaults to None and `plan.py` drops the key entirely. */
const bareSplit = (id: string, at: number, title = ""): SplitPoint => ({ id, at, title });

describe("episode splits", () => {
  it("refuses a split outside the recording, too close to another, or inside an edit", () => {
    expect(MIN_SPLIT_GAP).toBe(30);
    for (const at of [0, -1, 60, 61, Number.NaN]) expect(() => checkSplit([], [keep], at, 60)).toThrow("splitRange");
    expect(() => checkSplit([split("s1", 30, 11)], [keep], 45, 600)).toThrow("splitSpacing");
    // Exactly 30 s away is allowed.
    expect(() => checkSplit([split("s1", 30, 11)], [keep], 60, 600)).not.toThrow();
    // Moving a split re-checks every other split but not itself.
    expect(() => checkSplit([split("s1", 30, 11)], [keep], 31, 600, "s1")).not.toThrow();

    const cut = cutRow("cut-1", 100, 120);
    expect(() => checkSplit([], [keep, cut], 110, 600)).toThrow("splitInsideCut");
    // The refusal names the item the split collided with.
    try { checkSplit([], [keep, cut], 110, 600); } catch (err) { expect((err as { itemId?: string }).itemId).toBe("cut-1"); }
    // Start-inclusive, end-exclusive, exactly as `audit.py` reads it: the end
    // boundary is free, the first sample is not. Clicking a cut row seeks the
    // playhead to that first sample, so this is one click away, not theory.
    expect(() => checkSplit([], [keep, cut], 120, 600)).not.toThrow();
    expect(() => checkSplit([], [keep, cut], 100, 600)).toThrow("splitInsideCut");
    const guardedStart = protectSelection([keep], { start: 200, end: 260 }, 600, "p", "human");
    expect(() => checkSplit([], guardedStart, 200, 600)).toThrow("splitInsideProtect");
    expect(() => checkSplit([], guardedStart, 260, 600)).not.toThrow();
    // A disabled cut is not a cut.
    expect(() => checkSplit([], [keep, cutRow("cut-1", 100, 120, false)], 110, 600)).not.toThrow();
    const guarded = protectSelection([keep], { start: 200, end: 240 }, 600, "p", "human");
    expect(() => checkSplit([], guarded, 220, 600)).toThrow("splitInsideProtect");
  });

  it("numbers each new split one past the highest episode the recording makes", () => {
    expect(nextEpisodeNumber([], 9)).toBe(10);
    expect(nextEpisodeNumber([split("s1", 100, 10)], 9)).toBe(11);
    // A hand-numbered split still decides what comes next.
    expect(nextEpisodeNumber([split("s1", 100, 10), split("s2", 200, 21)], 9)).toBe(22);
  });

  it("adds, renames, moves and removes splits in source order", () => {
    const first = addSplit([], [keep], 200, 600, "s1", 10);
    expect(first).toEqual([split("s1", 200, 10)]);
    const second = addSplit(first, [keep], 100, 600, "s2", 11, "Second");
    expect(second.map(entry => entry.id)).toEqual(["s2", "s1"]);
    expect(() => addSplit(second, [keep], 110, 600, "s3", 12)).toThrow("splitSpacing");
    const renamed = updateSplit(second, [keep], "s1", { title: "Careers", episode: 12 }, 600);
    expect(renamed.find(entry => entry.id === "s1")).toEqual(split("s1", 200, 12, "Careers"));
    // Moving one re-sorts and re-checks; an unmoved field never can.
    expect(updateSplit(renamed, [keep], "s1", { at: 50 }, 600).map(entry => entry.id)).toEqual(["s1", "s2"]);
    expect(() => updateSplit(renamed, [keep], "s1", { at: 120 }, 600)).toThrow("splitSpacing");
    expect(removeSplit(renamed, "s2")).toEqual([split("s1", 200, 12, "Careers")]);
    expect(updateSplit(renamed, [keep], "missing", { title: "x" }, 600)).toBe(renamed);
  });

  it("numbers a split the plan left unnumbered as one past the episode before it", () => {
    // `--episode` defaults to None, `plan.py` pops the key, so the browser sees
    // a split with no number at all. Nothing downstream may read `undefined`.
    const bare = [bareSplit("s1", 200, "Second"), bareSplit("s2", 400, "Third")];
    expect(numberedSplits(bare, 9).map(entry => entry.episode)).toEqual([10, 11]);
    // An explicit number wins and the rule continues from it.
    expect(numberedSplits([bareSplit("s1", 200), split("s2", 400, 20), bareSplit("s3", 600)], 9)
      .map(entry => entry.episode)).toEqual([10, 20, 21]);
    // Resolution runs in source order, not array order.
    expect(numberedSplits([bareSplit("s2", 400), bareSplit("s1", 200)], 9).map(entry => [entry.id, entry.episode]))
      .toEqual([["s1", 10], ["s2", 11]]);
    // The next split is a real number, never NaN.
    expect(nextEpisodeNumber(bare, 9)).toBe(12);
    expect(Number.isInteger(nextEpisodeNumber([bareSplit("s1", 200)], 9))).toBe(true);
    // The episode rows read the resolved numbers too.
    expect(episodesOf(bare, 600, { episode: 9, title: "All of it" }).map(row => row.episode)).toEqual([9, 10, 11]);
  });

  it("derives one episode per split, the first from the manifest", () => {
    const base = { episode: 9, title: "The whole recording" };
    expect(episodesOf([], 600, base)).toEqual([{ episode: 9, title: "The whole recording", start: 0, end: 600, splitId: null }]);
    const rows = episodesOf([split("s2", 400, 11, "Third"), split("s1", 200, 10, "Second")], 600, base);
    expect(rows.map(row => [row.episode, row.title, row.start, row.end, row.splitId])).toEqual([
      [9, "The whole recording", 0, 200, null],
      [10, "Second", 200, 400, "s1"],
      [11, "Third", 400, 600, "s2"],
    ]);
  });

  it("reads each episode's edited length from the draft, not from the last render", () => {
    const items = [keep, cutRow("c1", 100, 130), { ...cutRow("c2", 150, 160), mode: "mute" as const }, cutRow("c3", 500, 520, false)];
    // 30 s removed inside the range; the mute keeps its time and the disabled
    // cut removes nothing.
    expect(editedDuration(items, 0, 200)).toBe(170);
    expect(editedDuration(items, 400, 600)).toBe(200);
    // A cut straddling the boundary only counts the part inside.
    expect(editedDuration(items, 120, 200)).toBe(70);
  });

  it("puts splits on the same undo stack as the items", () => {
    const start = { items: [keep], splits: [] as SplitPoint[] };
    const history: History = { past: [], present: start, future: [] };
    const withSplit = changeSplits(history, [split("s1", 200, 10)]);
    expect(withSplit.present.items).toBe(start.items);
    expect(undo(withSplit).present).toEqual(start);
    expect(redo(undo(withSplit)).present.splits).toEqual([split("s1", 200, 10)]);
    // An item change leaves the splits where they were, in one step.
    const withCut = changeItems(withSplit, [keep, cutRow("c1", 10, 12)]);
    expect(withCut.present.splits).toEqual([split("s1", 200, 10)]);
    expect(undo(withCut).present.items).toEqual([keep]);
  });

  it("counts a changed split list as an unsaved change", () => {
    const snapshot = { plan: { items: [keep], render: {}, splits: [split("s1", 200, 10)] } };
    expect(isDirty(snapshot, { items: [keep], splits: [split("s1", 200, 10)] }, { crossfadeCurve: "tri" })).toBe(false);
    expect(isDirty(snapshot, { items: [keep], splits: [] }, { crossfadeCurve: "tri" })).toBe(true);
    expect(isDirty(snapshot, { items: [keep], splits: [split("s1", 200, 10, "named")] }, { crossfadeCurve: "tri" })).toBe(true);
    // A plan that carries no splits is clean against an empty draft list.
    expect(isDirty({ plan: { items: [keep], render: {} } }, { items: [keep], splits: [] }, { crossfadeCurve: "tri" })).toBe(false);
    expect(isDirty({ plan: { items: [keep], render: {} } }, { items: [keep], splits: [split("s1", 200, 10)] }, { crossfadeCurve: "tri" })).toBe(true);
  });

  it("stores the stack as plan items and lifts it back with the draft's splits", () => {
    const splits = [split("s1", 200, 10)];
    const history: History = {
      past: [{ items: [keep], splits: [] }],
      present: { items: [keep, cutRow("c1", 10, 12)], splits },
      future: [{ items: [], splits }],
    };
    // The server validates a backup's history as plan items, so that is what
    // travels; the splits ride beside it.
    const stored = storedHistoryOf(history);
    expect(stored.past).toEqual([[keep]]);
    expect(stored.future).toEqual([[]]);
    const lifted = liftStored(stored, splits)!;
    expect(lifted.past).toEqual([{ items: [keep], splits }]);
    expect(liftStored(null, splits)).toBeNull();
    // A restore then walks the items exactly as it did before splits existed.
    const restored = restoreHistory(history, { items: [keep], splits }, lifted);
    expect(undo(restored).present).toEqual(history.present);
    expect(undo(undo(restored)).present).toEqual({ items: [keep], splits });
  });
});
