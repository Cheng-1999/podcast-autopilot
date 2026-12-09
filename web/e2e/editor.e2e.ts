import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import ts from "typescript";

function wav(seconds: number, channels = 1) {
  const rate = 16000, size = seconds * rate * 2 * channels;
  const bytes = Buffer.alloc(44 + size);
  bytes.write("RIFF", 0); bytes.writeUInt32LE(36 + size, 4); bytes.write("WAVEfmt ", 8);
  bytes.writeUInt32LE(16, 16); bytes.writeUInt16LE(1, 20); bytes.writeUInt16LE(channels, 22);
  bytes.writeUInt32LE(rate, 24); bytes.writeUInt32LE(rate * 2 * channels, 28); bytes.writeUInt16LE(2 * channels, 32); bytes.writeUInt16LE(16, 34);
  bytes.write("data", 36); bytes.writeUInt32LE(size, 40);
  for (let i = 0; i < seconds * rate; i++) for (let channel = 0; channel < channels; channel++) bytes.writeInt16LE(Math.round(Math.sin(i / rate * 440 * Math.PI * 2) * (channel ? 1000 : 4000)), 44 + (i * channels + channel) * 2);
  return bytes;
}

function words(rows: Array<[string, number, number]>) {
  return rows.map(([word, start, end]) => ({ word, start, end, probability: 0.9 }));
}

