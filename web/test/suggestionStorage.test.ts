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
});
