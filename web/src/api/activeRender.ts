/** The one render job (preview or export) this tab is following, published so
 * the status bar can show it from outside the editor's component tree.
 *
 * The editor owns the job; this module owns nothing but a pointer to it, which
 * is why `cancel` is carried along rather than re-derived: the status bar's
 * Cancel and the Preview tab's Cancel must end the same job the same way. */

export type ActiveRenderMode = "preview" | "export";

export interface ActiveRender {
  jobId: string;
  /** Part stem the render belongs to, shown beside the percent. */
  part: string;
  mode: ActiveRenderMode;
  /** 0-1 once the job reports progress, null before its first report. */
  progress: number | null;
  cancel: () => void;
}

let current: ActiveRender | null = null;
const listeners = new Set<() => void>();

function notify() {
  for (const listener of [...listeners]) listener();
}

/** Publish the running render. Called from the editor's job hook on every
 * change, so the object identity changes only when something did. */
export function setActiveRender(next: ActiveRender): void {
  if (
    current &&
    current.jobId === next.jobId &&
    current.part === next.part &&
    current.mode === next.mode &&
    current.progress === next.progress &&
    current.cancel === next.cancel
  ) {
    return;
  }
  current = next;
  notify();
}

/** Retire a job. The id names the job to retire and nothing else is retired:
 * a hook with no job of its own (idle, or unmounting before it started one)
 * passes null and clears nothing, so it can never pull down the row a second
 * editor published. */
export function clearActiveRender(jobId?: string | null): void {
  if (!current || !jobId) return;
  if (current.jobId !== jobId) return;
  current = null;
  notify();
}

export function getActiveRender(): ActiveRender | null {
  return current;
}

/** Always null on the server: a render belongs to one browser tab. */
export function getServerActiveRender(): ActiveRender | null {
  return null;
}

export function subscribeActiveRender(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