for (const channels of [1, 2]) test(`editor ${channels}ch selects, cuts, undoes, previews, saves and protects stale drafts`, async ({ page }, testInfo) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  let revision = "r1";
  let saves = 0;
  let items = [{ id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true }];
  const originalItems = structuredClone(items);
  let backedUpItems = structuredClone(items);
  let backedUpHistory: { past: unknown[][]; future: unknown[][] } | null = null;
  let renderConf: Record<string, unknown> | undefined;
  const plan = () => ({ schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels }, profile: { name: "default" }, items, render: renderConf });
  const episode = { id: "editor-test", title: "The conversation worth keeping", episode: 1, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 10000000000, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes") return route.fulfill({ json: [episode] });
    if (path === "/api/episodes/editor-test") return route.fulfill({ json: episode });
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", profile_config_found: true, configured: true, executable_available: true, reasons: [] } });
    if (path.endsWith("/ai-suggest/runs")) return route.fulfill({ json: { runs: [{ id: "f".repeat(64), readable: true }], total: 1, offset: 0 } });
    if (path.includes("/ai-suggest/runs/")) return route.fulfill({ json: { ok: true, suggestions: [{ start: 40, end: 42, reason: "Earlier review evidence", valid: true, errors: [], consensus: "disputed", reviews: [{ provider: "claude", decision: "reject", reason: "Historical context warning" }] }] } });
    if (path.endsWith("/plan/ai-suggest")) return route.fulfill({ json: { ok: true, suggestions: [{ start: 40, end: 42, reason: "Repeated sentence", valid: true, errors: [] }] } });
    if (path.endsWith("/peaks")) {
      const query = new URL(route.request().url()).searchParams;
      return route.fulfill({ json: { start: Number(query.get("start")), end: Number(query.get("end")), peaks: Array.from({ length: 600 }, (_, i) => [-6000 - (i % 13) * 900, 5000 + (i % 19) * 850]), buckets: 600 } });
    }
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [
      { id: 1, start: 0, end: 10, text: "Today we are talking about how to tell a better story.", words: words([["Today", 0, 0.4], [" we", 0.4, 0.8], [" are", 0.8, 1.2], [" talking", 1.2, 2], [" about", 2, 2.6], [" how", 2.6, 3.2], [" to", 3.2, 3.6], [" tell", 3.6, 4.2], [" a", 4.2, 4.4], [" better", 4.4, 5.2], [" story.", 5.2, 10]]) },
      { id: 2, start: 10, end: 15, text: "Let me start that again.", words: words([["Let", 10, 10.4], [" me", 10.4, 10.8], [" start", 10.8, 11.4], [" that", 11.4, 12], [" again.", 12, 15]]) },
      { id: 3, start: 15, end: 60, text: "The best conversations leave room to think.", words: words([["The", 15, 15.4], [" best", 15.4, 16], [" conversations", 16, 17.2], [" leave", 17.2, 17.8], [" room", 17.8, 18.4], [" to", 18.4, 18.8], [" think.", 18.8, 60]]) },
    ] } });
    if (path.endsWith("/editor/preview")) return route.fulfill({ contentType: "audio/wav", body: wav(3) });
    if (path.endsWith("/editor/splice-preview")) return route.fulfill({ contentType: "audio/wav", body: wav(3) });
    if (path.endsWith("/editor/draft-backups")) {
      const body = route.request().postDataJSON();
      backedUpItems = body.items;
      backedUpHistory = body.history ?? null;
      return route.fulfill({ json: { revision: "b".repeat(64) } });
    }
    if (path.endsWith("/editor/history")) return route.fulfill({ json: { versions: [{ revision: "a".repeat(64), archived_at: "2026-09-09T00:00:00Z", compatible: true, readable: true, edits: 0 }], has_more: false } });
    if (path.includes("/editor/history/")) return route.fulfill({ json: { items: new URL(route.request().url()).searchParams.get("drafts") === "true" ? backedUpItems : originalItems, revision } });
    if (path.endsWith("/editor")) {
      if (route.request().method() === "PUT") {
        saves++;
        const draft = route.request().postDataJSON();
        if (draft.revision !== revision) return route.fulfill({ status: 409, json: { detail: "The plan changed in another session. Reload before saving." } });
        items = draft.items; renderConf = draft.render; revision += "x";
      }
      return route.fulfill({ json: { plan: plan(), revision } });
    }
    if (path.includes("/media/")) {
      const bytes = wav(60, channels), requestRange = /^bytes=(\d+)-(\d*)$/.exec(route.request().headers()["range"] ?? "");
      if (requestRange) {
        const start = Number(requestRange[1]), end = Math.min(bytes.length - 1, requestRange[2] ? Number(requestRange[2]) : bytes.length - 1);
        return route.fulfill({ status: 206, headers: { "Content-Range": `bytes ${start}-${end}/${bytes.length}` }, contentType: "audio/wav", body: bytes.subarray(start, end + 1) });
      }
      return route.fulfill({ contentType: "audio/wav", body: bytes });
    }
    return route.fulfill({ status: 404, body: "not found" });
  });
  await page.goto("/episodes/editor-test/review");
  await expect(page).toHaveURL(/\/editor$/);
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  const canvas = page.locator(".editor-timeline");
  // The inspector is tabbed: Queue is the default, and the choice is remembered.
  const tab = (name: string) => page.getByRole("tab", { name: new RegExp(`^${name}$`, "i") });
  await expect(tab("Queue")).toHaveAttribute("aria-selected", "true");
  await expect(tab("Edits")).toHaveAttribute("aria-selected", "false");
  await tab("AI").click();
  await expect(tab("AI")).toHaveAttribute("aria-selected", "true");
  expect(await page.evaluate(() => sessionStorage.getItem("autopilot.editor.tab"))).toBe("ai");
  const historyPanel = page.locator("details").filter({ has: page.locator("summary").filter({ hasText: /^AI review history/ }) });
  await expect(historyPanel).toHaveCount(1);
  await historyPanel.locator("summary").click();
  await page.getByRole("button", { name: "Inspect run", exact: true }).click();
  await expect(page.getByText("Transcript-only evidence. Reviewer identity and model are not verified.", { exact: true })).toBeVisible();
  await historyPanel.getByText("Review disputed — listen before accepting", { exact: true }).click();
  await expect(page.getByText("claude: Reject — Historical context warning", { exact: true })).toBeVisible();
  expect(saves).toBe(0);
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(0);
  await historyPanel.locator(":scope > summary").click();
  await page.getByLabel("Time window", { exact: true }).selectOption("2");
  await expect(page.getByText("Detailed waveform ·", { exact: false })).toBeVisible();
  await expect(canvas).toHaveAttribute("data-channels", String(channels));
  await expect(canvas).toHaveAccessibleName(channels === 1 ? /Mono/ : /Left \(L\).*Right \(R\)/);
  await page.getByRole("button", { name: "Next window", exact: true }).click();
  await expect(page.getByLabel("Timeline position", { exact: true })).toHaveValue("2");
  await page.getByRole("button", { name: "Previous window", exact: true }).click();
  await expect(page.getByLabel("Timeline position", { exact: true })).toHaveValue("0");
  await page.getByLabel("Time window", { exact: true }).selectOption("all");
  if (channels === 2) await page.evaluate(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith("autopilot.ai-suggestions:")) {
        Storage.prototype.setItem = original;
        throw new DOMException("Quota exceeded", "QuotaExceededError");
      }
      return original.call(this, key, value);
    };
  });
  await page.getByRole("button", { name: "Quick cut suggestions", exact: true }).click();
  await expect(page.getByText("Repeated sentence", { exact: true })).toBeVisible();
  if (channels === 2) {
    await expect(page.getByRole("alert")).toContainText("AI suggestion backup");
    await page.getByRole("button", { name: "Retry draft backup", exact: true }).click();
    await expect(page.getByRole("alert")).toHaveCount(0);
  }
  await page.reload();
  await expect(page.getByText("Repeated sentence", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  expect(saves).toBe(0); // Accept changes only the recoverable draft.
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(0);
  await expect(page.getByText("Repeated sentence", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Dismiss", exact: true }).click();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  const sourceMonitor = page.getByLabel("Source monitor only · exports unchanged", { exact: true });
  if (channels === 2) {
    await sourceMonitor.selectOption("left");
    await expect(sourceMonitor).toHaveValue("left");
    await page.locator("audio").first().evaluate(async (audio: HTMLAudioElement) => { await audio.play(); });
    await expect.poll(() => page.locator("audio").first().evaluate((audio: HTMLAudioElement) => audio.currentTime)).toBeGreaterThan(0);
    await sourceMonitor.selectOption("right");
    await expect(sourceMonitor).toHaveValue("right");
    await sourceMonitor.selectOption("stereo");
    await page.locator("audio").first().evaluate((audio: HTMLAudioElement) => audio.pause());
    await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  } else await expect(sourceMonitor).toHaveCount(0);
  await expect(page.getByText("Repeated sentence", { exact: true })).toHaveCount(0);
  await page.getByLabel("Time window", { exact: true }).selectOption("all");
  const bounds = (await canvas.boundingBox())!;
  await page.mouse.move(bounds.x + bounds.width / 6, bounds.y + 90);
  await page.mouse.down(); await page.mouse.move(bounds.x + bounds.width / 4, bounds.y + 90, { steps: 8 }); await page.mouse.up();
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(10, 0);
  // Transcript-driven editing: drag across words to select what they cover.
  await page.locator(".tx-word").first().hover();
  await page.mouse.down();
  await page.locator(".tx-word").nth(5).hover();
  await page.mouse.up();
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(0, 2);
  expect(Number(await page.getByLabel("End (seconds)").inputValue())).toBeCloseTo(3.2, 2);
  // The words are printed verbatim: the pane adds no separator of its own.
  expect(await page.locator(".tx-seg").first().evaluate(line => [...line.querySelectorAll(".tx-word")].map(word => word.textContent).join("")))
    .toBe("Today we are talking about how to tell a better story.");
  await page.getByLabel("Start (seconds)").fill("10");
  await page.getByLabel("End (seconds)").fill("15");
  await page.getByRole("button", { name: "Protect selection from cuts", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("conflicts with protected audio");
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(0);
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(1);
  await expect(page.getByText("Draft backed up to project", { exact: true })).toBeVisible();
  expect(backedUpItems.filter(item => item.kind === "cut")).toHaveLength(1);
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("autopilot.editor.draft:editor-test:voice"))).not.toBeNull();
  page.once("dialog", dialog => dialog.accept());
  await page.reload();
  await expect(page.getByRole("button", { name: "Restore draft", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Restore draft", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(1);
  // Cross-session undo: the draft backup carried a bounded undo stack, and the
  // restored draft brings it back. The first Undo undoes the restore itself;
  // the stack behind it is what makes a second Undo possible at all, which it
  // would not be if only the items had come back.
  expect(backedUpHistory).not.toBeNull();
  expect(backedUpHistory!.past.length).toBeGreaterThan(0);
  expect(backedUpHistory!.past.length).toBeLessThanOrEqual(30);
  expect(backedUpHistory!.future.length).toBeLessThanOrEqual(10);
  // Two steps deep, on a page that has just been reloaded: one for the restore
  // itself, one from the session before the reload. Without the round trip the
  // restore would be the only thing left to undo.
  const actions = page.locator(".editor-actions");
  await expect(actions).toHaveAttribute("data-undo-depth", "2");
  const undoButton = page.getByRole("button", { name: "Undo", exact: true });
  await undoButton.click();
  await expect(page.locator(".editor-item")).toHaveCount(0);
  await expect(actions).toHaveAttribute("data-undo-depth", "1");
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(1);
  await expect(actions).toHaveAttribute("data-undo-depth", "2");
  page.once("dialog", dialog => dialog.dismiss());
  await page.getByRole("link", { name: /^Episodes/ }).click();
  await expect(page).toHaveURL(/\/editor$/);
  await expect(page.locator(".editor-item")).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(0);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  // A saved or generated cut stays in the plan and can be restored/re-enabled.
  await tab("Edits").click();
  const cutToggle = page.getByRole("checkbox", { name: /Cut audio \(uncheck to restore\)/ });
  await expect(cutToggle).toBeChecked();
  await cutToggle.uncheck();
  await expect(cutToggle).not.toBeChecked();
  await page.getByLabel("Start (seconds)").fill("11");
  await page.getByLabel("End (seconds)").fill("12");
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(3);
  await expect(page.locator('.editor-items input[type="checkbox"]:checked')).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(cutToggle).toBeChecked();
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(cutToggle).not.toBeChecked();
  await cutToggle.check();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(cutToggle).toBeChecked();
  await tab("Preview").click();
  await page.getByRole("button", { name: "Render edited preview", exact: true }).click();
  await expect(page.getByRole("link", { name: "Download edited WAV" })).toBeVisible();
  await page.locator(".editor-preview audio").evaluate(async (audio: HTMLAudioElement) => { await audio.play(); });
  await expect.poll(() => page.locator(".editor-preview audio").evaluate((audio: HTMLAudioElement) => audio.currentTime)).toBeGreaterThan(0);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator(".editor-status")).toContainText("Plan saved");
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("autopilot.editor.draft:editor-test:voice"))).toBeNull();
  // The crossfade curve is exported audio: changing it alone is an unsaved
  // change, is recoverable, and Save persists it.
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  await page.getByLabel("Crossfade curve", { exact: true }).selectOption("qsin");
  await expect(page.locator(".editor-status")).toContainText("Unsaved");
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeEnabled();
  await expect.poll(() => page.evaluate(() => {
    const raw = sessionStorage.getItem("autopilot.editor.draft:editor-test:voice");
    return raw ? JSON.parse(raw).render?.crossfade_curve : null;
  })).toBe("qsin");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByLabel("Crossfade curve", { exact: true })).toHaveValue("qsin");
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  const savesBeforeRestore = saves;
  await tab("Versions").click();
  await page.locator("summary").filter({ hasText: /^Saved versions$/ }).click();
  await page.getByRole("button", { name: "Load into draft", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(0);
  expect(saves).toBe(savesBeforeRestore);
  await expect(page.locator(".editor-status")).toContainText("Unsaved");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  await page.getByLabel("Version collection", { exact: true }).selectOption("drafts");
  await page.getByRole("button", { name: "Load into draft", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  expect(saves).toBe(savesBeforeRestore);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await page.getByLabel("Version collection", { exact: true }).selectOption("saved");
  await page.locator("summary").filter({ hasText: /^Saved versions$/ }).click();
  await tab("Queue").click();
  await page.screenshot({ path: testInfo.outputPath("editor-desktop.png"), fullPage: true });
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await tab("Preview").click();
  await expect(page.getByText("Preview is out of date.", { exact: false })).toBeVisible();
  await expect(page.getByRole("link", { name: "Download edited WAV" })).toHaveCount(0);
  revision = "external-change";
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("another session");
  await expect(page.locator(".editor-item")).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath("editor-conflict.png"), fullPage: true });
  page.once("dialog", dialog => dialog.accept());
  await page.reload();
  await expect(page.getByRole("button", { name: "Restore draft", exact: true })).toBeDisabled();
  await expect(page.getByText("The saved plan or source audio changed.", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Download draft JSON", exact: true })).toBeEnabled();
  await page.setViewportSize({ width: 390, height: 844 });
  await testInfo.attach("mobile-layout", { body: JSON.stringify(await page.evaluate(() => [...document.querySelectorAll("body *")].filter(el => el.getBoundingClientRect().right > window.innerWidth + 1).map(el => ({ tag: el.tagName, class: el.className, width: el.getBoundingClientRect().width, right: el.getBoundingClientRect().right, text: el.textContent?.slice(0, 80) }))), null, 2), contentType: "application/json" });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("editor-mobile.png"), fullPage: true });
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Discard draft", exact: true }).click();
  await expect(page.getByRole("button", { name: "Restore draft", exact: true })).toHaveCount(0);
  await page.evaluate(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith("autopilot.editor.draft:")) throw new DOMException("Quota exceeded", "QuotaExceededError");
      return original.call(this, key, value);
    };
  });
  await page.getByLabel("Start (seconds)").fill("20");
  await page.getByLabel("End (seconds)").fill("21");
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Draft recovery is unavailable");
  await expect(page.locator(".editor-item")).toHaveCount(2);
  await expect(page.getByRole("button", { name: "Retry draft backup" })).toBeEnabled();
  page.once("dialog", dialog => dialog.accept());
  await page.reload();
  await expect(page.locator(".editor-timeline")).toBeVisible();
  await page.evaluate(() => sessionStorage.setItem("autopilot.editor.draft:editor-test:voice", '{"version":99,"items":'));
  await page.reload();
  await expect(page.getByText("This backup cannot be read", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Restore draft", exact: true })).toBeDisabled();
  expect(await page.evaluate(() => sessionStorage.getItem("autopilot.editor.draft:editor-test:voice"))).toBe('{"version":99,"items":');
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download draft JSON" }).click();
  const download = await downloadPromise;
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream!) chunks.push(Buffer.from(chunk));
  expect(Buffer.concat(chunks).toString()).toBe('{"version":99,"items":');
  expect(browserErrors).toEqual([]);
});

test("autopilot queue tiers proposals and QC measures the source without saving", async ({ page }, testInfo) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  const revision = "r1";
  const keep = { id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true };
  const filler = { id: "filler-0001", kind: "filler", start: 12.31, end: 12.62, reason: "filler:um p=0.91", enabled: false };
  const aiCut = { id: "ai-0001", kind: "cut", start: 40, end: 42, reason: "Repeated sentence", enabled: false };
  let items: Array<Record<string, unknown>> = [keep, filler];
  let saves = 0;
  let runs = 0;
  let declined: string[] = [];
  const plan = () => ({ schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels: 1 }, profile: { name: "default" }, items });
  const episode = { id: "queue-test", title: "Tiered decisions", episode: 1, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null };
  const record = {
    schema: "podcast-autopilot.autopilot/v1", created: "2026-09-10T12:00:00+00:00", mode: "assist", source_sha256: "hash",
    policy: { mode: "assist", filler_min_probability: 0.85, repeat_min_similarity: 0.85, ai_max_cut_s: 20, ai_require_unanimous: true },
    decisions: [
      { item_id: "filler-0001", kind: "filler", start: 12.31, end: 12.62, reason: "filler:um p=0.91", confidence: 0.91, tier: "auto", rules: ["confidence 0.91 >= 0.85"], consensus: null, reviews: [] },
      { item_id: "ai-0001", kind: "cut", start: 40, end: 42, reason: "Repeated sentence", confidence: 0.5, tier: "review", rules: ["mode assist keeps AI cuts for human review"], consensus: "disputed", reviews: [{ provider: "claude", decision: "reject", reason: "Needed for context" }] },
    ],
    summary: { auto: 1, review: 1, rejected: 0, seconds_auto: 0.31, seconds_review: 2, removed_fraction: 0.005, limit_fraction: 0.25 },
  };
  // Joins are pure analysis on the server; the browser only has to show them.
  // Mocked here so the scenario never needs a real ffmpeg or a real render.
  let joinRequests = 0;
  let lastJoinRequest: { items?: Array<Record<string, unknown>> } | null = null;
  const previewJoin = {
    cut_id: "ai-0001", kind: "cut", requested: [40, 42], refined: [39.968, 42.018],
    gap_ms: 200, gap_source: "room_tone", crossfade_ms: 25, curve: "qsin", breath: "kept_right",
    rules: ["start snapped -32 ms to zero crossing", "gap 200 ms inserted from room tone"], score: null, flags: [],
  };
  const receiptJoins = [
    { ...previewJoin, cut_id: "filler-0001", kind: "filler", requested: [12.31, 12.62], refined: [12.3, 12.63], gap_ms: 90, gap_source: "natural", crossfade_ms: 5, curve: "tri", rules: [], score: 0.94, flags: [] },
    { ...previewJoin, score: 0.42, flags: ["level_jump"] },
  ];
  // The editorial pass runs a CLI on the server; the browser only has to show
  // what came back. Mocked here so the scenario needs no provider at all.
  let editorialRuns = 0;
  const editorialRun = {
    run_id: "ed-1",
    summary: "One long take: the hosts open with the news, then tell the launch story.",
    structure: [{ start: 0, end: 20, title: "Opening" }, { start: 20, end: 60, title: "The launch story" }],
    marks: [
      { kind: "keep", start: 20, end: 50, reason: "the strongest story; do not trim", severity: 3 },
      { kind: "flag", start: 45, end: 47, reason: "claims a 40% figure; verify", severity: 1 },
      { kind: "chapter", start: 20, end: 20, reason: "topic changes", title: "The launch story" },
    ],
    candidates: [],
    dropped: [{ mark: { kind: "tighten", start: 5, end: 9, reason: "long pause" }, reason: "no silence found inside the span" }],
    created: "2026-09-11T09:00:00+00:00",
  };
  const qcReport = {
    integrated_loudness_lufs: -16.4, true_peak_dbtp: -1.05, loudness_range_lu: 6.2, threshold_lufs: -26.5,
    peak_level_db: -1.2, rms_level_db: -19.8, clipped_samples: 0, dc_offset: 0.0001,
    silence_spans: [{ start: 41.5, end: 45.25, duration: 3.75 }],
    target_loudness_lufs: -16, max_true_peak_dbtp: -1, compliant: true, warnings: [], pcm: null,
    analyzed_audio: { variant: "source", filename: "voice.clean.wav", sha256: "abc123" },
  };
  // The loudness meter is a second ffmpeg pass on the server; mocked here so
  // the chart can be drawn without one. One window goes over the ceiling.
  let loudnessRequests = 0;
  const loudnessSeries = {
    points: Array.from({ length: 120 }, (_, index) => ({
      t: index * 0.5,
      m: -16 + Math.sin(index / 6) * 3,
      s: -16 + Math.sin(index / 9) * 2,
      i: -16.5,
      tp: index === 40 ? -0.4 : -3.2,
    })),
    integrated: -16.5, lra: 5.8, true_peak: -0.4, target_i: -16, target_tp: -1,
    dual_mono_compensated: false,
  };
  // A preview render answered asynchronously: the status bar has to show it
  // while it runs, wherever the human is on the page.
  const previewJob: { status: string } = { status: "running" };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 10000000000, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes") return route.fulfill({ json: [episode] });
    if (path === "/api/episodes/queue-test") return route.fulfill({ json: episode });
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", provider: "claude", profile_config_found: true, configured: true, executable_available: true, reasons: [] } });
    if (path.endsWith("/editor/editorial")) {
      if (route.request().method() === "POST") {
        editorialRuns++;
        expect(route.request().postDataJSON()).toEqual({ revision, profile: "default", style: "natural" });
        return route.fulfill({ json: editorialRun });
      }
      // Nothing has been analysed until the human asks for it.
      return editorialRuns > 0 ? route.fulfill({ json: editorialRun }) : route.fulfill({ status: 404, body: "not found" });
    }
    if (path.endsWith("/editor/autopilot/declined")) {
      const body = route.request().postDataJSON();
      if (body.revision !== revision) return route.fulfill({ status: 409, body: "The plan changed in another session." });
      declined = body.declined;
      return route.fulfill({ json: { ...record, declined } });
    }
    if (path.endsWith("/editor/autopilot")) {
      if (route.request().method() !== "POST") return route.fulfill({ status: 404, body: "not found" });
      runs++;
      expect(route.request().postDataJSON()).toEqual({ revision, profile: "default", run_ai: false });
      items = [keep, filler, aiCut];
      return route.fulfill({ json: { plan: plan(), revision, autopilot: { ...record, declined } } });
    }
    if (path.endsWith("/qc")) return route.fulfill({ json: qcReport });
    if (path.endsWith("/loudness")) {
      loudnessRequests++;
      expect(new URL(route.request().url()).searchParams.get("variant")).toBe("source");
      return route.fulfill({ json: loudnessSeries });
    }
    if (path.endsWith("/editor/preview")) {
      expect(route.request().headers()["prefer"]).toBe("respond-async");
      return route.fulfill({ status: 202, json: { job_id: "job-preview" } });
    }
    if (path.endsWith("/events")) {
      return route.fulfill({
        contentType: "text/event-stream",
        body: `retry: 60000

data: ${JSON.stringify({ seq: 1, event: "job_started" })}

data: ${JSON.stringify({ seq: 2, event: "progress", stage: "render", part: "voice", progress: 0.42 })}

`,
      });
    }
    if (path.endsWith("/cancel")) {
      previewJob.status = "cancelled";
      return route.fulfill({ json: { id: "job-preview", episode_id: "queue-test", status: "cancelled", error: null, kind: "render" } });
    }
    if (/\/api\/jobs\/[^/]+$/.test(path)) {
      return route.fulfill({ json: { id: "job-preview", episode_id: "queue-test", kind: "render", status: previewJob.status, error: null, result: null } });
    }
    if (path.endsWith("/editor/joins")) {
      joinRequests++;
      lastJoinRequest = route.request().postDataJSON();
      // The draft the strip previews is the one in the browser, not the saved plan.
      expect(route.request().postDataJSON().revision).toBe(revision);
      return route.fulfill({ json: { joins: [previewJoin] } });
    }
    if (path.endsWith("/editor/splice-preview")) return route.fulfill({ contentType: "audio/wav", body: wav(2) });
    if (path.endsWith("/joins")) return route.fulfill({ json: { joins: receiptJoins } });
    if (path.endsWith("/peaks")) {
      const query = new URL(route.request().url()).searchParams;
      return route.fulfill({ json: { start: Number(query.get("start")), end: Number(query.get("end")), peaks: Array.from({ length: 600 }, (_, i) => [-6000 - (i % 13) * 900, 5000 + (i % 19) * 850]), buckets: 600 } });
    }
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [{ id: 1, start: 0, end: 60, text: "One long take.", words: words([["One", 0, 12.4], [" long", 12.4, 20], [" take.", 20, 60]]) }] } });
    if (path.endsWith("/editor")) {
      if (route.request().method() === "PUT") saves++;
      return route.fulfill({ json: { plan: plan(), revision } });
    }
    if (path.includes("/media/")) {
      // Range support: without it the detail waveform never loads and the
      // screenshot below would only ever show the retry message.
      const bytes = wav(60), requestRange = /^bytes=(\d+)-(\d*)$/.exec(route.request().headers()["range"] ?? "");
      if (requestRange) {
        const start = Number(requestRange[1]), end = Math.min(bytes.length - 1, requestRange[2] ? Number(requestRange[2]) : bytes.length - 1);
        return route.fulfill({ status: 206, headers: { "Content-Range": `bytes ${start}-${end}/${bytes.length}` }, contentType: "audio/wav", body: bytes.subarray(start, end + 1) });
      }
      return route.fulfill({ contentType: "audio/wav", body: bytes });
    }
    return route.fulfill({ status: 404, body: "not found" });
  });
  await page.goto("/episodes/queue-test/editor");
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  const tab = (name: string) => page.getByRole("tab", { name: new RegExp(`^${name}$`, "i") });
  await expect(tab("Queue")).toHaveAttribute("aria-selected", "true");
  // A proposal with no autopilot record is queued for review with parsed confidence.
  await expect(page.locator('[data-tier="review"] .queue-row')).toHaveCount(1);
  await expect(page.locator('[data-item="filler-0001"]')).toContainText("0.91");
  // The transport is custom: no native player, one clock, a play button that plays.
  expect(await page.locator(".editor-transport audio").evaluate((audio: HTMLAudioElement) => audio.controls)).toBe(false);
  await expect(page.locator(".transport-clock")).toHaveText("00:00.0 / 01:00.0");
  await page.getByRole("button", { name: "Play", exact: true }).click();
  await expect.poll(() => page.locator("audio").first().evaluate((audio: HTMLAudioElement) => audio.paused)).toBe(false);
  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await expect.poll(() => page.locator("audio").first().evaluate((audio: HTMLAudioElement) => audio.paused)).toBe(true);
  await expect(page.getByText("Detailed waveform ·", { exact: false })).toBeVisible();
  // An empty tier group is not rendered at all.
  await expect(page.locator('[data-tier="rejected"]')).toHaveCount(0);
  // The run rewrites the plan on disk, so it always confirms first.
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Run autopilot", exact: true }).click();
  await expect(page.locator('[data-tier="auto"] .queue-row')).toHaveCount(1);
  await expect(page.locator('[data-tier="review"] .queue-row')).toHaveCount(1);
  await expect(page.getByText("Review disputed — listen before accepting", { exact: true })).toBeVisible();
  expect(runs).toBe(1);
  // The last export's join scores ride along the queue rows: a muted number
  // after the confidence gauge, an amber dot when that join was flagged.
  await expect(page.locator('[data-item="filler-0001"] .queue-join')).toHaveText("0.94");
  await expect(page.locator('[data-item="ai-0001"] .queue-join')).toHaveText("0.42");
  await expect(page.locator('[data-item="ai-0001"] .queue-conf [data-flags]')).toHaveAttribute("title", "Level jump across the join");
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(2);
  // Skip is a durable no: written to the project, and Accept all auto respects it.
  await page.locator('[data-item="filler-0001"]').getByRole("button", { name: "Skip", exact: true }).click();
  await expect(page.locator('[data-item="filler-0001"]')).toHaveCount(0);
  await expect.poll(() => declined).toEqual(["filler-0001"]);
  await expect(page.getByRole("button", { name: "Accept all auto", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Show skipped", exact: true }).click();
  await expect(page.locator('[data-item="filler-0001"]')).toContainText("Declined");
  await page.locator('[data-item="filler-0001"]').getByRole("button", { name: "Undecline", exact: true }).click();
  await expect.poll(() => declined).toEqual([]);
  await expect(page.getByRole("button", { name: "Accept all auto", exact: true })).toBeEnabled();
  // Accept all is not a weaker Accept: the row's Cut/Mute choice rides along,
  // so the accepted item carries its MUTE badge in the Edits list.
  await page.locator('[data-item="filler-0001"]').getByLabel("Removal mode").selectOption("mute");
  await page.getByRole("button", { name: "Accept all auto", exact: true }).click();
  await expect(page.locator('[data-item="filler-0001"]')).toContainText("Accepted");
  await expect(page.locator(".editor-items .editor-badge")).toHaveText("MUTE");
  await page.locator('[data-item="ai-0001"]').getByRole("button", { name: "Accept", exact: true }).click();
  await expect(page.locator('[data-item="ai-0001"]')).toContainText("Accepted");
  await expect(page.locator(".editor-status")).toContainText("Unsaved");
  expect(saves).toBe(0); // Accepting a tiered decision only changes the draft.
  await expect(page.locator('.editor-items input[type="checkbox"]:checked')).toHaveCount(2);

  // Per-row Revert: one row back to what the saved plan says about it --
  // enabled state and removal mode together -- as a single undoable step. The
  // other accepted row is untouched.
  await tab("Edits").click();
  const fillerRow = page.locator(".editor-items .editor-item").filter({ hasText: "filler:um p=0.91" });
  await expect(fillerRow.locator(".editor-badge")).toHaveText("MUTE");
  const revert = fillerRow.getByRole("button", { name: "Revert", exact: true });
  await expect(revert).toBeEnabled();
  await revert.click();
  await expect(fillerRow.locator(".editor-badge")).toHaveCount(0);
  await expect(fillerRow.getByRole("checkbox")).not.toBeChecked();
  // Nothing left to revert to, and the other row kept its acceptance.
  await expect(revert).toBeDisabled();
  await expect(page.locator('.editor-items input[type="checkbox"]:checked')).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(fillerRow.locator(".editor-badge")).toHaveText("MUTE");
  await expect(page.locator('.editor-items input[type="checkbox"]:checked')).toHaveCount(2);
  await tab("Queue").click();

  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator('.editor-items input[type="checkbox"]:checked')).toHaveCount(1);
  // The editorial pass: read what the AI makes of the episode before deciding
  // anything. It sends the transcript, so it always confirms first.
  await expect(page.getByText("No editorial pass for this part yet.", { exact: false })).toBeVisible();
  page.once("dialog", async dialog => {
    expect(dialog.message()).toContain("claude");
    expect(dialog.message()).toContain("transcript");
    await dialog.accept();
  });
  await page.getByRole("button", { name: "Analyze episode", exact: true }).click();
  await expect(page.locator(".editorial-summary")).toContainText("the hosts open with the news");
  expect(editorialRuns).toBe(1);
  await expect(page.locator('[data-group="structure"] .editorial-row')).toHaveCount(2);
  await expect(page.locator('[data-group="flag"] .editorial-text')).toHaveText("claims a 40% figure; verify");
  await expect(page.locator(".editorial-dropped summary")).toContainText("dropped by validation: 1");
  await expect(page.locator(".editorial-candidates")).toContainText("tiers below: 0");
  // A keep mark reaches the transcript as a faint green rule on its words.
  await expect(page.locator(".editor-transcript .tx-keep-open")).toHaveCount(1);
  await expect(page.locator(".editor-transcript .tx-structure").first()).toContainText("Opening");
  // Protect is a draft edit: one more item, still nothing saved to disk.
  const itemsBefore = await page.locator(".editor-items .editor-item").count();
  await page.locator('[data-group="keep"]').getByRole("button", { name: "Protect", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(itemsBefore + 1);
  await expect(page.locator(".editor-transcript .tx-protect").first()).toBeVisible();
  expect(saves).toBe(0);
  // "Split here" on a boundary the protection starts at is refused, and the
  // refusal has to arrive as a message: `addSplit` throws, and a throw computed
  // inside a state updater runs during render, where it escapes the handler's
  // catch and tears the editor down instead. The protected region starts at
  // exactly 20 s, which is the second structure boundary -- a split on the
  // first sample of removed or protected audio is inside it, as the audit reads
  // it.
  await page.locator('[data-group="structure"] .editorial-row').nth(1)
    .getByRole("button", { name: "Split here", exact: true }).click();
  await expect(page.locator(".editor-error")).toContainText("A split cannot sit inside protected audio");
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  expect(browserErrors).toEqual([]);
  // The dashboard is served over plain HTTP on the LAN, where there is no
  // navigator.clipboard at all: the chapter JSON must still reach the human.
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true }));
  await page.locator('[data-group="chapter"]').getByRole("button", { name: "Use as chapters", exact: true }).click();
  await expect(page.locator("textarea.editor-chapters-json")).toHaveValue(/"title": "The launch story"/);
  expect(saves).toBe(0);
  await page.screenshot({ path: testInfo.outputPath("queue-desktop.png"), fullPage: true });
  await tab("QC").click();
  await expect(page.getByRole("button", { name: "Check export", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Check source", exact: true }).click();
  await expect(page.getByText("Meets the loudness and true peak targets", { exact: true })).toBeVisible();
  await expect(page.locator('[data-metric="loudness"]')).toContainText("-16.4");
  await expect(page.locator('[data-metric="truePeak"]')).toContainText("Within target");
  await page.locator(".qc-span").first().click();
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(41.5, 2);
  // Joins from the last export: the flagged, low-scoring one is listed first.
  const joinRows = page.locator(".qc-joins-list li");
  await expect(joinRows).toHaveCount(2);
  await expect(joinRows.first()).toHaveAttribute("data-join", "ai-0001");
  await expect(joinRows.first()).toContainText("0.42");
  await expect(joinRows.first().locator("[data-flags]")).toHaveAttribute("title", "Level jump across the join");
  await expect(joinRows.nth(1)).toContainText("0.94");
  // Clicking a join selects its cut, which opens the strip: what the splice
  // engine will do to this join, with the rules behind it in the title.
  await joinRows.first().locator(".qc-span").click();
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(40, 2);
  await expect(page.locator(".join-line")).toHaveText("Join: -32 ms / +18 ms · gap 200 ms (room tone) · xfade 25 ms qsin");
  await expect(page.locator(".join-line")).toHaveAttribute("title", /start snapped -32 ms to zero crossing/);
  await expect(page.getByLabel("Crossfade (ms)")).toHaveValue("25");
  // An override is plan data: it lands on the item and the next preview sends it.
  await page.getByLabel("Gap (ms)").fill("320");
  await expect.poll(() => lastJoinRequest?.items?.find(item => item.id === "ai-0001")?.splice).toEqual({ gap_ms: 320 });
  expect(joinRequests).toBeGreaterThan(1);

  // Loudness over time is a second measurement pass: nothing ran until now.
  expect(loudnessRequests).toBe(0);
  const loudnessChart = page.getByRole("img", { name: /Short-term and momentary loudness/ });
  await expect(loudnessChart).toHaveCount(0);
  await page.getByRole("button", { name: "Measure loudness", exact: true }).click();
  await expect(loudnessChart).toBeVisible();
  expect(loudnessRequests).toBe(1);
  const stats = page.locator(".qc-loudness-stats");
  await expect(stats.locator('[data-stat="integrated"] .mono')).toHaveText("-16.5");
  await expect(stats.locator('[data-stat="lra"] .mono')).toHaveText("5.8");
  await expect(stats.locator('[data-stat="truePeak"] .mono')).toHaveText("-0.4");
  await expect(stats.locator('[data-stat="delta"] .mono')).toHaveText("-0.5");
  // One window went over the -1 dBTP ceiling, and it is marked as one tick.
  await expect(stats).toHaveAttribute("data-overshoots", "1");
  await expect(page.locator(".qc-loudness-overshoots")).toContainText("Windows over the -1.0 dBTP ceiling: 1");
  // The chart is sized by the column it sits in, not by a fixed width.
  expect(await loudnessChart.evaluate((canvas: HTMLCanvasElement) => canvas.width)).toBeGreaterThan(0);
  await page.screenshot({ path: testInfo.outputPath("queue-loudness.png"), fullPage: true });

  // An async preview keeps its line in the status bar while it runs, with the
  // part it is rendering and the Stop that ends it.
  const renderRow = page.locator('[data-testid="status-bar-render"]');
  await expect(renderRow).toHaveCount(0);
  await tab("Preview").click();
  await page.getByRole("button", { name: "Render edited preview", exact: true }).click();
  await expect(renderRow).toContainText("Rendering voice 42%");
  // The status bar's Stop is the editor's Cancel: one job, ended once.
  await renderRow.getByRole("button", { name: "Stop render", exact: true }).click();
  await expect(page.getByText("Render cancelled. Nothing was written.", { exact: true })).toBeVisible();
  await expect(renderRow).toHaveCount(0);
  expect(previewJob.status).toBe("cancelled");
  expect(saves).toBe(0);
  await tab("QC").click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("queue-mobile.png"), fullPage: true });
  expect(browserErrors).toEqual([]);
});

