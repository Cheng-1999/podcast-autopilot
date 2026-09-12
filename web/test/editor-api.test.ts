import { afterEach, describe, expect, it, vi } from "vitest";
import { backupProjectDraft } from "../src/editor/api";
import { STORED_PAST_LIMIT, type History } from "../src/editor/draft";
import type { PlanItem } from "../src/api/types";

function respond(body: unknown, status = 200): Response {
  return new Response(typeof body === "string" ? body : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const items: PlanItem[] = [{ id: "cut-1", kind: "cut", start: 1, end: 2, reason: "filler", enabled: true }];

function historyOf(depth: number): History {
  return {
    past: Array.from({ length: depth }, (_, index) => [{ ...items[0], id: `past-${index}` }]),
    present: items,
    future: [[{ ...items[0], id: "future-0" }]],
  };
}

function bodies(mock: { mock: { calls: unknown[][] } }): Array<Record<string, unknown>> {
  return mock.mock.calls.map(call => JSON.parse((call[1] as RequestInit).body as string));
}

afterEach(() => { vi.restoreAllMocks(); });

describe("backupProjectDraft", () => {
  it("sends the bounded undo stack beside the items", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(respond({ ok: true }));
    await expect(backupProjectDraft("ep 1", "part/1", "rev1", items, { crossfade_curve: "tri" }, historyOf(STORED_PAST_LIMIT + 1))).resolves.toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/episodes/ep%201/parts/part%2F1/editor/draft-backups");
    expect(init.method).toBe("PUT");
    const body = bodies(fetchMock)[0] as { history: { past: unknown[]; future: unknown[] }; items: unknown[]; render: unknown };
    expect(body.history.past).toHaveLength(STORED_PAST_LIMIT);
    expect(body.items).toHaveLength(1);
    expect(body.render).toEqual({ crossfade_curve: "tri" });
  });

  // Finding 1: before this, a plan big enough that the stack blew the server's
  // 4 MB cap lost the whole backup -- crash recovery that worked before D3.
  it("retries without the history when the stack pushes the body over the server cap", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(respond({ detail: "Draft exceeds the 4 MB backup limit" }, 413))
      .mockResolvedValueOnce(respond({ ok: true }));
    await expect(backupProjectDraft("ep1", "part1", "rev1", items, undefined, historyOf(4))).resolves.toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [first, second] = bodies(fetchMock);
    expect(first).toHaveProperty("history");
    expect(second).not.toHaveProperty("history");
    expect(second).toEqual({ revision: "rev1", items });
  });

  it("still fails when the items alone are over the cap", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(respond({ detail: "Draft exceeds the 4 MB backup limit" }, 413));
    await expect(backupProjectDraft("ep1", "part1", "rev1", items, undefined, historyOf(4)))
      .rejects.toThrow("Draft exceeds the 4 MB backup limit");
  });

  it("sends one request and reports no stored stack when there is none", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(respond({ ok: true }));
    await expect(backupProjectDraft("ep1", "part1", "rev1", items)).resolves.toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(bodies(fetchMock)[0]).not.toHaveProperty("history");
  });

  it("raises any other refusal instead of retrying", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(respond({ detail: "The plan changed in another session." }, 409));
    await expect(backupProjectDraft("ep1", "part1", "rev1", items, undefined, historyOf(2)))
      .rejects.toThrow("The plan changed in another session.");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
