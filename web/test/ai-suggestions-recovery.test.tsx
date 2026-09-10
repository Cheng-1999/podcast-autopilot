// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AISuggestions } from "../src/editor/AISuggestions";
import { fetchSavedAISuggestions } from "../src/api/client";
import { serializeSuggestions, suggestionKey } from "../src/editor/suggestionStorage";

vi.mock("../src/i18n", () => ({ useLocale: () => ({ locale: "en", t: (key: string) => key }) }));
vi.mock("../src/api/client", () => ({
  fetchAiSuggestStatus: vi.fn().mockResolvedValue({ configured: true, executable_available: true, reasons: [] }),
  fetchSavedAISuggestions: vi.fn(), suggestCutsAI: vi.fn(),
}));
const suggestion = { start: 1, end: 2, reason: "Recovered proposal", valid: true, errors: [] };
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
let container: HTMLDivElement;
async function panel() {
  container = document.createElement("div");
  root = createRoot(container);
  await act(async () => { root.render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <AISuggestions id="episode" part="part" profile="default" sourceHash="hash" items={[]} disabled={false} onAccept={() => true} onSelect={() => {}} />
  </QueryClientProvider>); });
}
afterEach(() => { act(() => root.unmount()); localStorage.clear(); vi.clearAllMocks(); });
it("recovers project suggestions when browser storage is empty", async () => {
  vi.mocked(fetchSavedAISuggestions).mockResolvedValue({ ok: true, source_hash: "hash", suggestions: [suggestion] });
  await panel();
  expect(container.textContent).toContain("Recovered proposal");
});
it("does not restore proposals dismissed in this browser", async () => {
  localStorage.setItem(suggestionKey("episode", "part", "default", "hash"), serializeSuggestions([]));
  await panel();
  expect(fetchSavedAISuggestions).not.toHaveBeenCalled();
  expect(container.textContent).not.toContain("Recovered proposal");
});

it("does not restore suggestions for different audio", async () => {
  vi.mocked(fetchSavedAISuggestions).mockResolvedValue({ ok: true, source_hash: "different", suggestions: [suggestion] });
  await panel();
  expect(container.textContent).not.toContain("Recovered proposal");
});

it("shows a recovery error rather than pretending nothing was saved", async () => {
  vi.mocked(fetchSavedAISuggestions).mockRejectedValue(new Error("Could not read saved AI suggestions"));
  await panel();
  expect(container.querySelector('[role="alert"]')?.textContent).toContain("Could not read saved AI suggestions");
});

it("restores reviewer disagreement and leaves acceptance under human control", async () => {
  vi.mocked(fetchSavedAISuggestions).mockResolvedValue({ ok: true, source_hash: "hash", suggestions: [{
    ...suggestion, consensus: "disputed", reviews: [
      { provider: "claude", decision: "reject", reason: "Cut changes meaning" },
      { provider: "codex", decision: "approve", reason: "Retake" },
      { provider: "antigravity", decision: "error", reason: "Timed out" },
    ],
  }] });
  await panel();
  expect(container.querySelector("summary")?.textContent).toBe("editor.consensus.disputed");
  expect(container.textContent).toContain("Cut changes meaning");
  expect(container.textContent).toContain("Timed out");
  const accept = Array.from(container.querySelectorAll("button")).find(b => b.textContent === "review.aiSuggestAccept");
  expect(accept?.disabled).toBe(false);
});
