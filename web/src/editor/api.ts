import type { PlanResponse, PlanItem } from "../api/types";
export interface EditorSnapshot { plan: PlanResponse & { profile: { name: string } }; revision: string }
const endpoint = (episode: string, part: string) => `/api/episodes/${encodeURIComponent(episode)}/parts/${encodeURIComponent(part)}/editor`;
async function checked(response: Response) {
  if (!response.ok) {
    const raw = await response.text();
    let message = raw;
    try { const body = JSON.parse(raw); message = Array.isArray(body.detail) ? body.detail.map((entry: unknown) => typeof entry === "string" ? entry : JSON.stringify(entry)).join("\n") : body.detail ?? raw; } catch { /* Plain server errors remain readable. */ }
    throw new Error(message || `HTTP ${response.status}`);
  }
  return response;
}
export async function loadEditor(episode: string, part: string): Promise<EditorSnapshot> {
  return (await checked(await fetch(endpoint(episode, part)))).json();
}
export async function saveEditor(episode: string, part: string, revision: string, items: PlanItem[]): Promise<EditorSnapshot> {
  return (await checked(await fetch(endpoint(episode, part), { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ revision, items }) }))).json();
}
export async function renderPreview(episode: string, part: string, revision: string, items: PlanItem[]): Promise<Blob> {
  return (await checked(await fetch(`${endpoint(episode, part)}/preview`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ revision, items }) }))).blob();
}