for (const mode of ["stereo", "left", "right"]) test(`channel monitor ${mode} renders the correct channels`, async ({ page }) => {
  // Execute the actual production routing function in Chromium's audio engine.
  // No test-only routing copy or production global is introduced.
  const source = readFileSync("src/editor/channelMonitor.ts", "utf8").replace(/\bexport /g, "");
  const javascript = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None } }).outputText;
  const rendered = await page.evaluate(async ({ javascript, mode }) => {
    const factory = new Function(`${javascript}; return createMonitorRouting;`)();
    const context = new OfflineAudioContext(2, 256, 48000);
    const buffer = context.createBuffer(2, 256, 48000);
    buffer.getChannelData(0).fill(0.25);
    buffer.getChannelData(1).fill(-0.5);
    const source = context.createBufferSource();
    source.buffer = buffer;
    factory(context, source).setMode(mode, true);
    source.start();
    const output = await context.startRendering();
    return [Array.from(output.getChannelData(0)), Array.from(output.getChannelData(1))];
  }, { javascript, mode });
  expect(rendered[0]).toEqual(Array(256).fill(mode === "right" ? -0.5 : 0.25));
  expect(rendered[1]).toEqual(Array(256).fill(mode === "left" ? 0.25 : -0.5));
});

test("the transcript, the window and the marks all follow the same timeline", async ({ page }) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  // A leading silence cut overlaps the whole first word (Whisper starts it
  // 0.3 s early); the manual cut covers 60% of one word and none of its
  // neighbours.
  const items = [
    { id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true },
    { id: "pause-0001", kind: "cut", start: 0.3, end: 1.6, reason: "pause 1.30s -> 0.30s", enabled: true },
    { id: "cut-0001", kind: "cut", start: 30, end: 30.6, reason: "manual", enabled: true },
  ];
  const chinese = "大家好,今天我們聊業績。";
  const plan = () => ({ schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels: 1 }, profile: { name: "default" }, items });
  const episode = { id: "sync-test", title: "Words on the timeline", episode: 1, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 10000000000, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes") return route.fulfill({ json: [episode] });
    if (path === "/api/episodes/sync-test") return route.fulfill({ json: episode });
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", profile_config_found: true, configured: true, executable_available: true, reasons: [] } });
    if (path.endsWith("/peaks")) {
      const query = new URL(route.request().url()).searchParams;
      return route.fulfill({ json: { start: Number(query.get("start")), end: Number(query.get("end")), peaks: Array.from({ length: 600 }, (_, i) => [-6000 - (i % 13) * 900, 5000 + (i % 19) * 850]), buckets: 600 } });
    }
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [
      { id: 1, start: 1.23, end: 3.3, text: chinese, words: words([
        [chinese.slice(0, 2), 1.23, 1.5], [chinese.slice(2, 3), 1.5, 1.79], [",", 1.79, 1.9], [chinese.slice(4, 6), 1.9, 2.2],
        [chinese.slice(6, 8), 2.2, 2.5], [chinese.slice(8, 9), 2.5, 2.7], [chinese.slice(9, 11), 2.7, 3.1], [chinese.slice(11), 3.1, 3.3],
      ]) },
      { id: 2, start: 29, end: 31.8, text: "The best part starts here.", words: words([["The", 29, 29.5], [" best", 29.5, 30], [" part", 30, 31], [" starts", 31, 31.4], [" here.", 31.4, 31.8]]) },
      { id: 3, start: 39.5, end: 45, text: "One more thing before we finish.", words: words([["One", 39.5, 40], [" more", 40, 40.6], [" thing", 40.6, 41], [" before", 41, 41.5], [" we", 41.5, 42], [" finish.", 42, 45]]) },
    ] } });
    if (path.endsWith("/editor")) return route.fulfill({ json: { plan: plan(), revision: "r1" } });
    if (path.includes("/media/")) {
      const bytes = wav(60), requestRange = /^bytes=(\d+)-(\d*)$/.exec(route.request().headers()["range"] ?? "");
      if (requestRange) {
        const start = Number(requestRange[1]), end = Math.min(bytes.length - 1, requestRange[2] ? Number(requestRange[2]) : bytes.length - 1);
        return route.fulfill({ status: 206, headers: { "Content-Range": `bytes ${start}-${end}/${bytes.length}` }, contentType: "audio/wav", body: bytes.subarray(start, end + 1) });
      }
      return route.fulfill({ contentType: "audio/wav", body: bytes });
    }
    return route.fulfill({ status: 404, body: "not found" });
  });
  await page.goto("/episodes/sync-test/editor");
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  const position = page.getByLabel("Timeline position", { exact: true });
  const lines = page.locator(".tx-seg");

  // Chinese keeps no separators and English keeps its own: the pane adds none.
  await expect(lines.first().locator(".tx-word")).toHaveCount(8);
  expect(await lines.first().evaluate(line => [...line.querySelectorAll(".tx-word")].map(word => word.textContent).join(""))).toBe(chinese);
  expect(await lines.nth(1).evaluate(line => [...line.querySelectorAll(".tx-word")].map(word => word.textContent).join(""))).toBe("The best part starts here.");

  // The pause cut removes silence, not the word it overlaps; only the word the
  // manual cut mostly covers is struck through.
  await expect(lines.first().locator(".tx-cut")).toHaveCount(0);
  await expect(page.locator(".tx-cut")).toHaveCount(1);
  await expect(page.locator(".tx-cut")).toHaveText("part");

  // Clicking a word far outside the 10 s window brings the window to it.
  await expect(position).toHaveValue("0");
  const source = page.locator(".editor-transport audio");
  await expect.poll(() => source.evaluate((audio: HTMLAudioElement) => audio.readyState)).toBeGreaterThan(0);

  // Search navigates, it does not filter: the whole transcript stays on screen
  // and the counter walks the hits. "th" occurs twice, in "The" (29 s) and in
  // "thing" (40.6 s), and each jump takes the window and the selection with it.
  const box = page.locator(".editor-transcript-pane .tx-head input");
  const counter = page.locator(".tx-count");
  await box.fill("th");
  await expect(counter).toHaveText("1 / 2");
  await expect(lines).toHaveCount(3);
  await expect(page.locator(".tx-hit")).toHaveCount(2);
  await expect(page.locator(".tx-hit-current")).toHaveText("The");
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(29, 2);
  await page.getByRole("button", { name: "Next match", exact: true }).click();
  await expect(counter).toHaveText("2 / 2");
  await expect(page.locator(".tx-hit-current")).toHaveText("thing");
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(40.6, 2);
  expect(Number(await position.inputValue())).toBeCloseTo(35.6, 2);
  await box.press("Escape");
  await expect(counter).toHaveText("0 / 0");
  await expect(page.locator(".tx-hit")).toHaveCount(0);
  // Back to the top of the timeline, so the click below still starts far
  // outside the window it has to move.
  await lines.first().locator(".tx-word").first().click();
  await expect(position).toHaveValue("0");

  await lines.nth(2).locator(".tx-word").nth(1).click();
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(40, 2);
  await expect(position).toHaveValue("35");
  await expect.poll(() => source.evaluate((audio: HTMLAudioElement) => audio.currentTime)).toBeGreaterThan(39);

  // Playing past the end of a 2 s window turns the page.
  await page.getByLabel("Time window", { exact: true }).selectOption("2");
  await expect(position).toHaveValue("39");
  await page.getByRole("button", { name: "Play", exact: true }).click();
  await expect.poll(() => page.getByLabel("Timeline position", { exact: true }).inputValue().then(Number), { timeout: 15000 }).toBeGreaterThan(40);
  await page.getByRole("button", { name: "Pause", exact: true }).click();
  expect(browserErrors).toEqual([]);
});

