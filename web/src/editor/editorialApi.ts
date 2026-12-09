import type { AISuggestedCut } from "../api/types";

/** How hard the pass trims. `natural` is the contract default. */
export type EditorialStyle = "minimal" | "natural" | "tight";
export const EDITORIAL_STYLES: EditorialStyle[] = ["minimal", "natural", "tight"];

/** Mark kinds the editorial contract defines. Unknown kinds are kept as text
 * rather than dropped, so a newer backend never hides work from the human. */
export const EDITORIAL_MARK_KINDS = ["cut", "tighten", "keep", "chapter", "flag"] as const;
export type EditorialMarkKind = (typeof EDITORIAL_MARK_KINDS)[number];

/** One mark from the pass. Shape mirrors `ai_editorial` in
 * docs/SPLICE-EDITORIAL-SPEC.md; optional fields belong to one kind only. */
export interface EditorialMark {
  kind: EditorialMarkKind | string;
  start: number;
  end: number;
  reason: string;
  /** 1-3; absent on chapter marks. */
  severity?: number | null;
  /** Transcript excerpt the model quoted, when it gave one. */
  quote?: string | null;
  /** Chapter title, or a structure label the model attached to a mark. */
  title?: string | null;
  /** Target length for a tighten mark, in milliseconds. */
  target_ms?: number | null;
  /** Validation notes the backend recorded, e.g. `unsnapped`. */
  rules?: string[];
}

export interface EditorialSection {
  start: number;
  end: number;
  title: string;
}

export interface EditorialDropped {
  mark: EditorialMark;
  reason: string;
}

export interface EditorialRun {
  run_id: string;
  summary: string;
  structure: EditorialSection[];
  marks: EditorialMark[];
  /** Cut and tighten marks converted to plan proposals; the Queue tiers these. */
  candidates: AISuggestedCut[];
  dropped: EditorialDropped[];
  /** The same chapter, flag and keep marks the server also groups by kind.
   * `marks` stays the source of truth; these are read only when it has none
   * of that kind, so one backend shape or the other both render. */
  chapters?: Array<{ start: number; title?: string | null; reason?: string | null }>;
  flags?: Array<{ start: number; end: number; reason: string; severity?: number | null }>;
  protect?: Array<{ start: number; end: number; reason: string; severity?: number | null }>;
  /** Provenance, when the backend records it on the run. */
  created?: string | null;
  provider?: string | null;
  style?: string | null;
  provenance?: { completed_at?: string | null; proposer?: { provider?: string | null } | null } | null;
}

/** A chapter point offered to the deliverables page: a time and a name. */
export interface EditorialChapter {
  start: number;
  title: string;
}

/** Request that failed with a status the caller has to distinguish (400, 409, 502). */
export class EditorialRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "EditorialRequestError";
  }
}

const endpoint = (episode: string, part: string) =>
  `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/editor/editorial`;

/** One react-query key for the latest run, so the Queue block and the
 * transcript read the same fetch and see the same run after an analysis. */
export function editorialQueryKey(episode: string, part: string, profile = ""): [string, string, string, string] {
  return ["editorial", episode, part, profile];
}

async function detail(response: Response): Promise<string> {
  const raw = await response.text();
  try {
    const body = JSON.parse(raw);
    if (Array.isArray(body.detail)) return body.detail.map((entry: unknown) => typeof entry === "string" ? entry : JSON.stringify(entry)).join("\n");
    if (typeof body.detail === "string") return body.detail;
  } catch {
    /* Plain server errors remain readable. */
  }
  return raw || `HTTP ${response.status}`;
}

/** Run the editorial pass. It sends the transcript to the configured CLI and
 * writes an immutable run record; it never changes the plan. */
export async function runEditorial(
  episode: string,
  part: string,
  revision: string,
  profile: string,
  style: EditorialStyle,
): Promise<EditorialRun> {
  const response = await fetch(endpoint(episode, part), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ revision, profile, style }),
  });
  if (!response.ok) throw new EditorialRequestError(await detail(response), response.status);
  return response.json();
}

/** Latest run for this part, or null when the pass has never run here. A run
 * belongs to one profile, so the profile is asked for when it is known. */
