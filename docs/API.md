# podcast-autopilot Dashboard API

FastAPI backend documentation for the podcast-autopilot dashboard. All API routes are prefixed with `/api`.
When `web/dist` exists, all other non-API routes serve static assets with an SPA `index.html` fallback.

---

## Table of Contents

- [Overview](#overview)
- [System & Health](#system--health)
  - [`GET /api/health`](#get-apihealth)
- [Uploads](#uploads)
  - [`POST /api/uploads`](#post-apiuploads)
- [Episodes](#episodes)
  - [`GET /api/episodes`](#get-apiepisodes)
  - [`POST /api/episodes`](#post-apiepisodes)
  - [`PUT /api/episodes/{id}`](#put-apiepisodesid)
  - [`GET /api/episodes/{id}`](#get-apiepisodesid)
  - [`GET /api/episodes/{id}/report`](#get-apiepisodesidreport)
  - [`POST /api/episodes/{id}/run`](#post-apiepisodesidrun)
  - [`GET /api/episodes/{id}/deliverables`](#get-apiepisodesiddeliverables)
- [Jobs & Real-time Progress](#jobs--real-time-progress)
  - [`GET /api/jobs/{id}`](#get-apijobsid)
  - [`GET /api/jobs/{id}/events`](#get-apijobsidevents)
  - [`POST /api/jobs/{id}/cancel`](#post-apijobsidcancel)
- [Part Plans & Transcripts](#part-plans--transcripts)
  - [`GET /api/episodes/{id}/parts/{part}/plan`](#get-apiepisodesidpartspartplan)
  - [`PUT /api/episodes/{id}/parts/{part}/plan`](#put-apiepisodesidpartspartplan)
  - [`POST /api/episodes/{id}/parts/{part}/plan/cuts`](#post-apiepisodesidpartspartplancuts)
  - [`POST /api/episodes/{id}/parts/{part}/plan/ai-suggest`](#post-apiepisodesidpartspartplanai-suggest)
  - [`GET /api/ai-suggest/status`](#get-apiai-suggeststatus)
  - [`POST /api/episodes/{id}/parts/{part}/editor/editorial`](#post-apiepisodesidpartsparteditoreditorial)
  - [`GET /api/episodes/{id}/parts/{part}/editor/editorial`](#get-apiepisodesidpartsparteditoreditorial)
  - [`GET /api/episodes/{id}/parts/{part}/editor/editorial/runs`](#get-apiepisodesidpartsparteditoreditorialruns)
  - [`GET /api/episodes/{id}/parts/{part}/editor/editorial/runs/{run_id}`](#get-apiepisodesidpartsparteditoreditorialrunsrun_id)
  - [`POST /api/episodes/{id}/parts/{part}/editor/autopilot`](#post-apiepisodesidpartsparteditorautopilot)
  - [`GET /api/episodes/{id}/parts/{part}/editor/autopilot`](#get-apiepisodesidpartsparteditorautopilot)
  - [`PATCH /api/episodes/{id}/parts/{part}/editor/autopilot/declined`](#patch-apiepisodesidpartsparteditorautopilotdeclined)
  - [`POST /api/episodes/{id}/parts/{part}/editor/joins`](#post-apiepisodesidpartsparteditorjoins)
  - [`POST /api/episodes/{id}/parts/{part}/editor/preview`](#post-apiepisodesidpartsparteditorpreview)
  - [`POST /api/episodes/{id}/parts/{part}/editor/export`](#post-apiepisodesidpartsparteditorexport)
  - [`GET /api/episodes/{id}/parts/{part}/cutlist`](#get-apiepisodesidpartspartcutlist)
  - [`GET /api/episodes/{id}/parts/{part}/joins`](#get-apiepisodesidpartspartjoins)
  - [`GET /api/episodes/{id}/parts/{part}/transcript`](#get-apiepisodesidpartsparttranscript)
  - [`GET /api/episodes/{id}/parts/{part}/peaks`](#get-apiepisodesidpartspartpeaks)
- [Clips](#clips)
  - [`GET /api/episodes/{id}/parts/{part}/clips`](#get-apiepisodesidpartspartclips)
  - [`POST /api/episodes/{id}/parts/{part}/clips`](#post-apiepisodesidpartspartclips)
- [Media Serving](#media-serving)
  - [`GET /api/media/{episode}/{path}`](#get-apimediaepisodepath)
- [SPA Static Serving](#spa-static-serving)

---

## Overview

- **Base URL**: `http://localhost:8765/api` (or `http://<LAN_IP>:8765/api`)
- **Port**: 8765 by default (configurable via `.\dashboard.ps1 -Port <port>`)
- **Authentication**: None (LAN-only)
- **CORS**: Same-origin when served by `dashboard.ps1` (or Vite proxy in dev)

---

## System & Health

### `GET /api/health`

Reports system dependencies, installed ffmpeg/ffprobe binaries, cached whisper models, and free disk space.

#### Response (200 OK)

```json
{
  "ffmpeg": "C:\\Users\\a8878\\AppData\\Local\\Microsoft\\WinGet\\Packages\\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\\ffmpeg-9.0.1-full_build\\bin\\ffmpeg.EXE",
  "ffprobe": "C:\\Users\\a8878\\AppData\\Local\\Microsoft\\WinGet\\Packages\\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\\ffmpeg-9.0.1-full_build\\bin\\ffprobe.EXE",
  "ffmpeg_ok": true,
  "whisper_models": {
    "small": true,
    "medium": true,
    "large-v3": false
  },
  "free_disk_gb": 633.4
}
```

---

## Uploads

### `POST /api/uploads`

Two request modes, selected by `Content-Type`.

**Multipart** (`multipart/form-data`): stores a new audio file under `media/<episode>/<original name>`.
- `file` *(required)*: the audio file. Extension must be one of `.wav`, `.mp3`, `.flac`, `.m4a` (case-insensitive); anything else is rejected with `415`.
- `episode` *(optional form field)*: subdirectory name under `media/` (defaults to `_uploads`). Sanitized to its base name only (no path traversal).

**JSON** (`application/json`): registers an existing local file without copying it.
```json
{ "path": "C:\\Users\\me\\Desktop\\podcast\\raw-take.wav" }
```
`path` must be absolute and must already exist on this machine.

Both modes probe the resulting file with `probe_mod.probe_audio` and return the same shape. The returned `path` is always absolute, so it can be passed straight into `parts` on `POST /api/episodes` (episode manifests resolve relative part paths against the manifest's own directory, so an absolute path is the only form that works regardless of where the part physically lives).

#### Response (200 OK)

```json
{
  "path": "C:\\Users\\a8878\\OneDrive\\桌面\\podcast-autopilot\\media\\my-episode\\raw-take.wav",
  "duration": 2431.7,
  "sr": 44100,
  "channels": 1
}
```

#### Error Responses
- `422 Unprocessable Entity`: missing `file`/`path`, or a JSON `path` that is not absolute.
- `404 Not Found`: JSON `path` does not exist.
- `415 Unsupported Media Type`: multipart upload has a disallowed extension, or the stored/registered file fails to probe as audio.

---

## Episodes

### `GET /api/episodes`

Lists all manifests discovered under `episodes/*.yaml` (real user episodes) and `examples/*.yaml` (bundled fixtures). If an ID exists in both, the one from `episodes/` takes precedence.

#### Response (200 OK)

```json
[
  {
    "id": "episode.example",
    "path": "examples\\episode.example.yaml",
    "example": true,
    "title": "Episode 3",
    "episode": 3,
    "parts": [
      "example-part-1.wav",
      "example-part-2.wav"
    ],
    "error": null,
    "status": "done",
    "last_run_time": 1788623041.63,
    "final_mp3": "out\\episode.example\\ep03\\ep03.mp3",
    "duration": 40.5,
    "lufs": -16.41,
    "job_id": null
  },
  {
    "id": "ep3.local",
    "path": "examples\\ep3.local.yaml",
    "example": true,
    "title": "Episode 3",
    "episode": 3,
    "parts": [
      "C:\\Users\\a8878\\OneDrive\\桌面\\podcast\\EP3-1.wav",
      "C:\\Users\\a8878\\OneDrive\\桌面\\podcast\\EP3-2.wav"
    ],
    "error": null,
    "status": "needs-review",
    "last_run_time": 1788617652.55,
    "final_mp3": "out\\ep3.local\\ep03\\ep03.mp3",
    "duration": 2426.98,
    "lufs": -17.46,
    "job_id": null
  }
]
```

#### Status Values
- `never-run`: No outputs exist yet for this episode manifest.
- `running`: A background job is currently queued or executing for this episode.
- `needs-review`: Pipeline finished with disabled filler or repeat proposals requiring human review.
- `done`: Pipeline completed without unreviewed filler or repeat items.
- `failed`: Pipeline run failed or was interrupted.
- `invalid`: Manifest YAML could not be loaded or parsed.

---

### `POST /api/episodes`

Creates a new episode manifest at `episodes/<slug>.yaml`, where `<slug>` is derived from `title` and `episode`
(e.g. `"Deep Dive" episode 3` → `deep-dive-ep03`). Body mirrors `assemble_mod.EpisodeManifest`
(`title`, `episode`, `parts[]`, `intro`, `outro`, `bgm`, `chapters[]`, `tags`); `parts` entries are typically the
absolute paths returned by `POST /api/uploads`.

Every part must already exist and probe as audio; every chapter's `start` must fall strictly before the
sum of the parts' durations (an approximation used only at creation time — the real bound, including
intro/outro/bgm, is enforced again at assembly).

#### Request Body

```json
{
  "title": "Deep Dive",
  "episode": 3,
  "parts": ["C:\\Users\\a8878\\OneDrive\\桌面\\podcast-autopilot\\media\\my-episode\\raw-take.wav"],
  "chapters": [{ "start": "00:00", "title": "Intro" }]
}
```

#### Response (200 OK)

```json
{ "id": "deep-dive-ep03", "path": "episodes\\deep-dive-ep03.yaml" }
```

#### Error Responses
- `422 Unprocessable Entity`: body fails `EpisodeManifest` validation, a part does not exist/probe, or a
  chapter starts at or after the parts' total duration.
- `409 Conflict`: an episode with the same id already exists (in `episodes/` or `examples/`).

---

### `PUT /api/episodes/{id}`

Updates only `chapters` and `tags` on an existing **real** (non-bundled) episode manifest; `title`,
`episode` and `parts` cannot be changed once created. Chapters are re-validated against the parts'
total duration exactly as in `POST /api/episodes`.

#### Request Body

```json
{
  "chapters": [{ "start": "00:00", "title": "Intro" }, { "start": "05:00", "title": "Main topic" }],
  "tags": { "artist": "Me", "album": "My Podcast" }
}
```

#### Response (200 OK)

```json
{ "id": "deep-dive-ep03", "path": "episodes\\deep-dive-ep03.yaml" }
```

#### Error Responses
- `400 Bad Request`: `{id}` is a bundled example manifest (`examples/*.yaml`), which is read-only.
- `404 Not Found`: episode not found.
- `422 Unprocessable Entity`: manifest invalid, or a chapter starts at or after the parts' total duration.

---

### `GET /api/episodes/{id}`

Returns full episode detail, including per-part stage tables parsed from `RUN_REPORT.md`, disabled filler proposals, assembly outcomes, and the CLI reapply command.

#### Response (200 OK)

```json
{
  "id": "episode.example",
  "path": "examples\\episode.example.yaml",
  "example": true,
  "title": "Episode 3",
  "episode": 3,
  "parts": [
    "example-part-1.wav",
    "example-part-2.wav"
  ],
  "error": null,
  "status": "done",
  "last_run_time": 1788623041.63,
  "final_mp3": "out\\episode.example\\ep03\\ep03.mp3",
  "duration": 40.5,
  "lufs": -16.41,
  "job_id": null,
  "report_available": true,
  "parts_detail": [
    {
      "stem": "example-part-1",
      "source": "examples\\example-part-1.wav",
      "loudness_before": "-23.00 LUFS",
      "loudness_after": "-16.00 LUFS",
      "seconds_removed": 1.25,
      "transcript": "out\\episode.example\\parts\\example-part-1\\transcript.json",
      "plan": "out\\episode.example\\parts\\example-part-1\\plan.json",
      "stages": [
        { "name": "probe", "status": "ran", "elapsed": 0.05 },
        { "name": "clean", "status": "ran", "elapsed": 0.42 },
        { "name": "plan-pauses", "status": "ran", "elapsed": 0.12 },
        { "name": "transcribe", "status": "ran", "elapsed": 1.85 },
        { "name": "plan-fillers", "status": "ran", "elapsed": 0.18 },
        { "name": "plan-repeats", "status": "ran", "elapsed": 0.05 },
        { "name": "autopilot", "status": "ran", "elapsed": 0.02 },
        { "name": "audit", "status": "ran", "elapsed": 0.04 },
        { "name": "apply", "status": "ran", "elapsed": 0.35 }
      ],
      "disabled_filler_proposals": [
        {
          "id": "filler-12",
          "start": 14.52,
          "end": 14.98,
          "reason": "confidence below threshold"
        }
      ]
    }
  ],
  "assembly": {
    "status": "ran",
    "output": "out\\episode.example\\ep03\\ep03.mp3",
    "receipt": "out\\episode.example\\ep03\\receipt.json",
    "duration": 40.5,
    "loudness": "-16.41 LUFS"
  },
  "reapply_command": "python -m podcast_autopilot run examples\\episode.example.yaml --profile default"
}
```

#### Error Responses
- `404 Not Found`: Episode with ID `{id}` not found.

---

### `DELETE /api/episodes/{id}`

Deletes an episode: its manifest (`episodes/{id}.yaml`), generated output (`out/{id}/`), and uploaded media (`media/{id}/`). Irreversible.

#### Response (200 OK)

```json
{ "ok": true }
```

#### Error Responses
- `400 Bad Request`: `{id}` is a bundled example manifest (`examples/*.yaml`), which cannot be deleted.
- `404 Not Found`: Episode with ID `{id}` not found.
- `409 Conflict`: A job is currently running for this episode; cancel it first.

---

### `GET /api/episodes/{id}/report`

Returns the raw markdown contents of `RUN_REPORT.md` (`text/plain; charset=utf-8`).

#### Response (200 OK)

```markdown
# Run Report: episode.example

- Generated: 2026-09-06T00:54:01.123456+00:00
- Episode manifest: `examples\episode.example.yaml`
- Profile: `default` (built-in defaults)

## Part: example-part-1
...
```

#### Error Responses
- `404 Not Found`: Report does not exist (run has not been executed yet).

---

### `POST /api/episodes/{id}/run`

Enqueues a background pipeline execution job for episode `{id}`. Jobs are strictly serialized in a single background worker thread. Stdout and stderr are captured to `out/{id}/dashboard-job-{job_id}.log`.

#### Request Body

```json
{
  "profile": "default",
  "model": "small",
  "force": false,
  "skip": ["probe", "clean"]
}
```

- `profile` *(string, optional, default: "default")*: Profile name matching `profiles/<profile>.yaml` or built-in defaults.
- `model` *(string, optional)*: Whisper model size (`"small"`, `"medium"`, or `"large-v3"`). If omitted, uses profile default.
- `force` *(boolean, optional, default: false)*: Force re-execution of cached stages.
- `skip` *(array of strings, optional)*: List of stages to skip (`"probe"`, `"clean"`, `"plan-pauses"`, `"transcribe"`, `"plan-fillers"`, `"plan-repeats"`, `"autopilot"`, `"audit"`, `"apply"`, `"assemble"`).

#### Response (200 OK)

```json
{
  "id": "4a7b9c1d2e3f",
  "episode_id": "episode.example",
  "profile": "default",
  "model": "small",
  "force": false,
  "skip": ["probe", "clean"],
  "status": "queued",
  "error": null,
  "created_at": 1788624000.12,
  "started_at": null,
  "finished_at": null,
  "log_path": null,
  "event_count": 0
}
```

#### Error Responses
- `404 Not Found`: Episode not found.
- `422 Unprocessable Entity`: Unknown skip stages or invalid model size.

---

### `GET /api/episodes/{id}/deliverables`

Lists every finished output for an episode, each as a `/api/media/...` URL (or `null` if that output
does not exist yet).

#### Response (200 OK)

```json
{
  "final_mp3": "/api/media/episode.example/ep03/ep03.mp3",
  "chapters_json": "/api/media/episode.example/ep03/chapters.json",
  "receipt": "/api/media/episode.example/ep03/receipt.json",
  "parts": [
    {
      "part": "example-part-1",
      "edited_wav": "/api/media/episode.example/parts/example-part-1/example-part-1.edited.wav",
      "clips": [
        {
          "mp3": "/api/media/episode.example/parts/example-part-1/clips/1.mp3",
          "srt": "/api/media/episode.example/parts/example-part-1/clips/1.srt"
        }
      ]
    }
  ]
}
```

#### Error Responses
- `404 Not Found`: Episode not found.
- `422 Unprocessable Entity`: Manifest invalid.

---

## Jobs & Real-time Progress

### `GET /api/jobs/{id}`

Returns the status and metadata for job `{id}`.

#### Response (200 OK)

```json
{
  "id": "4a7b9c1d2e3f",
  "episode_id": "episode.example",
  "profile": "default",
  "model": "small",
  "force": false,
  "skip": [],
  "status": "running",
  "error": null,
  "created_at": 1788624000.12,
  "started_at": 1788624000.15,
  "finished_at": null,
  "log_path": "out\\episode.example\\dashboard-job-4a7b9c1d2e3f.log",
  "event_count": 14
}
```

#### Job Statuses
- `queued`: Waiting for previous job to finish.
- `running`: Currently executing.
- `done`: Completed successfully.
- `failed`: Failed with error (see `error` field).
- `cancelled`: Aborted by user cancel request.

#### Render jobs (`kind: "render"`)

A job started by `.../editor/preview` (async) or `.../editor/export` carries
`kind: "render"` plus two extra fields, and gains a `result` object once it is
`done`:

| Field | Type | Notes |
|---|---|---|
| `kind` | `"render"` | Distinguishes it from `run` and `clips` jobs. |
| `mode` | `"preview"` \| `"export"` | Which render this is. |
| `progress` | number \| null | 0..1 fraction, also emitted as SSE `progress` events. |
| `result` | object | **Present only when `status` is `done`.** |

```json
{
  "id": "9f2c81aa40bd",
  "kind": "render",
  "mode": "preview",
  "part_id": "EP5",
  "status": "done",
  "progress": 1.0,
  "result": {
    "mode": "preview",
    "part": "EP5",
    "path": "out/ep5-ep09/parts/EP5/previews/9f2c81aa40bd.wav",
    "url": "/api/media/ep5-ep09/parts/EP5/previews/9f2c81aa40bd.wav",
    "duration_s": 3894.21,
    "joins_flagged": 3
  }
}
```

- `path` is project-relative; `url` is a media URL that supports `Range`, so an
  `<audio>` element can seek without downloading the file.
- `joins_flagged` is how many joins the splice engine flagged for a listen.
- Cancelling a render job kills the ffmpeg process tree and removes the partial
  output file; the job ends as `cancelled`. An export renders to a scratch path
  and is only moved onto `<part>.edited.wav` when it is complete, so a cancel
  leaves the previous export -- and the `receipt.json` describing it -- intact.
  A cancel that arrives after ffmpeg has already exited (the join measurement
  is not interruptible) still ends the job as `cancelled` with no `result`.
- Render jobs do **not** block the editor: `GET`/`PUT .../editor`, the cut list
  and QC all keep working while one runs. They do exclude a `run` or `clips`
  job for the same episode (and vice versa), and only one render per part may
  be in flight at a time.

---

### `GET /api/jobs/{id}/events`

Streams real-time Server-Sent Events (SSE) for the job until it reaches a terminal status (`done`, `failed`, or `cancelled`).
Content type: `text/event-stream`.

Each SSE message has the format:
```
id: <seq>
event: <event_type>
data: <json_payload>
```

#### Event Types
- `job_started`
- `started` (stage started)
- `finished` (stage finished with elapsed duration)
- `cached` (stage hit cache)
- `skipped` (stage skipped)
- `log` (captured stdout/stderr line)
- `job_finished`
- `job_failed`
- `job_cancelled`

#### SSE Data Payload Example

```json
{
  "seq": 3,
  "event": "started",
  "stage": "transcribe",
  "part": "example-part-1",
  "elapsed": 0.0,
  "message": "",
  "ts": 1788624002.45
}
```

```json
{
  "seq": 4,
  "event": "finished",
  "stage": "transcribe",
  "part": "example-part-1",
  "elapsed": 2.14,
  "message": "",
  "ts": 1788624004.59
}
```

```json
{
  "seq": 5,
  "event": "log",
  "stage": null,
  "part": null,
  "elapsed": 0.0,
  "message": "[transcribe] Transcribing example-part-1 (small)...",
  "ts": 1788624002.50
}
```

---

### `POST /api/jobs/{id}/cancel`

Signals job `{id}` to cancel. For a `run`/`clips` job cancellation is evaluated
before the start of the next stage; if queued, it is marked cancelled
immediately. For a `render` job the ffmpeg process tree is killed within ~100 ms
and the partial output file is deleted.

#### Response (200 OK)

```json
{
  "id": "4a7b9c1d2e3f",
  "episode_id": "episode.example",
  "profile": "default",
  "model": "small",
  "force": false,
  "skip": [],
  "status": "cancelled",
  "error": null,
  "created_at": 1788624000.12,
  "started_at": 1788624000.15,
  "finished_at": 1788624005.10,
  "log_path": "out\\episode.example\\dashboard-job-4a7b9c1d2e3f.log",
  "event_count": 8
}
```

#### Error Responses
- `404 Not Found`: Job `{id}` not found.

---

## Part Plans & Transcripts

### `GET /api/episodes/{id}/parts/{part}/plan`

Returns the `plan.json` for a given part under `out/{id}/parts/{part}/plan.json`.

#### Response (200 OK)

```json
{
  "version": 1,
  "source_duration": 40.5,
  "items": [
    {
      "id": "keep-0",
      "kind": "keep",
      "start": 0.0,
      "end": 5.2,
      "reason": "speech",
      "enabled": true
    },
    {
      "id": "pause-1",
      "kind": "cut",
      "start": 5.2,
      "end": 7.0,
      "reason": "pause",
      "enabled": true
    },
    {
      "id": "filler-2",
      "kind": "filler",
      "start": 12.3,
      "end": 12.8,
      "reason": "filler:那個",
      "enabled": false
    },
    {
      "id": "repeat-0001",
      "kind": "repeat",
      "start": 18.2,
      "end": 21.0,
      "reason": "repeat:0.85",
      "enabled": false
    }
  ]
}
```

#### `PlanItem` Schema & Supported `kind` Values

Each entry in `items` represents an edit directive or proposal:
- `keep`: Audio span retained in final render. Part of the base partition.
- `cut`: Cut span excluded from render (e.g. `reason: "pause"` from pause detector, or `reason: "manual"` from manual cut endpoint).
- `fade`: Crossfade boundary span.
- `filler`: Automatic hesitation sound proposal (`enabled: false` by default). Nested inside a containing `keep` span.
- `repeat`: Automatic retake / duplicated speech proposal (`enabled: false` by default). Detected by character 4-gram Jaccard similarity across adjacent speech segments and nested inside a containing `keep` span. Appears directly in this same `GET /api/episodes/{id}/parts/{part}/plan` response alongside `filler` and `clip` items (not a new or separate endpoint).
- `clip`: Candidate social media teaser window (`enabled: false` by default, informational, does not modify audio output).

Optional `PlanItem` fields (all omitted from `plan.json` when they hold their
default, so an older plan round-trips byte-identically):

| Field | Type | Applies to | Meaning |
|---|---|---|---|
| `gain_db` / `fade_in_s` / `fade_out_s` | number | `keep` | Clip gain and clip fades. |
| `confidence` | number | `filler`, `repeat` | Detector confidence. |
| `splice` | object | any join kind | Per-item override of the profile `splice:` policy. |
| `mode` | `"cut"` \| `"mute"` | `cut`, `filler`, `repeat` | Default `"cut"`. |

`mode: "mute"` keeps the span's **duration** in the output and replaces its
audio with room tone (looped from the quietest window in the file, faded 5 ms
in and out; `volume=0` when the file has no quiet window). Consequences:

- A mute removes no time, so it is **not** charged against
  `profile.max_removed_fraction`. Enabled mutes have their own ceiling at the
  same fraction, refused with `enabled mutes silence NN% of source; limit is < NN%`.
- A mute overlapping an enabled `protect` region is still refused.
- A muted span creates no join, but it is listed in the joins output with its
  `kind` suffixed `-mute` and `gap_source: "mute"`.

#### Error Responses
- `404 Not Found`: Episode, part, or `plan.json` not found.

---

### `PUT /api/episodes/{id}/parts/{part}/plan`

Updates the `enabled` flags for items in `plan.json`. Validates the updated plan with `audit_mod.audit_plan` against `{part}.clean.wav`.
The file is saved **only** if the audit passes. If the audit fails (e.g. enabling cuts would remove more than `max_removed_fraction` of audio or overlaps an invalid span), the original `plan.json` is left unmodified and status code 422 is returned.

#### Request Body

```json
[
  {
    "id": "filler-2",
    "enabled": true
  },
  {
    "id": "repeat-0001",
    "enabled": true
  }
]
```

#### Response (200 OK - Audit Passed)

```json
{
  "ok": true,
  "seconds_removed": 2.3,
  "coverage_ratio": 1.0
}
```

#### Error Responses (422 Unprocessable Entity - Audit Failed)

```json
{
  "ok": false,
  "errors": [
    "item filler-99 overlaps with keep-0 [0.00s - 5.20s]"
  ]
}
```

---

### `POST /api/episodes/{id}/parts/{part}/plan/cuts`

Adds a human-drawn cut to `plan.json` -- the only way to remove audio the automatic pause/filler detectors did not
flag (an off-topic tangent, a mistake to redo). Any existing `keep` item the new range overlaps is trimmed or split
so the plan stays a non-overlapping partition; an existing `cut`/`fade` item in the way is left alone and reported
as a conflict. Validated with the same `audit_mod.audit_plan` gate as `PUT .../plan`, and saved only if it passes.

#### Request Body

```json
{ "start": 12.4, "end": 18.9, "reason": "off-topic tangent" }
```

`reason` is optional (defaults to `"manual"`).

#### Response (200 OK)

```json
{ "ok": true, "id": "manual-0001", "seconds_removed": 8.6, "coverage_ratio": 0.98 }
```

#### Error Responses
- `404 Not Found`: `plan.json` or the part's clean audio not found.
- `422 Unprocessable Entity`: `end <= start`, or the audit rejected the result (`{"ok": false, "errors": [...]}`).

---

### `POST /api/episodes/{id}/parts/{part}/plan/ai-suggest`

Asks a locally installed AI CLI (configured via `ai_suggest.command` in the profile, e.g. `["claude", "-p"]`) to
review the part's transcript and propose additional cuts -- redundant retakes, off-topic tangents -- the same
categories a human would look for manually. Every candidate is validated with `audit_mod.audit_plan` against the
*current* `plan.json` and returned for review; **`plan.json` is never written by this endpoint**. Accept a
suggestion by calling `POST .../plan/cuts` with its `start`/`end`/`reason`.

The candidates are archived under `ai-suggestions/<fingerprint>.json`, which the Queue and `autopilot` read. This
run replaces the previous quick pass's entries there and nothing else: candidates published by the editorial pass
(`origin: "editorial"`) survive, because only another paid editorial run could produce them again. Each archived
candidate carries its own `provenance` block naming the run that proposed it.

#### Request Body

```json
{ "profile": "default" }
```

#### Response (200 OK)

```json
{
  "ok": true,
  "suggestions": [
    { "start": 42.0, "end": 47.5, "reason": "redundant retake of the intro", "valid": true, "errors": [] },
    { "start": 90.0, "end": 95.0, "reason": "off-topic tangent", "valid": false, "errors": ["item ... overlaps with keep-0"] }
  ]
}
```

#### Error Responses
- `400 Bad Request`: `ai_suggest.command` is not set for the resolved profile, or the profile's `ai_suggest` config is malformed (e.g. `command` is a string instead of an argv list).
- `404 Not Found`: `plan.json`, `transcript.json`, or the part's clean audio not found.
- `502 Bad Gateway`: the configured CLI was not found, timed out, exited non-zero, or did not reply with a JSON array.

---

### `GET /api/ai-suggest/status`

Read-only check of whether `ai_suggest` is usable for a profile, meant to be called *before* sending a transcript
so the UI can distinguish "not set up" from "set up but broken" from "ready." Never shells out to the configured
CLI: it cannot confirm the CLI is authenticated or that inference will actually succeed, only that the profile
config resolves, `ai_suggest.command` is set and well-formed, and that command's executable can be located.

#### Query Parameters
- `profile` (optional, default `"default"`): resolved the same way as other endpoints' `profile` field, but
  relative to the server's project root rather than its working directory, and rejected outright if it isn't a
  plain filename-safe segment (no `/`, `..`, etc.) rather than silently falling back to built-in defaults.

#### Response (200 OK)

```json
{
  "profile": "default",
  "profile_config_found": true,
  "configured": true,
  "executable_available": true,
  "reasons": []
}
```

`reasons` is a list of actionable, human-readable strings explaining any gap (e.g. no profile file found for that
name, `ai_suggest.command` unset, the config is malformed, or the configured executable isn't on `PATH`). The
response never includes the full configured command (only, when relevant, its executable name in a `reasons`
string) or anything about authentication -- a passing `executable_available` is not proof the CLI is logged in.

#### Error Responses
- `400 Bad Request`: `profile` is not a valid profile name (contains a path separator, is `.`/`..`, or is empty).

---

### `POST /api/episodes/{id}/parts/{part}/editor/editorial`

Runs the **editorial pass**: the configured proposer reads the part's whole transcript once and returns a typed
mark list (`cut`, `tighten`, `keep`, `chapter`, `flag`) plus a summary and a structure outline. Takes the episode
edit lock and checks `revision` first, because the derived candidates are audited against the plan on disk.
**`plan.json` is never written by this endpoint**, on success or on failure: `cut`/`tighten` marks become
audited, reviewed candidates in the part's AI-suggestion archive (the same file the Queue and `autopilot`
already read), `keep` marks become *disabled* `protect` proposals, and chapters/flags/structure are stored for a
human to act on. Nothing is applied automatically.

The proposer is `ai_suggest.command` (an argv list) or, when that is unset, the built-in adapter named by
`ai_suggest.proposer` (`claude` | `codex` | `antigravity`); `command` wins when both are set. Configured
reviewers vote on the derived candidates exactly as they do for `plan/ai-suggest`.

#### Request Body

```json
{ "revision": "<sha256 of the current plan.json>", "profile": "default", "style": "natural" }
```

`style` is `minimal` (only clear mistakes and retakes), `natural` (default; also tangents, long pauses and
redundant restatements) or `tight` (aggressive trimming for a shorter show).

#### Response (200 OK)

```json
{
  "run_id": "<sha256 of this run record>",
  "ok": true,
  "schema": "podcast-autopilot.editorial-run/v1",
  "style": "natural",
  "summary": "Two people talk about careers in science and technology.",
  "structure": [{"start": 0.0, "end": 312.5, "title": "Intro and guest"}],
  "marks": [
    {"kind": "cut", "start": 1302.15, "end": 1308.01, "reason": "abandoned sentence", "severity": 2,
     "rules": ["start snapped -0.120s to a word edge"]},
    {"kind": "tighten", "start": 2210.0, "end": 2214.8, "reason": "4.8 s pause", "severity": 1,
     "target_ms": 600, "rules": ["unsnapped"]}
  ],
  "chapters": [{"start": 312.5, "title": "Careers in S&T", "reason": "topic changes to careers"}],
  "flags": [{"start": 2400.0, "end": 2406.0, "reason": "claims a 40% figure; verify", "severity": 1}],
  "protect": [{"id": "protect-ed-0003", "kind": "protect", "start": 1800.2, "end": 1846.0,
               "reason": "the strongest story", "enabled": false, "severity": 3}],
  "candidates": [
    {"start": 1302.15, "end": 1308.01, "reason": "abandoned sentence", "origin": "editorial",
     "severity": 2, "mark_kind": "cut", "valid": true, "errors": [],
     "consensus": "approved", "reviews": [{"provider": "claude", "decision": "approve", "reason": "..."}]}
  ],
  "dropped": [{"mark": {"kind": "cut", "start": 99999}, "reason": "span is outside [0, 3600.000]"}],
  "source_hash": "<sha256 of the part's clean audio>",
  "provenance": {"schema": "podcast-autopilot.ai-run/v1", "style": "natural", "evidence": "transcript-only",
                 "proposer": {"mode": "command", "provider": null, "model": null, "identity_verified": false}}
}
```

Validation is fail closed and never loses a run: a mark with a non-finite or out-of-range time, an unknown
`kind`, a severity outside 1-3, a `tighten` without a positive `target_ms`, or any string over 500 characters is
dropped into `dropped` with a reason, and at most 200 marks are kept. A dropped mark is stored as a normalised
copy -- known keys only, strings capped at 500 characters, a non-finite number as `null` -- so the record stays
within the documented caps and can always be archived. The reply itself is refused (`502`) if it contains a
`NaN` / `Infinity` / `-Infinity` literal: `json.loads` accepts them, JSON does not define them and no record can
hold them. Every surviving boundary is snapped to the nearest transcript word edge within 0.5 s (starts to word
starts, ends to word ends), never onto an edge outside `[0, duration]`; a mark with no edge in reach keeps its
times and carries the rule `unsnapped`. A `tighten` mark becomes cuts that remove **only** the excess of each
silent run beyond `target_ms` -- silence is detected at `splice.silence_db`, down to the shortest run that could
still yield a cut, not with the pause detector's own policy -- and a span with no silence that long is dropped
with a reason naming the threshold that looked (`no silence below -36.5 dBFS longer than 500 ms inside the
span`). `splice.silence_db` may be relative (`"-20LU"`, the default: 20 LU below the file's integrated loudness,
so -36.5 dBFS on a cleaned -16.5 LUFS part) or absolute (`-45`, `"-45dB"`); it is resolved once per run, against one
loudness measurement of the part, and the resolved dBFS value is what the scan and the dropped reason both use.

`cut` and `tighten` candidates are also published into the shared `ai-suggestions` archive the Queue and
`autopilot` read. That archive is **merged, never replaced**: the editorial pass adds to whatever the quick
`POST .../plan/ai-suggest` pass already proposed for the same fingerprint, and a quick pass replaces only its own
previous output (entries with no `origin`), so neither producer can delete the other's candidates. Each archived
candidate carries its own `provenance` block naming the run that proposed it; the record-level `provenance`
describes only the run that wrote last.

#### Error Responses
- `400 Bad Request`: no proposer is configured for the profile (`ai_suggest.command` and `ai_suggest.proposer`
  both unset), or the profile's `ai_suggest` / `autopilot` / `splice` block is malformed.
- `404 Not Found`: `plan.json`, `transcript.json` or the part's clean audio is missing.
- `409 Conflict`: `revision` is stale, or the audio/transcript/plan changed while inference was running.
- `502 Bad Gateway`: the proposer was not found, timed out, exited non-zero, or did not reply with a JSON object
  (a `NaN` / `Infinity` / `-Infinity` literal anywhere in the reply counts as not a JSON object).

`plan.json` is byte-identical before and after every one of these.

---

### `GET /api/episodes/{id}/parts/{part}/editor/editorial`

The latest editorial run for the current (source audio, transcript, profile) fingerprint, or `404` when there is
none. Read-only and does **not** take the edit lock. Query parameter `profile` (default `"default"`).
Re-transcribing the part hides the previous family rather than mixing it with marks made about other words.

### `GET /api/episodes/{id}/parts/{part}/editor/editorial/runs`

Immutable run history for that fingerprint, newest first, paginated at 20 (`?offset=`, `?profile=`). Each row is
`{"id", "readable", "provenance", "style", "mark_count", "candidate_count"}`; a record whose content hash no
longer matches its filename is listed with `"readable": false` rather than hidden.

### `GET /api/episodes/{id}/parts/{part}/editor/editorial/runs/{run_id}`

One archived run, verified against the sha256 that names it. `404` when the id is unknown for the current
fingerprint, `422` when the record is damaged or the id is not a 64-character hex digest.

---

### `POST /api/episodes/{id}/parts/{part}/editor/autopilot`

Tiers every proposal in the part's plan into `auto` / `review` / `rejected` under the profile's `autopilot:`
policy (see `docs/AUTOPILOT-SPEC.md`), saves the resulting plan through the editor's archive-then-replace path
and writes `out/{id}/parts/{part}/autopilot.json`. Takes the episode edit lock. Nothing is written unless the
resulting plan passes `audit_plan`, and the engine never turns an `enabled: true` item off.

`run_ai: false` (the default) reuses the AI suggestions already archived for the current
source/transcript/profile fingerprint, so the button never spends an AI call. `run_ai: true` runs the proposer
and the reviewer CLIs through the same helper the Review page uses.

#### Request Body

```json
{ "revision": "<sha256 of the current plan.json>", "profile": "default", "run_ai": false }
```

#### Response (200 OK)

```json
{
  "plan": { "schema": "podcast-autopilot.edit-plan/v1", "items": [] },
  "revision": "<sha256 of the new plan.json>",
  "autopilot": {
    "schema": "podcast-autopilot.autopilot/v1",
    "created": "2026-09-11T12:00:00+00:00",
    "mode": "assist",
    "source_sha256": "...",
    "policy": {"mode": "assist", "filler_min_probability": 0.85, "repeat_min_similarity": 0.85,
               "ai_max_cut_s": 20.0, "ai_require_unanimous": true},
    "decisions": [
      {"item_id": "filler-0003", "kind": "filler", "start": 12.31, "end": 12.62,
       "reason": "filler:嗯 p=0.91", "confidence": 0.91, "tier": "auto",
       "rules": ["confidence 0.91 >= 0.85"], "consensus": null, "reviews": [],
       "origin": null, "severity": null}
    ],
    "declined": ["filler-0007"],
    "summary": {"auto": 1, "review": 0, "rejected": 0, "seconds_auto": 0.31,
                "seconds_review": 0.0, "removed_fraction": 0.003, "limit_fraction": 0.25}
  }
}
```

`item_id` is `null` for a candidate the engine refused before it reached the plan (it overlapped protected
audio or an existing cut); such a decision is identified by its `start`/`end` range.

`origin` is `"editorial"` for a candidate that came from the editorial pass (`null` otherwise) and `severity` is
that mark's 1-3 rating. Both are reported so the Queue can label the row; neither is an input to any tiering
rule -- a model-supplied severity must never widen what a machine may enable on its own. Editorial candidates
are otherwise tiered exactly like `ai-suggest` ones: `assist` keeps them in the human queue, and `full` enables
one only when the reviewers unanimously approved it with actual votes.

#### Error Responses
- `400 Bad Request`: `autopilot.mode` is `off` for the profile, the profile's `autopilot`/`ai_suggest` block is
  invalid, or `run_ai: true` without `ai_suggest.command` configured.
- `404 Not Found`: the part, its `plan.json`/clean audio, or (with `run_ai: true`) `transcript.json` is missing.
- `409 Conflict`: `revision` is not the current plan revision; nothing was saved.
- `422 Unprocessable Entity`: the tiered plan would fail `audit_plan`; `plan.json` is left byte-identical.
- `500 Internal Server Error`: the plan was saved but `autopilot.json` could not be written.
- `502 Bad Gateway`: with `run_ai: true`, the configured AI CLI failed (same conditions as `plan/ai-suggest`).

---

### `GET /api/episodes/{id}/parts/{part}/editor/autopilot`

Returns the latest autopilot record for the part, exactly as stored. Read-only and lock-free, so the Queue tab
can fetch it while a pipeline job is running. Records written before declines were persisted are returned with
`"declined": []`.

#### Response (200 OK)

The `autopilot` object shown above.

#### Error Responses
- `404 Not Found`: no autopilot run has been recorded for this part yet (or the record is unreadable, of a
  foreign schema, or a symbolic link).

---

### `PATCH /api/episodes/{id}/parts/{part}/editor/autopilot/declined`

Replaces the part's declined set -- the candidates the human skipped in the Queue. Durable on purpose: a later
`autopilot` run (from this endpoint, the CLI or the `run` stage) tiers a declined candidate no higher than
`review`, with the rule `declined by human`, so a `plan-fillers` rerun cannot re-enable a refusal. Takes the
episode edit lock, but writes only `autopilot.json` -- `plan.json` is never touched, so skipping is safe with
an unsaved draft open. When no record exists yet a minimal, zeroed one is created to hold the list.

Each entry is either a plan item id or the range key `ai:<start>-<end>` (seconds, three decimals) of a
candidate that never became an item. At most 20000 entries; the stored list is de-duplicated and sorted.

#### Request Body

```json
{ "revision": "<sha256 of the current plan.json>", "declined": ["filler-0007", "ai:12.310-12.620"] }
```

#### Response (200 OK)

The full updated `autopilot` record (same shape as `GET`).

#### Error Responses
- `404 Not Found`: the part or its `plan.json`/clean audio is missing.
- `409 Conflict`: `revision` is not the current plan revision; nothing was written.
- `422 Unprocessable Entity`: an entry is neither a plan item id nor an `ai:<start>-<end>` range, or the list
  exceeds 20000 entries.
- `500 Internal Server Error`: the record could not be written.

---

### `POST /api/episodes/{id}/parts/{part}/editor/joins`

What the splice engine would do to this draft's enabled cuts, **without rendering anything**. Same gate as
`preview`: the episode edit lock, a revision check and a full `audit_plan` pass, so join decisions can never be
shown for a draft that would not render. `score` is always `null` here -- a score is measured on a rendered
file (see `GET .../joins`).

Boundaries are refined only into silence or a breath, never into a kept word (with a transcript), a protected
region, or past `profile.max_removed_fraction`. `rules` explains every decision in order, and is meant to be
shown to the human verbatim. See `docs/SPLICE-EDITORIAL-SPEC.md` and the `splice:` block in
`profiles/default.example.yaml`.

#### Request Body

```json
{ "revision": "<sha256 of the current plan.json>", "items": [ ...plan items... ], "render": { "crossfade_ms": 20 } }
```

#### Response (200 OK)

```json
{
  "joins": [
    {
      "cut_id": "manual", "kind": "cut",
      "requested": [2.25, 2.35], "refined": [2.01, 2.41],
      "gap_ms": 200.0, "gap_source": "natural",
      "crossfade_ms": 5.0, "curve": "tri",
      "breath": "none_found",
      "rules": ["start snapped -60 ms to silence", "end snapped +60 ms to silence",
                "gap trimmed 180 ms toward the 200 ms target"],
      "score": null, "flags": [],
      "room_tone_start": null, "output_time": null
    }
  ],
  "splice": { "enabled": true, "config_hash": "<sha256 of the effective splice policy>" }
}
```

`kind` is `cut`, `filler` or `repeat`; `gap_source` is `natural`, `room_tone` or `none`; `breath` is
`kept_left`, `kept_right`, `none_found` or `ignored`. `flags` are drawn from `level_jump`, `click`,
`gap_too_short` and `speech_at_boundary`. An empty `joins` array means the plan has no enabled cut, or
`splice.enabled` is false for the part's profile.

#### Error Responses
- `404 Not Found`: the part or its `plan.json`/clean audio is missing.
- `409 Conflict`: `revision` is not the current plan revision, or the episode is busy.
- `422 Unprocessable Entity`: duplicate item ids, a failed audit (the audit errors are returned), or the audio
  could not be analyzed.
- `400 Bad Request`: the part's profile has an invalid `splice:`, `autopilot:` or `ai_suggest:` block.

---

### `POST /api/episodes/{id}/parts/{part}/editor/preview`

Renders the draft in the request body. Two forms:

- **Without** a `Prefer` header: renders inside the request and returns the WAV
  as `audio/wav` (the original behaviour; fine for a short part).
- **With `Prefer: respond-async`**: audits the draft, then returns `202
  Accepted` with `{"job_id": "...", "job": {...}}` and renders in a cancellable
  background job (see *Render jobs* above). The rendered file lands in
  `out/<episode>/parts/<part>/previews/<job_id>.wav`; the newest 3 previews per
  part are kept and older ones are deleted when a new render finishes.

A preview never touches `<part>.edited.wav`, `plan.json` or `receipt.json`.

#### Request body

```json
{ "revision": "<plan sha256>", "items": [ /* PlanItem[] */ ], "render": { } }
```

#### Error responses
- `409 Conflict`: `revision` does not match the saved plan, the episode has a
  `run`/`clips` job, or this part already has a render in flight (the message
  names the running job id). A save that lands after the `202` does not fail
  the job: an async preview renders the `items` it was given, not the plan.
- `422 Unprocessable Entity`: the draft failed `audit_plan` (array of reasons).

---

### `POST /api/episodes/{id}/parts/{part}/editor/export`

Renders `<part>.edited.wav` and rewrites `receipt.json` from the **saved** plan
(never an unsaved draft), through exactly the pipeline `apply` stage's code
path, and marks that stage cached so a later `run` reuses the file. Returns
`202 Accepted` with `{"job_id": ..., "job": {...}}`.

The editor stays writable while the export runs, so the saved plan may change
mid-render. The receipt then names the revision that was actually rendered, and
the `apply` stage is **not** marked cached -- the next `run` re-renders rather
than shipping a file that does not match the plan on disk.

#### Request body

```json
{ "revision": "<plan sha256>" }
```

#### Error responses
- `409 Conflict`: `revision` is not the saved revision (save first), the
  episode has a `run`/`clips` job, or this part is already rendering.
- `422 Unprocessable Entity`: the saved plan failed `audit_plan`.

---

### `GET /api/episodes/{id}/parts/{part}/cutlist`

The enabled removals of the saved plan, for another editing tool.

| Query | Values | Default |
|---|---|---|
| `format` | `json` \| `edl` | `json` |

Both forms send `Content-Disposition: attachment; filename="<part>.cutlist.<ext>"`.

#### Response (200 OK, `format=json`)

```json
{
  "part": "EP5",
  "revision": "<plan sha256>",
  "fps": 25,
  "cuts": [
    {
      "id": "manual-0003", "kind": "cut", "mode": "cut",
      "source_in": 12.4, "source_out": 14.9,
      "refined_in": 12.31, "refined_out": 15.02,
      "reason": "dead air"
    }
  ]
}
```

`source_*` is what the human approved; `refined_*` is what the render actually
takes out after splice refinement. `mode` is `"cut"` or `"mute"`.

#### Response (200 OK, `format=edl`)

A CMX3600 EDL at **25 fps**, `text/plain`: a `TITLE:` line, `FCM: NON-DROP
FRAME`, then one event per *kept* segment with source and record timecode, a
`* FROM CLIP NAME:` line and a `* CUT:` comment naming the cut that follows it.
Timecode truncates rather than rounds, so 100.5 s is `00:01:40:12`.

A muted span removes no time, so it never splits an event: it appears inside
the event that contains it as an `M2   AX  ... <record timecode>` line plus a
`* MUTE: <id> ...` comment.

#### Error responses
- `404 Not Found`: the part has no `plan.json` yet.
- `422 Unprocessable Entity`: unknown `format`, or `plan.json` cannot be read.

---

### `GET /api/episodes/{id}/parts/{part}/joins`

The joins the **last render** recorded in `receipt.json`, with the scores measured on the rendered file.
Read-only and lock-free, like the QC endpoint, so the QC tab can fetch it while a job runs. This is evidence
about the export on disk, not an analysis of the current draft -- use `POST .../editor/joins` for that.

#### Response (200 OK)

```json
{
  "joins": [ { "...": "same shape as above, with score and flags filled in" } ],
  "splice": { "enabled": true, "config_hash": "<sha256>" },
  "listen": ["second"],
  "created": "2026-09-11T00:00:00+00:00"
}
```

`listen` lists the `cut_id`s a human should audition: any join with a flag or a score below 0.6.

`POST .../editor/splice-preview` with `mode: "cut"` auditions the **refined** span, so A/B equals export, and
returns the same decision in its response headers: `X-Splice-Refined-Start`, `X-Splice-Refined-End`,
`X-Splice-Gap-Ms` and `X-Splice-Crossfade-Ms` (alongside the existing `X-Audition-*` headers). An explicit
`crossfade_ms` in the request still wins over the splice engine's choice.

The audition analyses the **whole draft**, not just the cut being auditioned, and then reports that one
join: the removal budget is spent join by join in plan order and the room tone is the quietest window any
join found, so a single-cut analysis would advertise an extension the export never makes.

A malformed `splice:`, `autopilot:` or `ai_suggest:` block in the part's profile is a `400 Bad Request` on
every editor endpoint that loads a profile -- `preview`, `joins`, `splice-preview` and `autopilot` -- never a 500.

#### Error Responses
- `404 Not Found`: the part is missing, there is no receipt yet, or the last render recorded no joins (a
  render from before the splice engine, or with `splice.enabled: false`).
- `422 Unprocessable Entity`: the receipt is unreadable or oversized.

---

### `GET /api/episodes/{id}/parts/{part}/transcript`

Returns the `transcript.json` for the given part under `out/{id}/parts/{part}/transcript.json`.

#### Response (200 OK)

```json
{
  "language": "zh",
  "duration": 40.5,
  "segments": [
    {
      "id": 0,
      "start": 0.0,
      "end": 3.4,
      "text": "歡迎收聽今天的節目。",
      "words": [
        { "word": "歡迎", "start": 0.0, "end": 0.6, "probability": 0.98 },
        { "word": "收聽", "start": 0.6, "end": 1.2, "probability": 0.99 }
      ]
    }
  ]
}
```

#### Error Responses
- `404 Not Found`: Transcript not found.

---

### `GET /api/episodes/{id}/parts/{part}/peaks`

Min/max waveform samples for the part, bucketed for a scrollable/zoomable waveform view. Decodes
`{part}.clean.wav` (or, before the pipeline has run, the original source file) to raw mono `s16le`
PCM via ffmpeg and reduces it to exactly `buckets` `[min, max]` pairs with numpy.

Cached to `out/{id}/parts/{part}/peaks.<buckets>.json`, keyed on the decoded wav's sha256; a repeat
request with the same `buckets` and an unchanged wav is served straight from that cache file (it is
not rewritten).

#### Query Parameters
- `buckets` *(integer, optional, default: 2000)*: number of `[min, max]` pairs to return.

#### Response (200 OK)

```json
{
  "wav_sha256": "9f2c...",
  "buckets": 2000,
  "peaks": [[-120, 118], [-340, 355], "... exactly `buckets` entries ..."]
}
```

#### Error Responses
- `404 Not Found`: Episode/part not found, or no clean or source audio exists yet for the part.
- `422 Unprocessable Entity`: `buckets` is not a positive integer.

---

## Clips

### `GET /api/episodes/{id}/parts/{part}/clips`

Returns `clips.json` (candidate clip windows scored for social cuts) if it has been generated for
this part, under `out/{id}/parts/{part}/clips.json`.

#### Response (200 OK)

See `clips.json`'s schema (`podcast-autopilot.clips/v1`): `source`, `transcript`, `profile.keywords`,
and `candidates[]` (each with `id`, `start`, `end`, `text`, `score`, `score_components`, optional `rerank`).

#### Error Responses
- `404 Not Found`: `clips.json` not found; run clips first.

---

### `POST /api/episodes/{id}/parts/{part}/clips`

Enqueues a background job (on the same job queue/SSE stream as `POST /api/episodes/{id}/run`) that
scores clip candidates from the part's transcript (`transcribe_mod` + `clips_mod.build_candidates` /
`rerank_with_llm`) and writes `out/{id}/parts/{part}/clips.json`. Requires `transcript.json` to
already exist (run the pipeline through the `transcribe` stage first); it does **not** require the
part's clean audio, so candidates can be generated as soon as a transcript exists.

The job resolves audio the same way `GET .../peaks` does (`{part}.clean.wav`, falling back to the
original source file before the pipeline reaches the `clean` stage) to record `source.sha256`/
`source.duration` in `clips.json` when available; if neither exists yet, those fields are `null`.

#### Request Body

```json
{ "render": false }
```

- `render` *(boolean, optional, default: false)*: also cut each candidate to
  `out/{id}/parts/{part}/clips/<n>.mp3` + `.srt`. Rendering does require audio (clean or source) to
  cut from; the job fails if none is found.

#### Response (200 OK)

Same job shape as `POST /api/episodes/{id}/run` (see [Jobs & Real-time Progress](#jobs--real-time-progress)),
with `kind: "clips"` and `part_id` set. Progress is reported via `GET /api/jobs/{id}/events` with
stages `"clips"` and (when `render` is true) `"render"`.

#### Error Responses
- `404 Not Found`: episode/part not found, or `transcript.json` does not exist yet.

---

### `DELETE /api/episodes/{id}/parts/{part}/clips`

Deletes the part's generated `clips.json` and all rendered clip files under its `clips/` directory.
The operation is idempotent and returns `{ "ok": true }`; it returns `409 Conflict` if clip generation
for this part is still queued or running.

---

## Media Serving

### `GET /api/media/{episode}/{path:path}`

Serves audio and data files from `out/{episode}/` or `media/{episode}/`.
- Rejects path traversal attempts (e.g. containing `..` or escaping directory).
- Supports HTTP Range requests (`Range: bytes=start-end`), returning `206 Partial Content` with `Accept-Ranges: bytes` so browsers can seek playback in `<audio>` / `<video>`.

#### Example Request with Range Header

```http
GET /api/media/episode.example/parts/example-part-1/example-part-1.clean.wav HTTP/1.1
Host: localhost:8765
Range: bytes=0-99
```

#### Response (206 Partial Content)

```http
HTTP/1.1 206 Partial Content
Accept-Ranges: bytes
Content-Range: bytes 0-99/1411244
Content-Length: 100
Content-Type: audio/x-wav

[100 binary bytes]
```

#### Error Responses
- `404 Not Found`: File does not exist or path escapes allowed directories.

---

## SPA Static Serving

When the built frontend exists at `web/dist`:
- Any GET request not matching `/api/*` serves the matching static file from `web/dist`.
- If the requested path is not a file, it falls back to `web/dist/index.html` (supporting client-side routing).
- Unmatched requests under `/api/*` always return a JSON `404 Not Found` response instead of HTML.
