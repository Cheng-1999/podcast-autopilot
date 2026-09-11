import { afterEach, describe, expect, it, vi } from "vitest";
import {
  EditorialRequestError, chaptersOf, completedAt, editorialQueryKey, fetchEditorial, marksOfKind,
  runEditorial, sectionsOf,
} from "../src/editor/editorialApi";

function respond(body: unknown, status = 200): Response {
  return new Response(typeof body === "string" ? body : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => { vi.restoreAllMocks(); });

describe("editorialApi", () => {
  it("posts the revision, profile and style to the part's editorial endpoint", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(respond({ run_id: "r1", summary: "", structure: [], marks: [], candidates: [], dropped: [] }));
    await runEditorial("ep 1", "part/1", "rev1", "default", "tight");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/episodes/ep%201/parts/part%2F1/editor/editorial");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ revision: "rev1", profile: "default", style: "tight" });
  });

  it("reads a part that has never been analysed as null, not as a failure", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(respond("not found", 404));
    await expect(fetchEditorial("ep1", "part1")).resolves.toBeNull();
  });

  it("raises the status so the caller can tell a busy episode from a bad provider", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(respond({ detail: "The plan changed in another session." }, 409));
    await expect(runEditorial("ep1", "part1", "rev1", "default", "natural"))
      .rejects.toMatchObject({ status: 409, message: "The plan changed in another session." });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(respond("provider exited 1", 502));
    await expect(fetchEditorial("ep1", "part1")).rejects.toBeInstanceOf(EditorialRequestError);
  });

  it("keys the latest run per episode, part and profile so one fetch feeds both readers", () => {
    expect(editorialQueryKey("ep1", "part1", "default")).toEqual(["editorial", "ep1", "part1", "default"]);
    expect(editorialQueryKey("ep1", "part2", "default")).not.toEqual(editorialQueryKey("ep1", "part1", "default"));
    expect(editorialQueryKey("ep1", "part1", "tight")).not.toEqual(editorialQueryKey("ep1", "part1", "default"));
  });

  it("asks for the run of the profile in hand, and for the default when none is known", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(respond("not found", 404));
    await fetchEditorial("ep1", "part1", "podcast");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/episodes/ep1/parts/part1/editor/editorial?profile=podcast");
    await fetchEditorial("ep1", "part1");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/episodes/ep1/parts/part1/editor/editorial");
  });

  it("reads keeps, flags and chapters from the per-kind lists when marks holds none", () => {
    const run = {
      run_id: "r1", summary: "", structure: [], marks: [], candidates: [], dropped: [],
      protect: [{ start: 10, end: 20, reason: "the strongest story", severity: 3 }],
      flags: [{ start: 30, end: 32, reason: "verify the figure", severity: 1 }],
      chapters: [{ start: 5, title: "Opening", reason: "topic changes" }],
    };
    expect(marksOfKind(run, "keep")).toEqual([{ kind: "keep", start: 10, end: 20, reason: "the strongest story", severity: 3 }]);
    expect(marksOfKind(run, "flag")[0].reason).toBe("verify the figure");
    expect(chaptersOf(run)).toEqual([{ start: 5, title: "Opening" }]);
    // `marks` still wins when it carries that kind.
    const both = { ...run, marks: [{ kind: "keep", start: 1, end: 2, reason: "from marks" }] };
    expect(marksOfKind(both, "keep")).toHaveLength(1);
    expect(marksOfKind(both, "keep")[0].reason).toBe("from marks");
  });

  it("reads the finish time from the run or from its provenance", () => {
    expect(completedAt({ run_id: "r", summary: "", structure: [], marks: [], candidates: [], dropped: [], created: "2026-09-11T09:00:00+00:00" }))
      .toBe("2026-09-11T09:00:00+00:00");
    expect(completedAt({ run_id: "r", summary: "", structure: [], marks: [], candidates: [], dropped: [], provenance: { completed_at: "2026-09-11T10:00:00+00:00" } }))
      .toBe("2026-09-11T10:00:00+00:00");
    expect(completedAt(null)).toBeNull();
  });

  it("orders structure sections by time whatever order the provider wrote them", () => {
    const run = {
      run_id: "r1", summary: "", marks: [], candidates: [], dropped: [],
      structure: [{ start: 300, end: 600, title: "Second" }, { start: 0, end: 300, title: "First" }],
    };
    expect(sectionsOf(run).map(section => section.title)).toEqual(["First", "Second"]);
    expect(sectionsOf(null)).toEqual([]);
  });
});
