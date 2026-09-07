// @vitest-environment jsdom
// Regression coverage for the manual-cut feature (T-0021): before this, the
// only way to remove audio was via the automatic pause/filler detectors, so
// an off-topic tangent or a retake mistake they didn't flag had no path to
// removal short of hand-editing plan.json. This exercises the "mark start /
// end cut here" flow end to end against a mocked addManualCut.
import React from "react";
import ReactDOM from "react-dom/client";
import { act } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { LocaleContext, getMessage, interpolate } from "../src/i18n";
import type { MessageKey } from "../src/i18n/messages";
import { SUPPORTED_LOCALES, type Locale } from "../src/i18n/types";
import { ReviewPage } from "../src/pages/ReviewPage";
import type { AISuggestStatus, EpisodeDetail, PlanResponse } from "../src/api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
// jsdom has no layout engine, so scrollIntoView (used by ItemList to keep the
// selected row visible) is simply absent.
if (!window.HTMLElement.prototype.scrollIntoView) {
  window.HTMLElement.prototype.scrollIntoView = () => {};
}

vi.mock("../src/api/client", () => ({
  fetchEpisode: vi.fn(),
  fetchPlan: vi.fn(),
  fetchTranscript: vi.fn(),
  fetchPeaks: vi.fn(),
  putPlan: vi.fn(),
  addManualCut: vi.fn(),
  suggestCutsAI: vi.fn(),
  fetchAiSuggestStatus: vi.fn(),
  runEpisode: vi.fn(),
  mediaUrl: vi.fn(() => "http://localhost/media.wav"),
  parseReapplyOptions: vi.fn(() => ({ profile: "default", model: undefined })),
}));

import {
  fetchEpisode,
  fetchPlan,
  fetchTranscript,
  fetchPeaks,
  addManualCut,
  suggestCutsAI,
  fetchAiSuggestStatus,
  putPlan,
  parseReapplyOptions,
} from "../src/api/client";

const AI_READY_STATUS: AISuggestStatus = {
  profile: "default",
  profile_config_found: true,
  configured: true,
  executable_available: true,
  reasons: [],
};

function t(key: MessageKey, params?: Record<string, string | number>) {
  return interpolate(getMessage("en", key), params);
}

const EPISODE: EpisodeDetail = {
  id: "ep1", path: "ep1", example: false, title: "Ep 1", episode: 1,
  parts: ["part1.wav"], status: "done", last_run_time: null, final_mp3: null,
  duration: null, lufs: null, job_id: null,
  report_available: false,
  parts_detail: [{ stem: "part1", source: null, loudness_before: null, loudness_after: null, seconds_removed: null, transcript: null, plan: null, stages: [], disabled_filler_proposals: [] }],
  assembly: {}, reapply_command: null,
};

const PLAN: PlanResponse = {
  schema: "v1",
  created: "2026-01-01T00:00:00Z",
  source: { path: "part1.clean.wav", sha256: "abc", duration: 60, sr: 16000, channels: 1 },
  profile: {},
  items: [{ id: "keep-0001", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true }],
};

function mountReviewPage(locale: Locale = "en") {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = ReactDOM.createRoot(container);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const localeValue = { locale, setLocale: () => {}, t: (key: MessageKey, params?: Record<string, string | number>) => interpolate(getMessage(locale, key), params) };

  act(() => {
    root.render(
      React.createElement(
        QueryClientProvider,
        { client: queryClient },
        React.createElement(
          LocaleContext.Provider,
          { value: localeValue },
          React.createElement(
            MemoryRouter,
            { initialEntries: ["/episodes/ep1/review"] },
            React.createElement(
              Routes,
              null,
              React.createElement(Route, { path: "/episodes/:id/review", element: React.createElement(ReviewPage) })
            )
          )
        )
      )
    );
  });

  return {
    container,
    unmount: () => act(() => root.unmount()),
    buttonWithText: (text: string) => Array.from(container.querySelectorAll("button")).find((b) => b.textContent === text),
    audio: () => container.querySelector("audio") as HTMLAudioElement,
  };
}

async function flush() {
  for (let i = 0; i < 10; i++) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
}

