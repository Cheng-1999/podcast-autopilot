import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchLastJoins, joinsByCutId, listenFirst, postJoins, SpliceRequestError, type Join } from "../src/editor/splicesApi";
import type { PlanItem } from "../src/api/types";

function join(overrides: Partial<Join> = {}): Join {
  return {
    cut_id: "cut-1", kind: "cut", requested: [30, 40], refined: [29.97, 40.02],
    gap_ms: 200, gap_source: "room_tone", crossfade_ms: 25, curve: "qsin", breath: "kept_right",
    rules: [], score: 0.9, flags: [],
    ...overrides,
  };
}

const items: PlanItem[] = [{ id: "cut-1", kind: "cut", start: 30, end: 40, reason: "manual", enabled: true }];

function respond(body: unknown, status = 200) {
  return vi.fn().mockResolvedValue({
    ok: status < 400,
    status,
    text: async () => JSON.stringify(body),
    json: async () => body,
  } as unknown as Response);
}

afterEach(() => { vi.restoreAllMocks(); });

describe("postJoins", () => {
  it("posts the draft under the editor path and returns the joins", async () => {
    const fetchMock = respond({ joins: [join()] });
    vi.stubGlobal("fetch", fetchMock);
    const result = await postJoins("ep 1", "part/1", "rev1", items);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/episodes/ep%201/parts/part%2F1/editor/joins");
    expect(fetchMock.mock.calls[0][1].method).toBe("POST");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ revision: "rev1", items });
    expect(result.joins).toHaveLength(1);
  });

  it("sends the render block only when there is one", async () => {
    const fetchMock = respond({ joins: [] });
    vi.stubGlobal("fetch", fetchMock);
    await postJoins("ep1", "part1", "rev1", items, { crossfade_curve: "tri" });
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).render).toEqual({ crossfade_curve: "tri" });
  });

  it("raises the status with the server's detail so 409 and 422 can be told apart", async () => {
    vi.stubGlobal("fetch", respond({ detail: "The plan changed in another session." }, 409));
    await expect(postJoins("ep1", "part1", "stale", items)).rejects.toMatchObject({
      name: "SpliceRequestError", status: 409, message: "The plan changed in another session.",
    });
  });

  it("joins a list of validation details into one readable message", async () => {
    vi.stubGlobal("fetch", respond({ detail: ["gap_ms out of range", "crossfade_ms out of range"] }, 422));
    await expect(postJoins("ep1", "part1", "rev1", items)).rejects.toThrow("gap_ms out of range\ncrossfade_ms out of range");
  });
});

describe("fetchLastJoins", () => {
  it("reads the receipt joins for the part", async () => {
    const fetchMock = respond({ joins: [join({ score: 0.42 })] });
    vi.stubGlobal("fetch", fetchMock);
    const result = await fetchLastJoins("ep1", "part1");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/episodes/ep1/parts/part1/joins");
    expect(result?.joins[0].score).toBe(0.42);
  });

  it("returns null when the part has never been exported", async () => {
    vi.stubGlobal("fetch", respond({ detail: "not found" }, 404));
    expect(await fetchLastJoins("ep1", "part1")).toBeNull();
  });

  it("raises anything else", async () => {
    vi.stubGlobal("fetch", respond({ detail: "receipt unreadable" }, 500));
    await expect(fetchLastJoins("ep1", "part1")).rejects.toBeInstanceOf(SpliceRequestError);
  });
});

describe("listenFirst", () => {
  it("puts flagged and low-scoring joins first, then keeps timeline order", () => {
    const ordered = listenFirst([
      join({ cut_id: "clean-late", requested: [50, 51], score: 0.95 }),
      join({ cut_id: "clean-early", requested: [10, 11], score: 0.8 }),
      join({ cut_id: "low", requested: [40, 41], score: 0.59 }),
      join({ cut_id: "flagged", requested: [20, 21], score: 0.99, flags: ["click"] }),
    ]).map(entry => entry.cut_id);
    expect(ordered).toEqual(["flagged", "low", "clean-early", "clean-late"]);
  });

  it("treats an unscored join as nothing to listen to yet", () => {
    const ordered = listenFirst([join({ cut_id: "unscored", score: null }), join({ cut_id: "low", requested: [1, 2], score: 0.1 })]);
    expect(ordered.map(entry => entry.cut_id)).toEqual(["low", "unscored"]);
  });

  it("leaves the input array untouched", () => {
    const input = [join({ cut_id: "a", requested: [9, 10], score: 0.9 }), join({ cut_id: "b", requested: [1, 2], score: 0.1 })];
    listenFirst(input);
    expect(input.map(entry => entry.cut_id)).toEqual(["a", "b"]);
  });
});

describe("joinsByCutId", () => {
  it("keys joins by their plan item and drops the unattached ones", () => {
    const map = joinsByCutId([join({ cut_id: "cut-1" }), join({ cut_id: null })]);
    expect([...map.keys()]).toEqual(["cut-1"]);
  });

  it("is empty for a part with no receipt", () => {
    expect(joinsByCutId(null).size).toBe(0);
    expect(joinsByCutId(undefined).size).toBe(0);
  });
});
