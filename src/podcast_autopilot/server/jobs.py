"""Background job runner: one `run_episode` at a time, with progress events
(for SSE) and captured stdout/stderr, on top of the existing pipeline in
`run.py`. Nothing here duplicates pipeline logic -- it only wraps
`run_mod.run_episode` with a progress callback, a cancel flag, and a log file.
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
import queue
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .. import apply as apply_mod
from .. import assemble as assemble_mod
from .. import audit as audit_mod
from .. import clips as clips_mod
from .. import ffmpeg as ffmpeg_mod
from .. import plan as plan_mod
from .. import probe as probe_mod
from .. import run as run_mod
from .. import splice as splice_mod
from .. import transcribe as transcribe_mod
from .. import voice_chain as voice_chain_mod
from ..config import AppConfig
from . import media as media_mod

TERMINAL_STATUSES = {"done", "failed", "cancelled"}

# How many rendered previews a part keeps. A preview is a 66-minute WAV; the
# browser only ever plays the newest, and the two before it exist so a human
# can A/B the last few drafts without re-rendering.
PREVIEW_RETENTION = 3

# A stage can legitimately run for a long time (e.g. `large-v3` transcription
# of a 90-minute episode on CPU), so this is deliberately generous -- it only
# exists to stop a genuinely stuck stage (a native call blocked on I/O, an
# infinite loop) from wedging the single job queue and the affected episode's
# delete/re-run forever. See jobs.py's `_run_worker` for how it is enforced.
JOB_TIMEOUT_S = 6 * 3600


class EpisodeDeletingError(RuntimeError):
    """Raised when a job is submitted for an episode that is concurrently being deleted."""

    def __init__(self, episode_id: str) -> None:
        super().__init__(f"episode {episode_id!r} is being deleted")
        self.episode_id = episode_id


class EpisodeBusyError(RuntimeError):
    """Raised when a job is submitted for an episode that already has one queued or running."""

    def __init__(self, episode_id: str) -> None:
        super().__init__(f"episode {episode_id!r} already has an active job")
        self.episode_id = episode_id


class RenderBusyError(RuntimeError):
    """Raised when a part already has a preview/export render in flight.

    Carries the running job's id so the endpoint can tell the browser which
    job to watch (or cancel) instead of just refusing.
    """

    def __init__(self, part_id: str, job_id: str) -> None:
        super().__init__(f"part {part_id!r} is already rendering (job {job_id})")
        self.part_id = part_id
        self.job_id = job_id


class RenderError(RuntimeError):
    """A render job refused its inputs (stale revision, failed audit)."""


@dataclass
class JobEvent:
    """One entry in a job's event stream, delivered over SSE (see
    `_sse_format` in routes.py) and appended to the in-memory log a client
    can page through via `events_from`.

    Most events mark a stage transition (`event in {"started", "finished",
    "cached", "skipped"}`). A stage may additionally emit any number of
    `event="progress"` events *between* its own "started" and "finished" to
    report sub-progress without claiming the stage is done -- `stage`/`part`
    identify which stage is reporting, `progress` is a 0..1 fraction (or
    `None` if unknown), and `current`/`total` are an optional discrete count
    (e.g. clip 3 of 12) a caller can show instead of/alongside the
    fraction. There is no separate endpoint for this: in-process code emits
    a progress event the same way it emits "started"/"finished", by calling
    `Job.add_event("progress", ...)` (or, from run.py's pipeline, `_emit(...,
    event="progress", progress=..., current=..., total=...)`).
    """

    seq: int
    event: str
    stage: Optional[str] = None
    part: Optional[str] = None
    elapsed: float = 0.0
    message: str = ""
    progress: Optional[float] = None
    current: Optional[int] = None
    total: Optional[int] = None
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "seq": self.seq,
            "event": self.event,
            "stage": self.stage,
            "part": self.part,
            "elapsed": self.elapsed,
            "message": self.message,
            "progress": self.progress,
            "current": self.current,
            "total": self.total,
            "ts": self.ts,
        }


class _TeeWriter:
    """Writes to a log file and, line by line, into the job's event stream."""

    def __init__(self, file, job: "Job"):
        self._file = file
        self._job = job
        self._buffer = ""

    def write(self, text: str) -> int:
        self._file.write(text)
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                self._job.add_event("log", message=line)
        return len(text)

    def flush(self) -> None:
        self._file.flush()


# stdout/stderr are process globals, so contextlib.redirect_* is unsafe here:
# a timed-out job can remain alive after the queue starts another job.  These
# proxies route writes by execution context instead, allowing both job threads
# to exist without either one changing the other's stream destination.
_stdout_writer: contextvars.ContextVar[Optional[_TeeWriter]] = contextvars.ContextVar(
    "dashboard_stdout_writer", default=None
)
_stderr_writer: contextvars.ContextVar[Optional[_TeeWriter]] = contextvars.ContextVar(
    "dashboard_stderr_writer", default=None
)


class _JobOutputProxy:
    def __init__(self, fallback, writer: contextvars.ContextVar[Optional[_TeeWriter]]):
        self._fallback = fallback
        self._writer = writer

    def write(self, text: str) -> int:
        writer = self._writer.get()
        return writer.write(text) if writer is not None else self._fallback.write(text)

    def flush(self) -> None:
        writer = self._writer.get()
        if writer is not None:
            writer.flush()
        else:
            self._fallback.flush()

    def __getattr__(self, name):
        return getattr(self._fallback, name)


_output_proxy_lock = threading.Lock()
def _install_output_proxies() -> None:
    """Ensure the current process streams route job-context output.

    Test runners and hosted servers can replace ``sys.stdout``/``sys.stderr``
    after a ``JobManager`` has been created.  A process-global "installed"
    flag would then leave the replacement stream unwrapped, so job output
    would bypass its log file.  Wrap the current stream whenever it is not
    already one of our proxies; the current stream remains the fallback for
    non-job output (including pytest capture).
    """
    with _output_proxy_lock:
        if not isinstance(sys.stdout, _JobOutputProxy):
            sys.stdout = _JobOutputProxy(sys.stdout, _stdout_writer)
        if not isinstance(sys.stderr, _JobOutputProxy):
            sys.stderr = _JobOutputProxy(sys.stderr, _stderr_writer)


class Job:
    def __init__(
        self,
        job_id: str,
        episode_id: str,
        kind: str = "run",
        episode_yaml: Optional[Path] = None,
        config: Optional[AppConfig] = None,
        profile: str = "",
        profile_config_path: Optional[Path] = None,
        model: str = "",
        out_dir: Path = Path("out"),
        skip: Optional[list[str]] = None,
        force: bool = False,
        part_id: Optional[str] = None,
        part_dir: Optional[Path] = None,
        render: bool = False,
        audio_path: Optional[Path] = None,
        mode: str = "",
        items: Optional[list] = None,
        render_settings: Optional[object] = None,
        revision: str = "",
        measure: bool = True,
    ):
        self.id = job_id
        self.episode_id = episode_id
        self.kind = kind
        self.episode_yaml = episode_yaml
        self.config = config
        self.profile = profile
        self.profile_config_path = profile_config_path
        self.model = model
        self.out_dir = out_dir
        self.skip = skip or []
        self.force = force
        self.part_id = part_id
        self.part_dir = Path(part_dir) if part_dir is not None else None
        self.render = render
        self.audio_path = Path(audio_path) if audio_path is not None else None
        # Render jobs (kind="render") only.
        self.mode = mode  # "preview" | "export"
        self.items = items
        self.render_settings = render_settings
        self.revision = revision
        # Post-render join QC (splice rule 8). An export always measures -- its
        # receipt is what the QC tab and the run report read -- while a preview
        # only does so on request: the measurement decodes a window around every
        # join, which a human auditioning a draft never sees. See `?measure=`.
        self.measure = measure
        self.result: Optional[dict] = None
        self.progress: Optional[float] = None

        self.status = "queued"  # queued|running|done|failed|cancelled
        self.error: Optional[str] = None
        self.created_at = time.time()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.cancel_requested = False
        self.log_path: Optional[Path] = None
        self.last_activity_at: datetime = datetime.now(timezone.utc)

        self._events: list[JobEvent] = []
        self._cond = threading.Condition()

    def add_event(self, event: str, stage: Optional[str] = None, part: Optional[str] = None,
                  elapsed: float = 0.0, message: str = "", progress: Optional[float] = None,
                  current: Optional[int] = None, total: Optional[int] = None) -> None:
        with self._cond:
            seq = len(self._events)
            self._events.append(JobEvent(
                seq=seq, event=event, stage=stage, part=part, elapsed=elapsed, message=message,
                progress=progress, current=current, total=total,
            ))
            self.last_activity_at = datetime.now(timezone.utc)
            self._cond.notify_all()

    def events_from(self, index: int) -> list[JobEvent]:
        with self._cond:
            return list(self._events[index:])

    def wait_for_more(self, index: int, timeout: float = 1.0) -> bool:
        with self._cond:
            if len(self._events) > index:
                return True
            return self._cond.wait(timeout)

    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def finish_if_active(self, status: str, error: Optional[str] = None,
                          event: Optional[str] = None, message: str = "") -> bool:
        """Transition to a terminal status, unless the job already reached
        one. Guards against a timed-out job's abandoned thread (see
        `JobManager._run_job_with_timeout`) finishing -- successfully or
        not -- after the watchdog already marked it failed: without this
        guard a late `done` would silently overwrite the timeout failure and
        hide that the output may have been written by an abandoned thread.
        Returns whether this call actually changed the status."""
        with self._cond:
            if self.is_terminal():
                return False
            self.status = status
            self.error = error
            self.finished_at = time.time()
            if event is not None:
                self.add_event(event, message=message)
            return True

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "episode_id": self.episode_id,
            "kind": self.kind,
            "part_id": self.part_id,
            "profile": self.profile,
            "model": self.model,
            "force": self.force,
            "skip": self.skip,
            "render": self.render,
            "status": self.status,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "last_activity_at": self.last_activity_at.isoformat(),
            "log_path": str(self.log_path) if self.log_path else None,
            "event_count": len(self._events),
        }
        if self.kind == "render":
            # Only on render jobs: adding keys to every job document would
            # change the shape the dashboard's run/clips polling already reads.
            data["mode"] = self.mode
            data["progress"] = self.progress
        if self.result is not None:
            data["result"] = self.result
        return data


class JobManager:
    """Single background worker: jobs are processed strictly one at a time."""

    def __init__(self) -> None:
        _install_output_proxies()
        self._jobs: dict[str, Job] = {}
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.Lock()
        self._deleting: set[str] = set()
        self._editing: set[str] = set()
        # Episodes whose job timed out but whose worker thread is still
        # alive in the background (Python cannot forcibly kill a thread
        # blocked in a native call). Kept "busy" until that thread actually
        # returns, so a new job or a delete cannot start while the abandoned
        # thread may still be writing the episode's output files.
        self._abandoned_episodes: set[str] = set()
        self._worker = threading.Thread(target=self._run_worker, name="dashboard-job-worker", daemon=True)
        self._worker.start()

    def submit(
        self,
        episode_id: str,
        episode_yaml: Path,
        config: AppConfig,
        profile: str,
        profile_config_path: Optional[Path],
        model: str,
        out_dir: Path,
        skip: list[str],
        force: bool,
    ) -> Job:
        job_id = uuid.uuid4().hex[:12]
        job = Job(
            job_id, episode_id, kind="run", episode_yaml=episode_yaml, config=config, profile=profile,
            profile_config_path=profile_config_path, model=model, out_dir=out_dir, skip=skip, force=force,
        )
        with self._lock:
            if episode_id in self._deleting:
                raise EpisodeDeletingError(episode_id)
            if self._episode_busy_locked(episode_id):
                raise EpisodeBusyError(episode_id)
            self._jobs[job_id] = job
        self._queue.put(job_id)
        return job

    def submit_clips(
        self,
        episode_id: str,
        part_id: str,
        part_dir: Path,
        config: AppConfig,
        out_dir: Path,
        render: bool,
        audio_path: Optional[Path] = None,
    ) -> Job:
        job_id = uuid.uuid4().hex[:12]
        job = Job(
            job_id, episode_id, kind="clips", config=config, out_dir=out_dir,
            part_id=part_id, part_dir=part_dir, render=render, audio_path=audio_path,
        )
        with self._lock:
            if episode_id in self._deleting:
                raise EpisodeDeletingError(episode_id)
            if self._episode_busy_locked(episode_id):
                raise EpisodeBusyError(episode_id)
            self._jobs[job_id] = job
        self._queue.put(job_id)
        return job

    def submit_render(
        self,
        episode_id: str,
        part_id: str,
        part_dir: Path,
        config: AppConfig,
        *,
        mode: str,
        items: Optional[list] = None,
        render: Optional[object] = None,
        revision: str,
        out_dir: Path = Path("out"),
        profile_config_path: Optional[Path] = None,
        audio_path: Optional[Path] = None,
        measure: bool = False,
    ) -> Job:
        """Queue a preview or export render of one part on its own thread.

        Deliberately *not* on the single pipeline queue: a render is the one
        long job a human starts while sitting in the editor, and putting it
        behind a running `run` (or in front of one) would make `Render
        preview` mean "wait for the transcription of another episode". The
        exclusions it does keep are the ones that share files: a `run` or
        `clips` job for the same episode rewrites the part, and two renders of
        the same part would fight over the same outputs.

        `mode` is "preview" (renders into `previews/<job id>.wav`, touching
        nothing else) or "export" (renders `<part>.edited.wav` and its receipt
        through `run.render_part_export`). `items`/`render` are the editor's
        draft for a preview; an export ignores them and renders the saved plan
        `revision` names.
        """
        if mode not in ("preview", "export"):
            raise ValueError(f"render mode must be 'preview' or 'export', got {mode!r}")
        job_id = uuid.uuid4().hex[:12]
        job = Job(
            job_id, episode_id, kind="render", config=config, out_dir=out_dir,
            part_id=part_id, part_dir=part_dir, audio_path=audio_path,
            profile_config_path=profile_config_path,
            mode=mode, items=items, render_settings=render, revision=revision,
            measure=bool(measure) or mode == "export",
        )
        with self._lock:
            if episode_id in self._deleting:
                raise EpisodeDeletingError(episode_id)
            if episode_id in self._abandoned_episodes:
                raise EpisodeBusyError(episode_id)
            for existing in self._jobs.values():
                if existing.episode_id != episode_id or existing.status not in ("queued", "running"):
                    continue
                if existing.kind != "render":
                    raise EpisodeBusyError(episode_id)
                if existing.part_id == part_id:
                    raise RenderBusyError(part_id, existing.id)
            self._jobs[job_id] = job
        threading.Thread(target=self._run_render_job, args=(job,),
                         name=f"dashboard-render-{job_id}", daemon=True).start()
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def _active_job_for_episode_locked(self, episode_id: str, *, include_render: bool = True) -> Optional[Job]:
        """Caller must hold self._lock."""
        for job in self._jobs.values():
            if job.episode_id != episode_id or job.status not in ("queued", "running"):
                continue
            if not include_render and job.kind == "render":
                continue
            return job
        return None

    def active_job_for_episode(self, episode_id: str) -> Optional[Job]:
        with self._lock:
            return self._active_job_for_episode_locked(episode_id)

    def _episode_busy_locked(self, episode_id: str, *, include_render: bool = True) -> bool:
        """Caller must hold self._lock. True if a job is queued/running for
        this episode, or if a timed-out job's abandoned thread might still
        be writing its output (see `_abandoned_episodes`).

        `include_render=False` is the editor's view of "busy": a preview or
        export render reads `plan.json` once, up front, and then only writes
        files of its own, so it must not lock the human out of the editor for
        the several minutes a 66-minute part takes. It still counts for
        `run`/`clips`/delete, which do rewrite the part.
        """
        if self._active_job_for_episode_locked(episode_id, include_render=include_render) is not None:
            return True
        return episode_id in self._abandoned_episodes or episode_id in self._editing

    @contextmanager
    def edit_episode(self, episode_id: str):
        """Reserve an episode against jobs, deletion and other editor writes."""
        with self._lock:
            if episode_id in self._deleting or self._episode_busy_locked(episode_id, include_render=False):
                raise EpisodeBusyError(episode_id)
            self._editing.add(episode_id)
        try:
            yield
        finally:
            with self._lock:
                self._editing.discard(episode_id)

    def begin_delete(self, episode_id: str) -> bool:
        """Atomically check for an active (or abandoned-but-still-running)
        job and mark the episode as being deleted, so a job submitted
        concurrently with a delete cannot race it. Returns False (no state
        change) if a job is already active."""
        with self._lock:
            if self._episode_busy_locked(episode_id):
                return False
            self._deleting.add(episode_id)
            return True

    def end_delete(self, episode_id: str) -> None:
        with self._lock:
            self._deleting.discard(episode_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.is_terminal():
            return False
        job.cancel_requested = True
        return True

    def _run_worker(self) -> None:
        # This loop must never die: it is the only thing that drains the
        # queue, so an unhandled exception here (even one raised while just
        # setting a job up, before its own `run_episode` try/except) would
        # silently freeze every job for every episode submitted afterward,
        # each stuck forever as "queued". Every branch below is defensive
        # for exactly that reason.
        while True:
            job_id = self._queue.get()
            try:
                job = self.get(job_id)
                if job is None:
                    continue
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    job.add_event("job_cancelled")
                    continue
                self._run_job_with_timeout(job)
            except Exception as exc:  # pragma: no cover - defensive: keep the worker alive no matter what
                job = self.get(job_id)
                if job is not None and not job.is_terminal():
                    job.status = "failed"
                    job.error = f"{type(exc).__name__}: {exc}"
                    job.finished_at = time.time()
                    job.add_event("job_failed", message=job.error)

    def _run_job_with_timeout(self, job: Job) -> None:
        """Run the job on its own thread and give up waiting after
        JOB_TIMEOUT_S so one stuck job (e.g. blocked on I/O) cannot wedge the
        queue or the episode's delete/re-run forever. If the job is still
        running when the timeout fires, `cancel_requested` is set so the
        pipeline can stop cooperatively at its next stage boundary (see
        `run._check_cancel`), but the thread cannot be forcibly killed if
        it's blocked in a native call, so it may keep running and writing to
        the episode's output files in the background. Until it actually
        returns, the episode is kept "busy" (`_abandoned_episodes`) so a new
        job or a delete cannot start and race it; `finish_if_active` on the
        Job itself stops the abandoned thread's eventual result (success or
        failure) from overwriting the timeout failure recorded here."""
        thread = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        thread.start()
        thread.join(JOB_TIMEOUT_S)
        if thread.is_alive():
            job.cancel_requested = True
            # Mark the episode busy via _abandoned_episodes *before* the job
            # is exposed as terminal below, so no window exists where a
            # concurrent submit/delete can see neither an active job nor an
            # abandoned episode and race the still-running thread.
            with self._lock:
                self._abandoned_episodes.add(job.episode_id)
            timeout_msg = f"job exceeded the {JOB_TIMEOUT_S}s time limit and was abandoned"
            job.finish_if_active("failed", error=timeout_msg, event="job_failed", message=timeout_msg)
            threading.Thread(
                target=self._reap_abandoned, args=(job.episode_id, thread),
                name="dashboard-job-reaper", daemon=True,
            ).start()

    def _reap_abandoned(self, episode_id: str, thread: threading.Thread) -> None:
        """Block (on a throwaway daemon thread) until an abandoned job
        thread actually returns, then free the episode back up."""
        thread.join()
        with self._lock:
            self._abandoned_episodes.discard(episode_id)

    def _run_render_job(self, job: Job) -> None:
        """Thread body for a render job: status, log tee, and terminal state.

        A render never joins the pipeline queue, so it has none of
        `_run_job_with_timeout`'s watchdog machinery -- it is cancellable for
        real (`ffmpeg.kill_process_tree`), which is the thing the watchdog
        exists to approximate for stages that are not.
        """
        _install_output_proxies()
        project_root = Path(job.out_dir).parent
        try:
            job.status = "running"
            job.started_at = time.time()
            job.progress = 0.0
            job.add_event("job_started")
            job.log_path = Path(job.out_dir) / job.episode_id / f"dashboard-job-{job.id}.log"
            job.log_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            job.finish_if_active("failed", error=msg, event="job_failed", message=msg)
            return
        try:
            with open(job.log_path, "w", encoding="utf-8") as logf:
                tee_out, tee_err = _TeeWriter(logf, job), _TeeWriter(logf, job)
                stdout_token = _stdout_writer.set(tee_out)
                stderr_token = _stderr_writer.set(tee_err)
                try:
                    _run_render(job, project_root)
                finally:
                    _stdout_writer.reset(stdout_token)
                    _stderr_writer.reset(stderr_token)
        except ffmpeg_mod.FFmpegCancelled:
            job.finish_if_active("cancelled", event="job_cancelled")
        except (RenderError, ValueError) as exc:
            job.finish_if_active("failed", error=str(exc), event="job_failed", message=str(exc))
        except Exception as exc:  # pragma: no cover - defensive: never leave a job stuck "running"
            msg = f"{type(exc).__name__}: {exc}"
            job.finish_if_active("failed", error=msg, event="job_failed", message=msg)
        else:
            if job.cancel_requested and job.result is None:
                job.finish_if_active("cancelled", event="job_cancelled")
            else:
                job.progress = 1.0
                job.finish_if_active("done", event="job_finished")

    def _run_job(self, job: Job) -> None:
        # Pytest and some hosted runtimes swap the process streams between
        # lifecycle phases.  Re-check here, immediately before any job setup
        # or pipeline output, so a stream replacement after JobManager
        # construction cannot bypass the per-job tee.
        _install_output_proxies()
        try:
            job.status = "running"
            job.started_at = time.time()
            job.add_event("job_started")

            job.log_path = Path(job.out_dir) / job.episode_id / f"dashboard-job-{job.id}.log"
            job.log_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.add_event("job_failed", message=job.error)
            job.finished_at = time.time()
            return

        def on_progress(evt: dict) -> None:
            job.add_event(
                evt["event"], stage=evt.get("stage"), part=evt.get("part"), elapsed=evt.get("elapsed", 0.0),
                progress=evt.get("progress"), current=evt.get("current"), total=evt.get("total"),
            )

        try:
            with open(job.log_path, "w", encoding="utf-8") as logf:
                tee_out, tee_err = _TeeWriter(logf, job), _TeeWriter(logf, job)
                stdout_token = _stdout_writer.set(tee_out)
                stderr_token = _stderr_writer.set(tee_err)
                try:
                    if job.kind == "clips":
                        _run_clips_job(job)
                    else:
                        report = run_mod.run_episode(
                            job.episode_yaml,
                            job.config,
                            profile_name=job.profile,
                            profile_config_path=job.profile_config_path,
                            model_size=job.model,
                            out_dir=job.out_dir,
                            skip=job.skip,
                            force=job.force,
                            progress=on_progress,
                            should_cancel=lambda: job.cancel_requested,
                        )
                        run_mod.write_run_report(report, report.episode_root / "RUN_REPORT.md")
                finally:
                    _stdout_writer.reset(stdout_token)
                    _stderr_writer.reset(stderr_token)
        except run_mod.CancelledError:
            job.finish_if_active("cancelled", event="job_cancelled")
        except (run_mod.RunError, assemble_mod.AssembleError, voice_chain_mod.VoiceChainError) as exc:
            job.finish_if_active("failed", error=str(exc), event="job_failed", message=str(exc))
        except Exception as exc:  # pragma: no cover - defensive: never leave a job stuck "running"
            msg = f"{type(exc).__name__}: {exc}"
            job.finish_if_active("failed", error=msg, event="job_failed", message=msg)
        else:
            job.finish_if_active("done", event="job_finished")


def _plan_revision(plan_path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(plan_path).read_bytes()).hexdigest()


def _render_candidate(job: Job) -> tuple[object, Path, Path]:
    """The audited plan this render will produce, plus its plan/audio paths.

    Re-read and re-checked here rather than trusted from the request: the
    endpoint validated the same things synchronously (so the human gets a 409
    or a 422 instead of a failed job), but a render can start seconds later and
    the plan on disk is the only thing that decides what gets rendered.
    """
    part_dir = Path(job.part_dir)
    plan_path = part_dir / "plan.json"
    audio_path = Path(job.audio_path) if job.audio_path is not None else part_dir / f"{job.part_id}.clean.wav"
    if not plan_path.is_file() or not audio_path.is_file():
        raise RenderError("Run the episode first to prepare its audio and edit plan.")
    # A preview of the editor's own draft does not render the saved plan -- it
    # only borrows its source/profile/render defaults -- so a save that lands
    # between the 202 and this read must not fail it; the editor is supposed
    # to stay usable while a render runs. An export renders the saved plan,
    # and renders the revision the human asked for or nothing.
    if _plan_revision(plan_path) != job.revision and not (job.mode == "preview" and job.items is not None):
        raise RenderError("The plan changed in another session; reload the editor and render again.")
    plan = plan_mod.load_plan(plan_path)
    if job.mode == "preview":
        if job.items is not None:
            if len({item.id for item in job.items}) != len(job.items):
                raise RenderError("Edit identifiers must be unique.")
            plan = plan.model_copy(update={"items": list(job.items)})
        if job.render_settings is not None:
            plan = plan.model_copy(update={"render": job.render_settings})
    result = audit_mod.audit_plan(plan, audio_path)
    if not result.ok:
        raise RenderError("; ".join(result.errors))
    return plan, plan_path, audio_path


def _prune_previews(previews_dir: Path, keep: int = PREVIEW_RETENTION) -> list[Path]:
    """Delete all but the newest `keep` preview WAVs; returns what went."""
    try:
        files = [entry for entry in previews_dir.glob("*.wav") if entry.is_file() and not entry.is_symlink()]
    except OSError:  # pragma: no cover - defensive
        return []
    files.sort(key=lambda entry: (entry.stat().st_mtime_ns, entry.name), reverse=True)
    removed = []
    for stale in files[keep:]:
        try:
            stale.unlink()
            removed.append(stale)
        except OSError:  # pragma: no cover - a locked file must not fail the render
            pass
    return removed


def _render_result(job: Job, output_path: Path, joins: list, project_root: Path) -> dict:
    duration = 0.0
    try:
        info = ffmpeg_mod.run_ffprobe_json(output_path, job.config)
        duration = float(info.get("format", {}).get("duration") or 0.0)
    except Exception:  # pragma: no cover - a probe failure must not fail a finished render
        duration = 0.0
    try:
        relative = str(Path(output_path).resolve().relative_to(Path(project_root).resolve()))
    except (OSError, ValueError):
        relative = str(output_path)
    return {
        "mode": job.mode,
        "part": job.part_id,
        "path": relative.replace("\\", "/"),
        "url": media_mod.to_media_url(Path(project_root), Path(output_path)),
        "duration_s": round(duration, 3),
        "joins_flagged": len(splice_mod.listen_joins(joins)),
        # False when the joins carry no scores because nothing measured them:
        # `joins_flagged` is then "none known", not "none found".
        "measured": bool(job.measure),
    }


def _run_render(job: Job, project_root: Path) -> None:
    """Render a preview or an export for one part, reporting progress."""
    plan, plan_path, audio_path = _render_candidate(job)
    part_dir = Path(job.part_dir)
    job.add_event("started", stage="render", part=job.part_id)
    t0 = time.monotonic()

    def on_progress(fraction: float) -> None:
        job.progress = round(max(0.0, min(1.0, float(fraction))), 4)
        job.add_event("progress", stage="render", part=job.part_id, progress=job.progress)

    should_cancel = lambda: job.cancel_requested  # noqa: E731 - one-liner predicate

    if job.mode == "preview":
        previews = part_dir / "previews"
        previews.mkdir(parents=True, exist_ok=True)
        output_path = previews / f"{job.id}.wav"
        try:
            _rendered, joins = apply_mod.apply_plan_with_joins(
                plan, audio_path, part_dir, job.config,
                transcript=run_mod.part_transcript(part_dir),
                measure=job.measure,
                progress=on_progress, should_cancel=should_cancel, out_path=output_path,
            )
        except BaseException:
            output_path.unlink(missing_ok=True)
            raise
        _prune_previews(previews)
    else:
        # `render_part_export` renders to a scratch path and only moves it onto
        # `<part>.edited.wav` when the render is complete, so a cancel leaves
        # the previous good export (and the receipt describing it) intact; it
        # deletes its own partial. Nothing to clean up here.
        # `plan_sha256`: the receipt must name the revision this render read,
        # not whatever the editor saved while ffmpeg was running.
        output_path, joins = run_mod.render_part_export(
            part_dir, plan, audio_path, job.config, plan_path=plan_path,
            plan_sha256=job.revision,
            progress=on_progress, should_cancel=should_cancel,
        )
        _record_export_cache(job, plan_path, audio_path)

    # A cancel that lands after ffmpeg exited (the join measurement is not
    # cancellable) must still report `cancelled`: leaving `job.result` unset
    # is what the thread body reads as "the human got the stop they asked for".
    if job.cancel_requested:
        raise ffmpeg_mod.FFmpegCancelled("render cancelled")

    job.result = _render_result(job, output_path, joins, project_root)
    job.add_event("finished", stage="render", part=job.part_id, elapsed=time.monotonic() - t0)


def _record_export_cache(job: Job, plan_path: Path, clean_wav: Path) -> None:
    """Mark the `apply` stage cached, so a later `run` reuses this export.

    Without this the pipeline would re-render the identical file the next time
    the episode is run, which on a 66-minute part is several minutes of
    nothing. Written through run.py's own helpers so the key, the profile
    digest and the stage version can never drift from what `run_part` checks.

    The key is hashed from `plan.json` on disk, but the editor stays writable
    for the whole render (that is the point of rendering in a job), so a save
    that lands mid-export would key this entry to a plan that was never
    rendered -- and the next `run` would report `apply: cached` and ship the
    stale WAV. When the plan on disk is no longer the revision this job
    rendered, record nothing: a re-render costs minutes, a wrong export costs
    an episode.
    """
    part_dir = Path(job.part_dir)
    cache_path = part_dir / "stage_cache.json"
    try:
        if _plan_revision(plan_path) != job.revision:
            return
    except OSError:  # pragma: no cover - unreadable plan: nothing to key on
        return
    try:
        cache = run_mod._load_cache(cache_path)
        run_mod._record(
            cache, "apply",
            # The same two helpers `run_part` keys the stage with: the key
            # projects `splits` out (they never reach the render) and the
            # profile half is the fingerprint of the settings `apply` reads.
            run_mod._apply_cache_key(plan_path, clean_wav),
            run_mod.config_fingerprint("apply", job.config),
        )
        run_mod._save_cache(cache_path, cache)
    except OSError:  # pragma: no cover - a cache write failure must not fail the export
        pass


def _run_clips_job(job: Job) -> None:
    """Build (and optionally render) clip candidates for job.part_id, reusing
    the transcript already produced by a prior `run` job.

    Candidate generation only needs `transcript.json`; audio (clean, or the
    original source before the pipeline reaches the `clean` stage) is only
    required when `render` is requested, since that is the only step that
    actually reads samples from it.
    """
    part_dir = job.part_dir
    transcript_path = part_dir / "transcript.json"
    if not transcript_path.is_file():
        raise run_mod.RunError(f"transcript not found: {transcript_path}; run the pipeline first")
    audio_path = job.audio_path
    if job.render and (audio_path is None or not audio_path.is_file()):
        raise run_mod.RunError(f"no audio found for part {job.part_id}; run the pipeline first")

    job.add_event("started", stage="clips", part=job.part_id)
    t0 = time.monotonic()
    data = transcribe_mod.load_transcript(transcript_path)
    candidates = clips_mod.build_candidates(data, job.config)
    candidates = clips_mod.rerank_with_llm(candidates, job.config)
    if audio_path is not None and audio_path.is_file():
        source_info = probe_mod.probe_audio(audio_path, job.config)
        source = {
            "path": str(audio_path),
            "sha256": audit_mod.sha256_of_file(audio_path),
            "duration": source_info["duration"],
        }
    else:
        source = {"path": None, "sha256": None, "duration": None}
    clips_path = part_dir / "clips.json"
    clips_mod.write_clips_json(
        candidates,
        source=source,
        transcript_record={"path": str(transcript_path), "sha256": audit_mod.sha256_of_file(transcript_path)},
        keywords=(job.config.clips.keywords if job.config and job.config.clips else []),
        out_path=clips_path,
    )
    job.add_event("finished", stage="clips", part=job.part_id, elapsed=time.monotonic() - t0)

    if job.render:
        job.add_event("started", stage="render", part=job.part_id)
        t1 = time.monotonic()
        clips_dir = part_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        total = len(candidates)
        for idx, c in enumerate(candidates, start=1):
            def on_clip_progress(frac: float, clip_idx: int = idx) -> None:
                overall = ((clip_idx - 1) + frac) / total if total else frac
                job.add_event(
                    "progress", stage="render", part=job.part_id,
                    progress=overall, current=clip_idx, total=total,
                )

            clips_mod.render_clip(
                audio_path, c["start"], c["end"], clips_dir / f"{idx}.mp3", job.config,
                progress=on_clip_progress,
            )
            clips_mod.write_clip_srt(data["segments"], c["start"], c["end"], clips_dir / f"{idx}.srt")
            job.add_event(
                "progress", stage="render", part=job.part_id,
                progress=(idx / total) if total else None, current=idx, total=total,
            )
        job.add_event("finished", stage="render", part=job.part_id, elapsed=time.monotonic() - t1)