test("preview and export render as cancellable jobs, and the cut list downloads", async ({ page }) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  let revision = "r1";
  let items = [{ id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true }];
  let previewCalls = 0;
  // Job state the test drives: the browser learns the new status from the SSE
  // stream or, as here, from the next poll of GET /jobs/{id}.
  const jobs: Record<string, { status: string; result?: unknown; error?: string }> = {
    "job-1": { status: "running" },
    "job-2": { status: "running", result: { mode: "preview", part: "voice", path: "out/job-2.wav", url: "/api/media/jobs-test/parts/voice/previews/job-2.wav", duration_s: 58, joins_flagged: 0 } },
    "job-export": { status: "running", result: { mode: "export", part: "voice", path: "out/voice.edited.wav", url: "/api/media/jobs-test/parts/voice/voice.edited.wav", duration_s: 58, joins_flagged: 2 } },
  };
  const plan = () => ({ schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels: 1 }, profile: { name: "default" }, items });
  const episode = { id: "jobs-test", title: "Rendering without waiting", episode: 1, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null };
  // Counted, not just answered: the export-completion effect invalidates this
  // query, so the count says whether that effect ran a second time.
  let episodeCalls = 0;
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 10000000000, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes") return route.fulfill({ json: [episode] });
    if (path === "/api/episodes/jobs-test") { episodeCalls += 1; return route.fulfill({ json: episode }); }
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", profile_config_found: true, configured: true, executable_available: true, reasons: [] } });
    if (path.endsWith("/peaks")) return route.fulfill({ json: { peaks: Array.from({ length: 600 }, (_, i) => [-6000 - (i % 13) * 900, 5000 + (i % 19) * 850]), buckets: 600 } });
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [{ id: 1, start: 0, end: 60, text: "A part that takes an hour to render." }] } });
    // The event stream: one progress report, then a long retry so the mock is
    // not reconnected while the test reads the bar.
    if (path.endsWith("/events")) {
      const jobId = path.split("/")[3];
      return route.fulfill({
        contentType: "text/event-stream",
        body: `retry: 60000\n\ndata: ${JSON.stringify({ seq: 1, event: "job_started" })}\n\ndata: ${JSON.stringify({ seq: 2, event: "progress", stage: "render", part: "voice", progress: 0.42, job: jobId })}\n\n`,
      });
    }
    if (path.endsWith("/cancel")) {
      const jobId = path.split("/")[3];
      jobs[jobId].status = "cancelled";
      return route.fulfill({ json: { id: jobId, episode_id: "jobs-test", status: "cancelled", error: null, kind: "render" } });
    }
    if (/\/api\/jobs\/[^/]+$/.test(path)) {
      const jobId = path.split("/")[3];
      const job = jobs[jobId];
      return route.fulfill({ json: { id: jobId, episode_id: "jobs-test", kind: "render", status: job.status, error: job.error ?? null, result: job.status === "done" ? job.result : null } });
    }
    if (path.endsWith("/editor/preview")) {
      previewCalls += 1;
      expect(route.request().headers()["prefer"]).toBe("respond-async");
      return route.fulfill({ status: 202, json: { job_id: previewCalls === 1 ? "job-1" : "job-2" } });
    }
    if (path.endsWith("/editor/export")) {
      expect(route.request().postDataJSON().revision).toBe(revision);
      return route.fulfill({ status: 202, json: { job_id: "job-export" } });
    }
    if (path.endsWith("/editor/draft-backups")) return route.fulfill({ json: { revision: "b".repeat(64) } });
    if (path.endsWith("/editor")) {
      if (route.request().method() === "PUT") { items = route.request().postDataJSON().items; revision += "x"; }
      return route.fulfill({ json: { plan: plan(), revision } });
    }
    if (path.includes("/media/")) return route.fulfill({ contentType: "audio/wav", body: wav(3) });
    return route.fulfill({ status: 404, body: "not found" });
  });
  await page.goto("/episodes/jobs-test/editor");
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  await page.getByRole("tab", { name: /^Preview$/i }).click();

  // A render is a job now: progress while it runs, and a Cancel that ends it
  // without writing anything.
  await page.getByRole("button", { name: "Render edited preview", exact: true }).click();
  const bar = page.getByRole("progressbar", { name: "Render progress" });
  await expect(bar).toBeVisible();
  await expect(bar).toHaveAttribute("aria-valuenow", "42");
  await expect(page.locator(".render-job")).toContainText("Preview render");
  await page.getByRole("button", { name: "Cancel render", exact: true }).click();
  await expect(page.getByText("Render cancelled. Nothing was written.", { exact: true })).toBeVisible();
  await expect(bar).toHaveCount(0);
  expect(jobs["job-1"].status).toBe("cancelled");

  // The second render finishes: the player is pointed at the job's own media
  // URL, with no blob in the browser.
  await page.getByRole("button", { name: "Render edited preview", exact: true }).click();
  await expect(bar).toBeVisible();
  jobs["job-2"].status = "done";
  await expect(page.locator(".editor-preview audio")).toHaveAttribute("src", "/api/media/jobs-test/parts/voice/previews/job-2.wav");
  await expect(page.getByRole("link", { name: "Download edited WAV" })).toBeVisible();
  await expect(bar).toHaveCount(0);

  // Export renders the saved plan, so an unsaved draft has nothing to export.
  const exportButton = page.getByRole("button", { name: "Export part", exact: true });
  await expect(exportButton).toBeEnabled();
  await page.getByLabel("Start (seconds)").fill("10");
  await page.getByLabel("End (seconds)").fill("15");
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  await expect(exportButton).toBeDisabled();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(exportButton).toBeEnabled();
  await exportButton.click();
  await expect(bar).toBeVisible();
  await expect(page.locator(".render-job")).toContainText("Export render");
  jobs["job-export"].status = "done";
  await expect(page.getByText(/^Export finished at .* 2 joins flagged$/)).toBeVisible();

  // Switching the UI language re-renders the line; it does not re-run the
  // export. The reported instant survives the round trip and nothing refetches.
  const exportLine = page.locator(".editor-preview p.mono");
  const reported = await exportLine.textContent();
  const callsAfterExport = episodeCalls;
  await page.locator("#language-select").selectOption("zh-TW");
  await expect(exportLine).toContainText("標記接點 2 處");
  await page.locator("#language-select").selectOption("en");
  await expect(exportLine).toHaveText(reported!);
  expect(episodeCalls).toBe(callsAfterExport);

  // The cut list is a plain download from the API, in both formats.
  const jsonList = page.getByRole("link", { name: "Download cut list (JSON)" });
  await expect(jsonList).toHaveAttribute("href", "/api/episodes/jobs-test/parts/voice/cutlist?format=json");
  await expect(jsonList).toHaveAttribute("download", "voice.cutlist.json");
  await expect(page.getByRole("link", { name: "Download cut list (EDL)" })).toHaveAttribute("href", "/api/episodes/jobs-test/parts/voice/cutlist?format=edl");
  expect(browserErrors).toEqual([]);
});

