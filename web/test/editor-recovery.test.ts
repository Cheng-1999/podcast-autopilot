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
  it("isolates episode and part keys even when names contain separators", () => {
    expect(draftKey("a:b", "c")).not.toEqual(draftKey("a", "b:c"));
  });
});
