import { describe, expect, it } from "vitest";
import { canRestore, draftKey, parseDraft, type StoredDraft } from "../src/editor/recovery";

const draft: StoredDraft = { version: 1, revision: "r1", sourceHash: "audio1", items: [{ id: "cut", kind: "cut", start: 1, end: 2, reason: "manual", enabled: true }] };
describe("editor recovery", () => {
  it("round-trips a saved draft", () => expect(parseDraft(JSON.stringify(draft))).toEqual(draft));
  it("rejects corrupt, unsupported, or malformed drafts", () => {
    for (const raw of [null, "{", "null", JSON.stringify({ ...draft, version: 2 }), JSON.stringify({ ...draft, items: [{ start: 1 }] }), "x".repeat(4_000_001)]) expect(parseDraft(raw)).toBeNull();
  });
  it("requires both the saved revision and original audio to match", () => {
    expect(canRestore(draft, "r1", "audio1")).toBe(true);
    expect(canRestore(draft, "r2", "audio1")).toBe(false);
    expect(canRestore(draft, "r1", "audio2")).toBe(false);
  });
  it("carries a bounded undo stack so Undo survives a reload", () => {
    const step = (id: string) => [{ id, kind: "cut", start: 1, end: 2, reason: "manual", enabled: true }];
    const withHistory = { ...draft, history: { past: [step("a"), step("b")], future: [step("c")] } };
    expect(parseDraft(JSON.stringify(withHistory))?.history).toEqual(withHistory.history);
    // A draft written before cross-session undo restores with no stack at all,
    // exactly as it did then.
    expect(parseDraft(JSON.stringify(draft))?.history).toBeUndefined();
  });

  it("clamps an oversized stack and drops a damaged one without losing the items", () => {
    const step = (id: string) => [{ id, kind: "cut", start: 1, end: 2, reason: "manual", enabled: true }];
    const past = Array.from({ length: 31 }, (_, index) => step(`p${index}`));
    const future = Array.from({ length: 12 }, (_, index) => step(`f${index}`));
    const clamped = parseDraft(JSON.stringify({ ...draft, history: { past, future } }))!;
    expect(clamped.history!.past).toHaveLength(30);
    expect(clamped.history!.past[0][0].id).toBe("p1");
    expect(clamped.history!.future).toHaveLength(10);
    expect(clamped.history!.future[0][0].id).toBe("f0");

    // A stack that cannot be read costs the session its history, never the
    // draft: the items on screen are what must not be lost.
    for (const history of [{ past: "no" }, { past: [], future: [[{ start: 1 }]] }, [], 7]) {
      const parsed = parseDraft(JSON.stringify({ ...draft, history }));
      expect(parsed?.items).toEqual(draft.items);
      expect(parsed?.history).toBeUndefined();
    }
  });

  it("isolates episode and part keys even when names contain separators", () => {
    expect(draftKey("a:b", "c")).not.toEqual(draftKey("a", "b:c"));
  });
});