test("a larger cut absorbs the enabled cuts inside it, and one undo brings them back", async ({ page }) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  // A real part is full of small pause cuts; a 10 s removal has to supersede
  // them rather than be refused by them.
  const items = [
    { id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true },
    { id: "pause-1", kind: "cut", start: 12, end: 12.4, reason: "pause 0.40s", enabled: true },
    { id: "pause-2", kind: "cut", start: 18, end: 18.6, reason: "pause 0.60s", enabled: true },
  ];
  const episode = { id: "absorb-test", title: "One long tangent", episode: 4, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 1e10, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes/absorb-test") return route.fulfill({ json: episode });
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", profile_config_found: false, configured: false, executable_available: false, reasons: [] } });
    if (path.endsWith("/peaks")) return route.fulfill({ json: { peaks: Array.from({ length: 60 }, () => [-3000, 3000]), buckets: 60 } });
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [] } });
    if (path.endsWith("/editor/draft-backups")) return route.fulfill({ json: { revision: "b".repeat(64) } });
    if (path.endsWith("/editor")) return route.fulfill({ json: { plan: { schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels: 1 }, profile: { name: "default" }, items }, revision: "r1" } });
    if (path.includes("/media/")) return route.fulfill({ contentType: "audio/wav", body: wav(60) });
    return route.fulfill({ status: 404, body: "not found" });
  });
  await page.goto("/episodes/absorb-test/editor");
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  const tab = (name: string) => page.getByRole("tab", { name: new RegExp(`^${name}$`, "i") });
  await tab("Edits").click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(2);
  await page.getByLabel("Start (seconds)").fill("10");
  await page.getByLabel("End (seconds)").fill("20");
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  // Both pause cuts are gone into the one removal, and the status says so.
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  await expect(page.locator(".editor-notice")).toContainText("Cut absorbs 2 smaller cuts");
  await expect(page.locator(".editor-items .editor-item .mono").first()).toContainText("10.0");
  // One step back, not three: the absorbed cuts return with the removal.
  await expect(page.locator(".editor-actions")).toHaveAttribute("data-undo-depth", "1");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(2);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.locator(".editor-items .editor-item")).toHaveCount(1);
  expect(browserErrors).toEqual([]);
});

