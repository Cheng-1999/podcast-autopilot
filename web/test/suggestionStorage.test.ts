import { describe, expect, it } from "vitest";
import { parseSuggestions, serializeSuggestions, suggestionKey } from "../src/editor/suggestionStorage";
const suggestion = { start: 2, end: 4, reason: "Repeated sentence", valid: true, errors: [] };
describe("persistent AI suggestions", () => {
  it("round trips suggestions and an explicitly dismissed empty list", () => {
    expect(parseSuggestions(serializeSuggestions([suggestion]))).toEqual([suggestion]);
    expect(parseSuggestions(serializeSuggestions([]))).toEqual([]);
    expect(parseSuggestions(null)).toBeNull();
  });
  it("isolates episode, part, profile and changed audio", () => {
    const key = suggestionKey("episode", "part", "default", "hash");
    expect(suggestionKey("episode2", "part", "default", "hash")).not.toBe(key);
    expect(suggestionKey("episode", "part2", "default", "hash")).not.toBe(key);
    expect(suggestionKey("episode", "part", "other", "hash")).not.toBe(key);
    expect(suggestionKey("episode", "part", "default", "changed")).not.toBe(key);
    expect(suggestionKey("a:b", "c", "d", "e")).not.toBe(suggestionKey("a", "b:c", "d", "e"));
  });
  it("rejects malformed, oversized and incompatible records", () => {
    for (const raw of ["{", "x".repeat(4_000_001), '{"version":2,"suggestions":[]}', JSON.stringify({ version: 1, suggestions: [{ ...suggestion, end: -1 }] }), JSON.stringify({ version: 1, suggestions: [{ ...suggestion, errors: [42] }] })]) expect(() => parseSuggestions(raw)).toThrow();
  });
  it("preserves review evidence and rejects malformed reviewer records", () => {
    const reviewed = { ...suggestion, consensus: "incomplete" as const, reviews: [
      { provider: "claude" as const, decision: "approve" as const, reason: "retake" },
      { provider: "codex" as const, decision: "abstain" as const, reason: "unclear" },
      { provider: "antigravity" as const, decision: "error" as const, reason: "timeout" },
    ] };
    expect(parseSuggestions(serializeSuggestions([reviewed]))).toEqual([reviewed]);
    for (const reviews of [[null], [reviewed.reviews[0]], Array(3).fill(reviewed.reviews[0])]) {
      expect(() => parseSuggestions(JSON.stringify({ version: 1, suggestions: [{ ...reviewed, reviews }] }))).toThrow();
    }
  });
});
