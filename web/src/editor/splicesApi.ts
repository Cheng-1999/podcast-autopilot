import type { PlanItem } from "../api/types";
import type { MessageKey } from "../i18n";

/** One join the splice engine will make, or measured on the last export.
 * Shape mirrors `splice.Join` in docs/SPLICE-EDITORIAL-SPEC.md. */
export interface Join {
  /** Plan item id, or null for the join after a carved filler or repeat. */
  cut_id: string | null;
  kind: string;
  /** Span the human approved, in seconds. */
  requested: [number, number];
  /** Span actually removed after snapping, breath and gap rules. */
  refined: [number, number];
  gap_ms: number;
  /** "natural" | "room_tone" | "none" */
  gap_source: string;
  crossfade_ms: number;
  curve: string;
  breath: string;
  rules: string[];
  /** Measured on the rendered output, 0..1; null before a render. */
  score: number | null;
  flags: string[];
}

export interface JoinsResponse { joins: Join[] }

const editorEndpoint = (episode: string, part: string) =>
  `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/editor/joins`;

const receiptEndpoint = (episode: string, part: string) =>
  `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/joins`;

/** Request that failed with a status the caller has to distinguish (409, 422). */
export class SpliceRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "SpliceRequestError";
  }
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

/** Joins the splice engine would make for this draft. Analysis only: it renders
 * nothing, so every score comes back null. `signal` cancels a superseded call. */
export async function postJoins(
  episode: string,
  part: string,
  revision: string,
  items: PlanItem[],
  render?: unknown,
  signal?: AbortSignal,
): Promise<JoinsResponse> {
  const payload: Record<string, unknown> = { revision, items };
  if (render) payload.render = render;
  const response = await fetch(editorEndpoint(episode, part), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) throw new SpliceRequestError(await detail(response), response.status);
  return response.json();
}

/** Joins recorded in the last render receipt, with scores and flags, or null
 * when this part has never been exported. */
export async function fetchLastJoins(episode: string, part: string): Promise<JoinsResponse | null> {
  const response = await fetch(receiptEndpoint(episode, part));
  if (response.status === 404) return null;
  if (!response.ok) throw new SpliceRequestError(await detail(response), response.status);
  return response.json();
}

/** "Listen" joins come first: a low score or any flag is what a human has to
 * hear. Within each group the order is the timeline order. */
export function listenFirst(joins: Join[]): Join[] {
  const listen = (join: Join) => (join.flags.length > 0 || (join.score !== null && join.score < 0.6) ? 0 : 1);
  return [...joins].sort((a, b) => listen(a) - listen(b) || a.requested[0] - b.requested[0]);
}

/** Item kinds the splice engine makes a join for. A keep or a protect has none. */
export const JOIN_KINDS = ["cut", "filler", "repeat"];

/** Flags `measure_joins` can raise on a rendered join. */
export const JOIN_FLAGS = ["level_jump", "click", "gap_too_short", "speech_at_boundary"] as const;

/** Tooltip for a flagged join: known flags are translated, unknown ones are
 * shown as the backend wrote them rather than hidden. */
export function joinFlagTitle(flags: string[], t: (key: MessageKey) => string): string {
  return flags.map(flag => {
    const known = JOIN_FLAGS.find(entry => entry === flag);
    return known ? t(`editor.qc.joinFlag.${known}`) : flag;
  }).join(" · ");
}

/** Every join keyed by the plan item it belongs to; unattached joins are dropped. */
export function joinsByCutId(joins: Join[] | null | undefined): Map<string, Join> {
  const map = new Map<string, Join>();
  for (const join of joins ?? []) if (join.cut_id) map.set(join.cut_id, join);
  return map;
}