test("a split makes a second episode, is undoable, saves with the plan and reaches the deliverables", async ({ page }) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  let revision = "r1";
  let saved: { splits?: Array<{ at: number; episode: number; title: string }> } = {};
  const items = [{ id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true }];
  const episode = { id: "split-test", title: "Two shows in one sitting", episode: 9, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null, report_available: false, assembly: {} };
  const deliverables = {
    final_mp3: "/api/media/split-test/ep09/ep09.mp3", chapters_json: null, receipt: null, parts: [],
    episodes: [
      { episode: 9, title: "Two shows in one sitting", mp3: "/api/media/split-test/ep09/ep09.mp3", receipt: "/api/media/split-test/ep09/receipt.json", chapters_json: null, duration: 30 },
      { episode: 10, title: "The second half", mp3: "/api/media/split-test/ep10/ep10.mp3", receipt: "/api/media/split-test/ep10/receipt.json", chapters_json: null, duration: 30 },
    ],
  };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 1e10, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes/split-test") return route.fulfill({ json: episode });
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", profile_config_found: false, configured: false, executable_available: false, reasons: [] } });
    if (path.endsWith("/peaks")) return route.fulfill({ json: { peaks: Array.from({ length: 60 }, () => [-3000, 3000]), buckets: 60 } });
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [] } });
    if (path.endsWith("/deliverables")) return route.fulfill({ json: deliverables });
    if (path.endsWith("/report")) return route.fulfill({ body: "" });
    if (path.endsWith("/editor/draft-backups")) return route.fulfill({ json: { revision: "b".repeat(64) } });
    if (path.endsWith("/editor")) {
      if (route.request().method() === "PUT") { saved = route.request().postDataJSON(); revision += "x"; }
      return route.fulfill({ json: { plan: { schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels: 1 }, profile: { name: "default" }, items, splits: saved.splits ?? [] }, revision } });
    }
    // Range support, so the player can seek: a playhead that snaps back to 0
    // on the first timeupdate would put the split at the wrong second.
    if (path.includes("/media/")) {
      const bytes = wav(60), requested = /^bytes=(\d+)-(\d*)$/.exec(route.request().headers()["range"] ?? "");
      if (requested) {
        const from = Number(requested[1]), to = Math.min(bytes.length - 1, requested[2] ? Number(requested[2]) : bytes.length - 1);
        return route.fulfill({ status: 206, headers: { "Content-Range": `bytes ${from}-${to}/${bytes.length}` }, contentType: "audio/wav", body: bytes.subarray(from, to + 1) });
      }
      return route.fulfill({ contentType: "audio/wav", body: bytes });
    }
    return route.fulfill({ status: 404, body: "not found" });
  });
  await page.goto("/episodes/split-test/editor");
  await expect(page.getByRole("heading", { name: "Audio Editor", exact: true })).toBeVisible();
  const tab = (name: string) => page.getByRole("tab", { name: new RegExp(`^${name}$`, "i") });
  await tab("Episodes").click();
  // One recording, one episode, until a split says otherwise.
  await expect(page.locator(".episode-row")).toHaveCount(1);
  // The playhead is a controlled range: React reads the input event, so the
  // value goes through the native setter the way a real drag does.
  await page.getByLabel("Playhead position", { exact: true }).evaluate((element: HTMLInputElement) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(element, "30");
    element.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await expect(page.locator(".transport-clock")).toContainText("0:30.0");
  await page.getByRole("button", { name: "Add split at playhead", exact: true }).click();
  await expect(page.locator(".episode-row")).toHaveCount(2);
  // The manifest owns the first episode; the split takes the next number and
  // an empty title to fill in here.
  const second = page.locator(".episode-row").nth(1);
  await expect(second.getByLabel("Episode number", { exact: true })).toHaveValue("10");
  await expect(second.locator(".editor-range")).toHaveText("00:30.0 / 01:00.0");
  await second.getByLabel("Episode title", { exact: true }).fill("The second half");
  await second.getByLabel("Episode title", { exact: true }).blur();
  // A split is exactly as undoable as a cut, and the title is its own step.
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(second.getByLabel("Episode number", { exact: true })).toHaveValue("10");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".episode-row")).toHaveCount(1);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.locator(".episode-row")).toHaveCount(2);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.locator(".editor-status")).toContainText("Unsaved");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator(".editor-status")).toContainText("Plan saved");
  expect(saved.splits?.map(split => [split.at, split.episode, split.title])).toEqual([[30, 10, "The second half"]]);
  // What the split produces, once the pipeline has run: one row per episode.
  await page.goto("/episodes/split-test/deliverables");
  await expect(page.locator("tr[data-episode]")).toHaveCount(2);
  await expect(page.locator('tr[data-episode="10"]')).toContainText("The second half");
  await expect(page.locator('tr[data-episode="10"] a').first()).toHaveAttribute("href", "/api/media/split-test/ep10/ep10.mp3");
  expect(browserErrors).toEqual([]);
});