describe("ReviewPage repeat proposals", () => {
  afterEach(() => { vi.clearAllMocks(); });

  it.each(SUPPORTED_LOCALES)("labels, toggles, summarizes, and saves repeats in %s", async (locale) => {
    vi.mocked(fetchEpisode).mockResolvedValue(EPISODE);
    vi.mocked(fetchPlan).mockResolvedValue({ ...PLAN, items: [...PLAN.items,
      { id: "repeat-0001", kind: "repeat", start: 5, end: 8, reason: "Similar to later take", enabled: false },
    ] });
    vi.mocked(fetchTranscript).mockResolvedValue({ language: "en", duration: 60, segments: [] });
    vi.mocked(fetchPeaks).mockResolvedValue({ wav_sha256: "abc", buckets: 0, peaks: [] });
    vi.mocked(fetchAiSuggestStatus).mockResolvedValue(AI_READY_STATUS);
    vi.mocked(putPlan).mockResolvedValue({ ok: true });
    const view = mountReviewPage(locale);
    try {
      await flush();
      const toggle = view.container.querySelector<HTMLInputElement>('[data-testid="item-toggle-repeat-0001"]')!;
      const row = toggle.closest("tr")!;
      expect(row.textContent).toContain(getMessage(locale, "review.repeat"));
      expect(row.textContent).toContain("Similar to later take");
      expect(toggle.checked).toBe(false);
      const summary = (count: number) => interpolate(getMessage(locale, "review.repeatSummary"), { count });
      expect(view.container.textContent).toContain(summary(0));
      act(() => { toggle.click(); });
      expect(toggle.checked).toBe(true);
      expect(view.container.textContent).toContain(summary(1));
      expect(view.container.textContent).toContain(interpolate(getMessage(locale, "review.fillerSummary"), { count: 0, seconds: "3.0", duration: "01:00.0" }));
      act(() => { view.container.querySelector<HTMLButtonElement>('[data-testid="save-plan-button"]')!.click(); });
      await flush();
      expect(putPlan).toHaveBeenLastCalledWith("ep1", "part1", [
        { id: "keep-0001", enabled: true }, { id: "repeat-0001", enabled: true },
      ]);
      act(() => { toggle.click(); });
      expect(toggle.checked).toBe(false);
      expect(view.container.textContent).toContain(summary(0));
    } finally { view.unmount(); }
  });
});

