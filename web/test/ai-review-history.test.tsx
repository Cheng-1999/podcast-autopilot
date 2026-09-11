// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AIReviewHistory } from "../src/editor/AIReviewHistory";
import * as api from "../src/editor/api";

vi.mock("../src/i18n", () => ({
  useLocale: () => ({ locale: "en", t: (key: string, params?: Record<string, unknown>) => {
    if (params) {
      return Object.entries(params).reduce((acc, [k, v]) => acc.replace(`{{${k}}}`, String(v)), key);
    }
    return key;
  }}),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
let container: HTMLDivElement;

const sampleRun: api.AIRunSummary = {
  id: "a".repeat(64),
  readable: true,
  suggestion_count: 2,
  provenance: {
    schema: "podcast-autopilot.ai-run/v1",
    started_at: "2026-09-09T10:00:00Z",
    completed_at: "2026-09-09T10:01:00Z",
    profile: "default",
    input_fingerprint: "fp123",
    plan_revision: "rev123",
    evidence: "transcript-only",
    proposer: { mode: "command", model: null, identity_verified: false },
    reviewers: [
      { provider: "claude", mode: "builtin", model: null, identity_verified: false },
      { provider: "codex", mode: "builtin", model: null, identity_verified: false },
      { provider: "antigravity", mode: "builtin", model: null, identity_verified: false },
    ],
  },
};

const sampleDetail: api.AIRunDetail = {
  ok: true,
  source_hash: "source123",
  provenance: sampleRun.provenance,
  suggestions: [
    {
      start: 5.0,
      end: 8.5,
      reason: "Redundant retake of opening sentence",
      valid: true,
      errors: [],
      consensus: "approved",
      reviews: [
        { provider: "claude", decision: "approve", reason: "Clearly redundant repetition" },
        { provider: "codex", decision: "approve", reason: "Duplicate speech confirmed" },
        { provider: "antigravity", decision: "approve", reason: "Retake identified" },
      ],
    },
    {
      start: 12.0,
      end: 15.0,
      reason: "Disputed tangent about weather",
      valid: true,
      errors: [],
      consensus: "disputed",
      reviews: [
        { provider: "claude", decision: "reject", reason: "Contextually relevant banter" },
        { provider: "codex", decision: "approve", reason: "Off-topic" },
        { provider: "antigravity", decision: "abstain", reason: "Uncertain editorial value" },
      ],
    },
  ],
};

async function renderComponent(props?: Partial<Parameters<typeof AIReviewHistory>[0]>) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const onAccept = props?.onAccept ?? vi.fn().mockReturnValue(true);
  const onSelect = props?.onSelect ?? vi.fn();
  await act(async () => {
    root.render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AIReviewHistory
          id="ep1"
          part="part1"
          profile="default"
          disabled={false}
          onAccept={onAccept}
          onSelect={onSelect}
          {...props}
        />
      </QueryClientProvider>
    );
  });
  return { onAccept, onSelect };
}

afterEach(() => {
  if (root) act(() => root.unmount());
  container?.remove();
  vi.restoreAllMocks();
});

it("renders summary when collapsed", async () => {
  await renderComponent();
  const summary = container.querySelector("summary");
  expect(summary?.textContent).toContain("editor.aiHistory");
});

it("lists past runs with reviewer badges when opened", async () => {
  vi.spyOn(api, "listAIRuns").mockResolvedValue({ runs: [sampleRun], total: 1, offset: 0 });
  await renderComponent();

  const details = container.querySelector("details")!;
  details.open = true;
  await act(async () => {
    details.dispatchEvent(new Event("toggle"));
  });
  await act(async () => {
    await Promise.resolve();
  });
  expect(container.textContent).toContain("editor.candidatesCount");
  expect(container.textContent).toContain("[claude, codex, antigravity]");
  expect(container.textContent).toContain("editor.loadRun");
});

it("inspects a run without modifying draft, shows votes and allows auditioning", async () => {
  vi.spyOn(api, "listAIRuns").mockResolvedValue({ runs: [sampleRun], total: 1, offset: 0 });
  vi.spyOn(api, "getAIRun").mockResolvedValue(sampleDetail);
  const { onSelect, onAccept } = await renderComponent();

  const details = container.querySelector("details")!;
  details.open = true;
  await act(async () => {
    details.dispatchEvent(new Event("toggle"));
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });

  // Click Inspect run button
  const inspectBtn = Array.from(container.querySelectorAll("button")).find(b => b.textContent === "editor.loadRun");
  expect(inspectBtn).toBeDefined();
  await act(async () => {
    inspectBtn?.click();
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });

  // Check detail view
  expect(container.textContent).toContain("Redundant retake of opening sentence");
  expect(container.textContent).toContain("Disputed tangent about weather");
  expect(container.textContent).toContain("editor.consensus.approved");
  expect(container.textContent).toContain("editor.consensus.disputed");
  expect(container.textContent).toContain("claude (builtin) · codex (builtin) · antigravity (builtin)");

  // Reviewer details
  expect(container.textContent).toContain("Clearly redundant repetition");
  expect(container.textContent).toContain("Contextually relevant banter");

  // Draft was NOT modified simply by inspecting
  expect(onAccept).not.toHaveBeenCalled();

  // Audition candidate
  const auditionBtns = Array.from(container.querySelectorAll("button")).filter(b => b.textContent === "editor.inspectCandidate");
  expect(auditionBtns.length).toBe(2);
  await act(async () => {
    auditionBtns[0]?.click();
  });
  expect(onSelect).toHaveBeenCalledWith(sampleDetail.suggestions[0]);
  expect(onAccept).not.toHaveBeenCalled();

  // Explicitly accept candidate into draft
  const acceptBtns = Array.from(container.querySelectorAll("button")).filter(b => b.textContent === "editor.acceptFromHistory");
  expect(acceptBtns.length).toBe(2);
  await act(async () => {
    acceptBtns[0]?.click();
  });
  expect(onAccept).toHaveBeenCalledWith(sampleDetail.suggestions[0]);

  // Back button returns to run list
  const backBtn = Array.from(container.querySelectorAll("button")).find(b => b.textContent?.includes("editor.backToHistory"));
  expect(backBtn).toBeDefined();
  await act(async () => {
    backBtn?.click();
  });
  expect(container.textContent).toContain("editor.loadRun");
});

it("shows damaged state for unreadable run record", async () => {
  const damagedRun: api.AIRunSummary = { id: "d".repeat(64), readable: false };
  vi.spyOn(api, "listAIRuns").mockResolvedValue({ runs: [damagedRun], total: 1, offset: 0 });
  await renderComponent();

  const details = container.querySelector("details")!;
  details.open = true;
  await act(async () => {
    details.dispatchEvent(new Event("toggle"));
  });
  // The run record is fetched when the details open: wait for the row rather
  // than for a fixed number of microtasks, which loses the race on a loaded
  // machine and made this test flaky.
  const damagedButton = () => Array.from(container.querySelectorAll("button")).find(b => b.textContent === "editor.runUnreadable");
  const deadline = Date.now() + 3000;
  while (!damagedButton() && Date.now() < deadline) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  }

  const button = damagedButton();
  expect(button).toBeDefined();
  expect(button?.disabled).toBe(true);
});
