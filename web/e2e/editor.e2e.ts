import { test, expect } from "@playwright/test";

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

for (const channels of [1, 2]) test(`editor ${channels}ch selects, cuts, undoes, previews, saves and protects stale drafts`, async ({ page }, testInfo) => {
  const browserErrors: string[] = [];
  page.on("pageerror", error => browserErrors.push(error.message));
  await page.addInitScript(() => { localStorage.setItem("autopilot.locale", "en"); localStorage.setItem("autopilot.tour.status", "dismissed"); });
  let revision = "r1";
  let saves = 0;
  let items = [{ id: "keep", kind: "keep", start: 0, end: 60, reason: "identity", enabled: true }];
  const plan = () => ({ schema: "podcast-autopilot.edit-plan/v1", created: "now", source: { path: "voice.wav", sha256: "hash", duration: 60, sr: 16000, channels: 1 }, profile: { name: "default" }, items });
  const episode = { id: "editor-test", title: "The conversation worth keeping", episode: 1, parts: ["voice.wav"], parts_detail: [{ stem: "voice" }], status: "done", reapply_command: null };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/health")) return route.fulfill({ json: { ffmpeg_ok: true, whisper_models: {}, free_disk_bytes: 10000000000, lan_ip: "127.0.0.1" } });
    if (path === "/api/episodes") return route.fulfill({ json: [episode] });
    if (path === "/api/episodes/editor-test") return route.fulfill({ json: episode });
    if (path === "/api/ai-suggest/status") return route.fulfill({ json: { profile: "default", profile_config_found: true, configured: true, executable_available: true, reasons: [] } });
    if (path.endsWith("/plan/ai-suggest")) return route.fulfill({ json: { ok: true, suggestions: [{ start: 40, end: 42, reason: "Repeated sentence", valid: true, errors: [] }] } });
    if (path.endsWith("/peaks")) {
      const query = new URL(route.request().url()).searchParams;
      return route.fulfill({ json: { start: Number(query.get("start")), end: Number(query.get("end")), peaks: Array.from({ length: 600 }, (_, i) => [-6000 - (i % 13) * 900, 5000 + (i % 19) * 850]), buckets: 600 } });
    }
    if (path.endsWith("/transcript")) return route.fulfill({ json: { segments: [{ id: 1, start: 0, end: 10, text: "Today we are talking about how to tell a better story.", words: [] }, { id: 2, start: 10, end: 15, text: "Let me start that again.", words: [] }, { id: 3, start: 15, end: 60, text: "The best conversations leave room to think.", words: [] }] } });
    if (path.endsWith("/editor/preview")) return route.fulfill({ contentType: "audio/wav", body: wav(3) });
    if (path.endsWith("/editor")) {
      if (route.request().method() === "PUT") {
        saves++;
        const draft = route.request().postDataJSON();
        if (draft.revision !== revision) return route.fulfill({ status: 409, json: { detail: "The plan changed in another session. Reload before saving." } });
        items = draft.items; revision += "x";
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
  await page.getByRole("button", { name: "✨ AI suggest cuts", exact: true }).click();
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
  await expect(page.getByText("Repeated sentence", { exact: true })).toHaveCount(0);
  await page.getByLabel("Time window", { exact: true }).selectOption("all");
  const bounds = (await canvas.boundingBox())!;
  await page.mouse.move(bounds.x + bounds.width / 6, bounds.y + 90);
  await page.mouse.down(); await page.mouse.move(bounds.x + bounds.width / 4, bounds.y + 90, { steps: 8 }); await page.mouse.up();
  expect(Number(await page.getByLabel("Start (seconds)").inputValue())).toBeCloseTo(10, 0);
  await page.getByLabel("Start (seconds)").fill("10");
  await page.getByLabel("End (seconds)").fill("15");
  await page.getByRole("button", { name: "Cut selection", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(1);
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("autopilot.editor.draft:editor-test:voice"))).not.toBeNull();
  page.once("dialog", dialog => dialog.accept());
  await page.reload();
  await expect(page.getByRole("button", { name: "Restore draft", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Restore draft", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(1);
  page.once("dialog", dialog => dialog.dismiss());
  await page.getByRole("link", { name: /^Episodes/ }).click();
  await expect(page).toHaveURL(/\/editor$/);
  await expect(page.locator(".editor-item")).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".editor-item")).toHaveCount(0);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await page.getByRole("button", { name: "Render edited preview", exact: true }).click();
  await expect(page.getByRole("link", { name: "Download edited WAV" })).toBeVisible();
  await page.locator(".editor-preview audio").evaluate(async (audio: HTMLAudioElement) => { await audio.play(); });
  await expect.poll(() => page.locator(".editor-preview audio").evaluate((audio: HTMLAudioElement) => audio.currentTime)).toBeGreaterThan(0);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.locator(".editor-status")).toContainText("Plan saved");
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem("autopilot.editor.draft:editor-test:voice"))).toBeNull();
  await page.screenshot({ path: testInfo.outputPath("editor-desktop.png"), fullPage: true });
  await page.getByRole("button", { name: "Undo", exact: true }).click();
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