export async function fetchEditorial(episode: string, part: string, profile?: string): Promise<EditorialRun | null> {
  const query = profile ? `?profile=${encodeURIComponent(profile)}` : "";
  const response = await fetch(`${endpoint(episode, part)}${query}`);
  if (response.status === 404) return null;
  if (!response.ok) throw new EditorialRequestError(await detail(response), response.status);
  return response.json();
}

/** Marks of one kind, in timeline order. When the run carries no mark of that
 * kind, the server's per-kind list is read instead: `keep` marks are published
 * as disabled protect proposals, and flags have their own array. */
export function marksOfKind(run: EditorialRun | null | undefined, kind: EditorialMarkKind): EditorialMark[] {
  const direct = (run?.marks ?? []).filter(mark => mark.kind === kind);
  const fallback = direct.length > 0 ? []
    : kind === "keep" ? (run?.protect ?? []).map(entry => ({ ...entry, kind: "keep" as const }))
    : kind === "flag" ? (run?.flags ?? []).map(entry => ({ ...entry, kind: "flag" as const }))
    : [];
  return [...direct, ...fallback].sort((a, b) => a.start - b.start);
}

/** Marks whose kind this build has no group for, in timeline order. They are
 * rendered as plain text so a newer backend never hides work from the human;
 * without this they would belong to no group and to no dropped count either. */
export function marksOfUnknownKind(run: EditorialRun | null | undefined): EditorialMark[] {
  const known = EDITORIAL_MARK_KINDS as readonly string[];
  return (run?.marks ?? []).filter(mark => !known.includes(mark.kind)).sort((a, b) => a.start - b.start);
}

/** Structure sections in timeline order. */
export function sectionsOf(run: EditorialRun | null | undefined): EditorialSection[] {
  return [...(run?.structure ?? [])].sort((a, b) => a.start - b.start);
}

/** Chapter points: the mark's title, or its reason when it carries no title. */
export function chaptersOf(run: EditorialRun | null | undefined): EditorialChapter[] {
  const marks = marksOfKind(run, "chapter");
  const entries = marks.length > 0 ? marks : (run?.chapters ?? []);
  return entries
    .map(entry => ({ start: entry.start, title: entry.title || entry.reason || "" }))
    .sort((a, b) => a.start - b.start);
}

/** What "Use as chapters" puts on the clipboard: the manifest's own shape, so
 * a human can paste it into the episode file. Nothing writes it for them. */
export function chaptersJson(chapters: EditorialChapter[]): string {
  return JSON.stringify({ chapters: chapters.map(chapter => ({ start: chapter.start, title: chapter.title })) }, null, 2);
}

/** How the chapter JSON reached the human. The dashboard is documented as a
 * plain-HTTP LAN service (`docs/DASHBOARD.md`), and `navigator.clipboard` does
 * not exist outside a secure context, so the clipboard is an optimisation and
 * the JSON itself is the deliverable: the caller shows it when `copied` is
 * false. Never rejects — there is always something to put on screen. */
export async function deliverChapters(chapters: EditorialChapter[]): Promise<{ copied: boolean; json: string }> {
  const json = chaptersJson(chapters);
  const clipboard = globalThis.navigator?.clipboard;
  if (typeof clipboard?.writeText !== "function") return { copied: false, json };
  try {
    await clipboard.writeText(json);
    return { copied: true, json };
  } catch {
    return { copied: false, json };
  }
}

/** When the pass finished, from whichever field the run record carries. */
export function completedAt(run: EditorialRun | null | undefined): string | null {
  return run?.created ?? run?.provenance?.completed_at ?? null;
}

/** Severity as the badge draws it: 1, 2 or 3 ticks, 1 when the mark has none. */
export function severityOf(mark: { severity?: number | null } | null | undefined): number {
  const value = mark?.severity;
  if (typeof value !== "number" || !Number.isFinite(value)) return 1;
  return Math.min(3, Math.max(1, Math.round(value)));
}

/** Queue badge for a row that came out of the editorial pass: a tighten
 * proposal names itself in the reason, everything else from the pass is a cut.
 * A row from filler carving or a manual edit gets no badge at all. */
export function editorialBadge(row: { origin?: string | null; reason?: string | null }): "cut" | "tighten" | null {
  if (/^tighten\b/i.test(row.reason ?? "")) return "tighten";
  return row.origin === "editorial" ? "cut" : null;
}