describe("ReviewPage manual cut", () => {
  beforeEach(() => {
    vi.mocked(fetchEpisode).mockResolvedValue(EPISODE);
    vi.mocked(fetchPlan).mockResolvedValue(PLAN);
    vi.mocked(fetchTranscript).mockResolvedValue({ language: "en", duration: 60, segments: [] });
    vi.mocked(fetchPeaks).mockResolvedValue({ wav_sha256: "abc", buckets: 0, peaks: [] });
    vi.mocked(fetchAiSuggestStatus).mockResolvedValue(AI_READY_STATUS);
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("marks a start, confirms the end, and submits the cut range", async () => {
    vi.mocked(addManualCut).mockResolvedValue({ ok: true, id: "manual-0001", seconds_removed: 5, coverage_ratio: 0.1 });
    const view = mountReviewPage();
    await flush();

    const audio = view.audio();
    Object.defineProperty(audio, "currentTime", { value: 10, configurable: true, writable: true });
    act(() => { audio.dispatchEvent(new Event("timeupdate")); });

    const markButton = view.buttonWithText(t("review.markCutStart"));
    expect(markButton).toBeTruthy();
    act(() => { markButton?.click(); });

    expect(view.container.textContent).toContain(t("review.cuttingFrom", { start: "00:10.0" }));

    Object.defineProperty(audio, "currentTime", { value: 15, configurable: true, writable: true });
    act(() => { audio.dispatchEvent(new Event("timeupdate")); });

    const confirmButton = view.buttonWithText(t("review.confirmCut"));
    act(() => { confirmButton?.click(); });
    await flush();

    expect(addManualCut).toHaveBeenCalledWith("ep1", "part1", { start: 10, end: 15, reason: "manual" });
    // Successful submission resets the pending-cut UI back to the mark button.
    expect(view.buttonWithText(t("review.markCutStart"))).toBeTruthy();
    expect(view.buttonWithText(t("review.confirmCut"))).toBeFalsy();

    view.unmount();
  });

  it("cancels a pending cut without calling the API", async () => {
    const view = mountReviewPage();
    await flush();

    act(() => { view.buttonWithText(t("review.markCutStart"))?.click(); });
    expect(view.buttonWithText(t("review.confirmCut"))).toBeTruthy();

    act(() => { view.buttonWithText(t("common.cancel"))?.click(); });
    await flush();

    expect(addManualCut).not.toHaveBeenCalled();
    expect(view.buttonWithText(t("review.markCutStart"))).toBeTruthy();

    view.unmount();
  });

  it("shows the audit rejection inline and keeps the pending cut editable", async () => {
    vi.mocked(addManualCut).mockResolvedValue({ ok: false, errors: ["item manual-0001 overlaps with keep-0001"] });
    const view = mountReviewPage();
    await flush();

    const audio = view.audio();
    Object.defineProperty(audio, "currentTime", { value: 10, configurable: true, writable: true });
    act(() => { audio.dispatchEvent(new Event("timeupdate")); });
    act(() => { view.buttonWithText(t("review.markCutStart"))?.click(); });

    Object.defineProperty(audio, "currentTime", { value: 15, configurable: true, writable: true });
    act(() => { audio.dispatchEvent(new Event("timeupdate")); });
    act(() => { view.buttonWithText(t("review.confirmCut"))?.click(); });
    await flush();

    expect(view.container.textContent).toContain("overlaps with keep-0001");
    view.unmount();
  });
});

describe("ReviewPage AI suggest", () => {
  beforeEach(() => {
    vi.mocked(fetchEpisode).mockResolvedValue(EPISODE);
    vi.mocked(fetchPlan).mockResolvedValue(PLAN);
    vi.mocked(fetchTranscript).mockResolvedValue({ language: "en", duration: 60, segments: [] });
    vi.mocked(fetchPeaks).mockResolvedValue({ wav_sha256: "abc", buckets: 0, peaks: [] });
    vi.mocked(fetchAiSuggestStatus).mockResolvedValue(AI_READY_STATUS);
    vi.mocked(parseReapplyOptions).mockReturnValue({ profile: "default", model: undefined });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("resolves the episode's profile (not a hardcoded default) for both the setup check and the suggestion request", async () => {
    vi.mocked(parseReapplyOptions).mockReturnValue({ profile: "spotify", model: undefined });
    vi.mocked(fetchAiSuggestStatus).mockResolvedValue({ ...AI_READY_STATUS, profile: "spotify" });
    vi.mocked(suggestCutsAI).mockResolvedValue({ ok: true, suggestions: [] });

    const view = mountReviewPage();
    await flush();

    expect(fetchAiSuggestStatus).toHaveBeenCalledWith("spotify");

    act(() => { view.buttonWithText(t("review.aiSuggest"))?.click(); });
    await flush();

    expect(suggestCutsAI).toHaveBeenCalledWith("ep1", "part1", "spotify");

    view.unmount();
  });

  it("explains how to recover when AI suggestions are not configured, and rechecks on demand", async () => {
    vi.mocked(fetchAiSuggestStatus).mockResolvedValue({
      profile: "default",
      profile_config_found: true,
      configured: false,
      executable_available: false,
      reasons: ["ai_suggest.command is not set for this profile"],
    });

    const view = mountReviewPage();
    await flush();

    // No way to trigger a request while unconfigured -- the suggest button itself is hidden.
    expect(view.buttonWithText(t("review.aiSuggest"))).toBeFalsy();
    expect(view.container.textContent).toContain(
      t("review.aiSetupUnavailable", { profile: "default" })
    );
    expect(view.container.textContent).toContain("ai_suggest.command is not set for this profile");

    vi.mocked(fetchAiSuggestStatus).mockResolvedValue(AI_READY_STATUS);
    act(() => { view.buttonWithText(t("review.aiSetupRecheck"))?.click(); });
    await flush();

    expect(fetchAiSuggestStatus).toHaveBeenCalledTimes(2);
    expect(view.buttonWithText(t("review.aiSuggest"))).toBeTruthy();

    view.unmount();
  });

  it("gives actionable, localized recovery instructions for each unavailable-setup cause", async () => {
    vi.mocked(fetchAiSuggestStatus).mockResolvedValue({
      profile: "default",
      profile_config_found: false,
      configured: false,
      executable_available: false,
      reasons: ["no profiles/default.yaml or profiles/default.example.yaml found under /repo"],
    });
    const missingProfile = mountReviewPage();
    await flush();
    expect(missingProfile.container.textContent).toContain(t("review.aiSetupMissingProfile", { profile: "default" }));
    missingProfile.unmount();

    vi.mocked(fetchAiSuggestStatus).mockResolvedValue({
      profile: "default",
      profile_config_found: true,
      configured: false,
      executable_available: false,
      reasons: ["ai_suggest.command is not set for this profile"],
    });
    const missingCommand = mountReviewPage();
    await flush();
    expect(missingCommand.container.textContent).toContain(t("review.aiSetupMissingCommand", { profile: "default" }));
    missingCommand.unmount();

    vi.mocked(fetchAiSuggestStatus).mockResolvedValue({
      profile: "default",
      profile_config_found: true,
      configured: true,
      executable_available: false,
      reasons: ["configured command 'claude' was not found on PATH"],
    });
    const missingExecutable = mountReviewPage();
    await flush();
    expect(missingExecutable.container.textContent).toContain(t("review.aiSetupMissingExecutable"));
    missingExecutable.unmount();
  });

  it("distinguishes a failed status check from missing configuration, and lets the user retry", async () => {
    vi.mocked(fetchAiSuggestStatus).mockRejectedValue(new Error("network error"));

    const view = mountReviewPage();
    await flush();

    // Must not claim "not set up" when the check itself failed.
    expect(view.container.textContent).not.toContain(t("review.aiSetupUnavailable", { profile: "default" }));
    expect(view.container.textContent).toContain(t("review.aiSetupCheckFailed", { message: "network error" }));

    vi.mocked(fetchAiSuggestStatus).mockResolvedValue(AI_READY_STATUS);
    act(() => { view.buttonWithText(t("review.aiSetupRetry"))?.click(); });
    await flush();

    expect(view.buttonWithText(t("review.aiSuggest"))).toBeTruthy();

    view.unmount();
  });

  it("lists suggestions and lets the user accept one via the existing manual-cut endpoint", async () => {
    vi.mocked(suggestCutsAI).mockResolvedValue({
      ok: true,
      suggestions: [
        { start: 5, end: 8, reason: "redundant retake", valid: true, errors: [] },
        { start: 20, end: 22, reason: "off-topic tangent", valid: false, errors: ["item overlaps with keep-0001"] },
      ],
    });
    vi.mocked(addManualCut).mockResolvedValue({ ok: true, id: "manual-0001" });

    const view = mountReviewPage();
    await flush();

    act(() => { view.buttonWithText(t("review.aiSuggest"))?.click(); });
    await flush();

    expect(suggestCutsAI).toHaveBeenCalledWith("ep1", "part1", "default");
    expect(view.container.textContent).toContain("redundant retake");
    expect(view.container.textContent).toContain("off-topic tangent");

    const addButtons = Array.from(view.container.querySelectorAll("button")).filter(
      (b) => b.textContent === t("review.aiSuggestAccept")
    );
    // The invalid (overlapping) suggestion's Add button must be disabled --
    // only a human dismissing or an accept of the valid one should be possible.
    expect(addButtons[1].disabled).toBe(true);

    act(() => { addButtons[0].click(); });
    await flush();

    expect(addManualCut).toHaveBeenCalledWith("ep1", "part1", { start: 5, end: 8, reason: "redundant retake" });
    // The accepted suggestion is removed from the list; the rejected one stays for the user to dismiss.
    expect(view.container.textContent).not.toContain("redundant retake");
    expect(view.container.textContent).toContain("off-topic tangent");

    view.unmount();
  });

  it("dismisses a suggestion locally without calling any API", async () => {
    vi.mocked(suggestCutsAI).mockResolvedValue({
      ok: true,
      suggestions: [{ start: 5, end: 8, reason: "redundant retake", valid: true, errors: [] }],
    });

    const view = mountReviewPage();
    await flush();
    act(() => { view.buttonWithText(t("review.aiSuggest"))?.click(); });
    await flush();

    act(() => { view.buttonWithText(t("review.aiSuggestDismiss"))?.click(); });

    expect(addManualCut).not.toHaveBeenCalled();
    expect(view.container.textContent).not.toContain("redundant retake");

    view.unmount();
  });

  it("shows a distinct invocation-failure message when a configured CLI request fails", async () => {
    vi.mocked(suggestCutsAI).mockRejectedValue(new Error("the configured CLI exited non-zero"));

    const view = mountReviewPage();
    await flush();
    act(() => { view.buttonWithText(t("review.aiSuggest"))?.click(); });
    await flush();

    expect(view.container.textContent).toContain(t("review.aiInvocationFailedPrefix"));
    expect(view.container.textContent).toContain("the configured CLI exited non-zero");

    view.unmount();
  });
});
