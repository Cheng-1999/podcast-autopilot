import type { AISuggestedCut } from "../api/types";

export const suggestionKey = (episode: string, part: string, profile: string, sourceHash: string) =>
  `autopilot.ai-suggestions:${[episode, part, profile, sourceHash].map(encodeURIComponent).join(":")}`;

export function parseSuggestions(raw: string | null): AISuggestedCut[] | null {
  if (raw === null) return null;
  if (raw.length > 4_000_000) throw new Error("Suggestion backup too large");
  const data = JSON.parse(raw);
  if (data?.version !== 1 || !Array.isArray(data.suggestions) || data.suggestions.length > 20000 || !data.suggestions.every((s: AISuggestedCut) =>
    s && Number.isFinite(s.start) && Number.isFinite(s.end) && s.start >= 0 && s.end > s.start && typeof s.reason === "string" && typeof s.valid === "boolean" && Array.isArray(s.errors) && s.errors.every(error => typeof error === "string")
  )) throw new Error("Invalid suggestion backup");
  return data.suggestions;
}

export function serializeSuggestions(suggestions: AISuggestedCut[]) {
  const raw = JSON.stringify({ version: 1, suggestions });
  parseSuggestions(raw);
  return raw;
}
