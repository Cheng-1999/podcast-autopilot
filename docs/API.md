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
- [Loudness presets](#loudness-presets)
  - [`GET /api/loudness/presets`](#get-apiloudnesspresets)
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
  - [`POST /api/episodes/{id}/parts/{part}/editor/migrate`](#post-apiepisodesidpartsparteditormigrate)
  - [`POST /api/episodes/{id}/parts/{part}/editor/joins`](#post-apiepisodesidpartsparteditorjoins)
  - [`POST /api/episodes/{id}/parts/{part}/editor/preview`](#post-apiepisodesidpartsparteditorpreview)
  - [`POST /api/episodes/{id}/parts/{part}/editor/export`](#post-apiepisodesidpartsparteditorexport)
  - [`GET /api/episodes/{id}/parts/{part}/cutlist`](#get-apiepisodesidpartspartcutlist)
  - [`GET /api/episodes/{id}/parts/{part}/joins`](#get-apiepisodesidpartspartjoins)
  - [`GET /api/episodes/{id}/parts/{part}/transcript`](#get-apiepisodesidpartsparttranscript)
  - [`GET /api/episodes/{id}/parts/{part}/peaks`](#get-apiepisodesidpartspartpeaks)
  - [`PUT /api/episodes/{id}/parts/{part}/editor/draft-backups`](#put-apiepisodesidpartsparteditordraft-backups)
  - [`GET /api/episodes/{id}/parts/{part}/editor/history/{version}`](#get-apiepisodesidpartsparteditorhistoryversion)
- [Audio QC](#audio-qc)
  - [`GET /api/episodes/{id}/parts/{part}/qc`](#get-apiepisodesidpartspartqc)
  - [`GET /api/episodes/{id}/parts/{part}/loudness`](#get-apiepisodesidpartspartloudness)
- [Episode Splitting](#episode-splitting)
  - [Splits in the edit plan](#splits-in-the-edit-plan)
  - [Splits in the editor draft](#splits-in-the-editor-draft)
  - [The receipt segment map](#the-receipt-segment-map)
  - [Rendering and the CLI](#rendering-and-the-cli)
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

## Loudness presets

### `GET /api/loudness/presets`

The delivery targets a profile may name in `loudness.preset`. Static policy: no episode, no project state, no
lock. These are the numbers `clean`, `assemble`, `plan.render` and the QC targets are all resolved from, so a
picker built on this table is showing what a render will actually do.

#### Response (200 OK)

```json
{
  "presets": [
    {"name": "podcast", "i": -16.0, "tp": -1.5, "note": "Podcast default: Apple/Spotify-safe with 0.5 dB of extra true-peak headroom"},
    {"name": "spotify", "i": -14.0, "tp": -1.0, "note": "Spotify / Amazon Music normalisation target"},
    {"name": "apple",   "i": -16.0, "tp": -1.0, "note": "Apple Podcasts recommended delivery target"},
    {"name": "youtube", "i": -14.0, "tp": -1.0, "note": "YouTube playback normalisation target"},
    {"name": "ebu",     "i": -23.0, "tp": -1.0, "note": "EBU R128 broadcast target"},
    {"name": "custom",  "i": -16.0, "tp": -1.5, "note": "Explicit loudness_target_i / loudness_target_tp from the profile"}
  ],
  "dual_mono_compensation_lu": 3.0
}
```

- An explicit `loudness_target_i` / `loudness_target_tp` in the profile overrides the preset (that is what
  `custom` is for); anything the profile leaves unset the preset fills in.
- **EBU R128 s1 true-peak rule**: an integrated target above -23 LUFS may not peak above -1 dBTP, and one at or
  below -24 LUFS not above -2 dBTP. The rule only ever *tightens*: it clamps a preset's ceiling down, and an
  explicit ceiling looser than it is refused at profile-load time with a message naming the rule.
- **Dual-mono compensation** (`loudness.dual_mono_compensation`, **default `false`**, opt-in): `ebur128`
  measures a mono file as if it were dual-mono, ~3 LU louder than the same programme in stereo. Turn it on and
  a mono part or episode is rendered to a target lowered by `dual_mono_compensation_lu` (-16 -> -19), which is
  the Auphonic convention. Most episodes do not need it: Spotify and Apple measure the delivered file, and a
  mono file is measured as mono. Stereo output is never compensated, on or off. The `clean` and `assemble`
  receipts record `loudness.preset`, `target_i`, `target_i_effective` and `dual_mono_compensated` (`false`
  unless the profile opted in).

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
  "episodes": [
    {
      "episode": 3,
      "title": "Season opener",
      "mp3": "/api/media/episode.example/ep03/ep03.mp3",
      "receipt": "/api/media/episode.example/ep03/receipt.json",
      "chapters_json": "/api/media/episode.example/ep03/chapters.json",
      "duration": 1980.24
    },
    {
      "episode": 4,
      "title": "EP4 券商與投行",
      "mp3": "/api/media/episode.example/ep04/ep04.mp3",
      "receipt": "/api/media/episode.example/ep04/receipt.json",
      "chapters_json": "/api/media/episode.example/ep04/chapters.json",
      "duration": 1602.88
    }
  ],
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

`episodes` is one row per episode the manifest's parts produce (Part E2). A recording with no splits
produces exactly one row; each split in a part's `plan.json` adds another, numbered by the split's
`episode` (or one more than the episode before it) and titled from the split. `duration` is read back
from that episode's own assemble receipt and is `null` until it has been exported.

`final_mp3`, `chapters_json` and `receipt` point at the **first** episode, so a client written before
episode splitting keeps working unchanged against a split project.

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
    "joins_flagged": 3,
    "measured": false
  }
}
```

- `path` is project-relative; `url` is a media URL that supports `Range`, so an
  `<audio>` element can seek without downloading the file.
- `joins_flagged` is how many joins the splice engine flagged for a listen.
- `measured` says whether the post-render join QC ran. An export always
  measures; a preview only does with `?measure=true` (see below). When it is
  `false`, `joins_flagged: 0` means *none known*, not *none found*.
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
so the plan stays a non-overlapping partition. Validated with the same `audit_mod.audit_plan` gate as
`PUT .../plan`, and saved only if it passes.

**Absorption (Part E1).** On a real part nearly every 30 s span already contains a pause cut, so a larger removal
supersedes the smaller ones it covers instead of being refused (`plan.absorb_for_cut`, the same rule the editor
applies client-side):

| what the new range meets | what happens |
|---|---|
| an enabled `cut` fully inside it | removed from the plan; its id is listed in `absorbed` and appended to the new item's `reason` as `absorbs: <ids>` |
| an enabled `cut` partly overlapping | trimmed to the part outside the range (`trimmed`); a remnant shorter than 10 ms is absorbed instead |
| a disabled `cut` | same treatment: its audio is covered either way |
| a `filler` / `repeat` proposal | carved at the same boundaries as its keep span; one with no audio left is dropped and named in `dropped_proposals` |
| an enabled `protect` region | refused (`refused: "protected"`); nothing is absorbed and the audit rejects the plan |
| a `fade` | refused (`refused: "overlap"`): a fade is not a removal, so there is nothing to supersede |
| `mode: "mute"` over **any** `cut`, enabled or not | refused (`refused: "overlap"`): a mute is defined by leaving the timing alone, and it removes no audio, so a disabled cut inside it stays restorable |

A cut that lands *inside* an older, longer cut leaves two remnants: the head keeps the original id and
the tail takes the first free `<id>-b`, `<id>-b2`, `<id>-b3`... Item ids are unique across a plan and
`audit_plan` rejects a duplicate (`item <id>: duplicate item id`), so this endpoint can never save a plan
the editor would then refuse to save again.

**AI suggestions never absorb.** Absorption is a decision a human takes by drawing a cut here. The
Review queue's validator (`routes._audit_candidates`, used by `plan/ai-suggest` and the editorial pass)
uses the non-absorbing carve instead, so a candidate overlapping an existing `cut` (enabled or not) or
`fade` comes back `valid: false` with `errors: ["overlaps an existing cut or fade: <ids>"]` -- the same
answer `autopilot._merge_ai_suggestions` gives when the same suggestion is folded into a plan. The queue
never offers a suggestion the autopilot would silently drop.

#### Request Body

```json
{ "start": 12.4, "end": 18.9, "reason": "off-topic tangent", "mode": "cut" }
```

`reason` is optional (defaults to `"manual"`); `mode` is optional (`"cut"`, the default, or `"mute"`).

#### Response (200 OK)

```json
{
  "ok": true,
  "id": "manual-0001",
  "absorbed": ["cut-0007", "cut-0008"],
  "trimmed": ["cut-0009"],
  "dropped_proposals": [],
  "rules": [],
  "seconds_removed": 8.6,
  "coverage_ratio": 0.98
}
```

`absorbed`, `trimmed` and `dropped_proposals` are **ids only**. Undo is a client-side responsibility: the
editor applies the identical rule locally (`draft.absorbCut`) and keeps the pre-carve items in its own
history, so it restores everything in one step without asking the server what the items used to be. A
client that did not compute the absorption itself should re-`GET .../editor` rather than try to invert
this response.

#### Error Responses
- `404 Not Found`: `plan.json` or the part's clean audio not found.
- `422 Unprocessable Entity`: `end <= start`, an unknown `mode`, or the audit rejected the result
  (`{"ok": false, "errors": [...], "refused": "protected" | "overlap" | null}`).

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
               "ai_max_cut_s": 20.0, "ai_require_unanimous": true, "join_guard": true},
    "decisions": [
      {"item_id": "filler-0003", "kind": "filler", "start": 12.31, "end": 12.62,
       "reason": "filler:嗯 p=0.91", "confidence": 0.91, "tier": "auto",
       "rules": ["confidence 0.91 >= 0.85"], "consensus": null, "reviews": [],
       "origin": null, "severity": null,
       "join": {"refined": [12.24, 12.71], "gap_ms": 90.0, "gap_source": "natural",
                "crossfade_ms": 5.0, "predicted_flags": []}}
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

**Splice-quality guard** (`autopilot.join_guard`, default `true`): an `auto` decision must also *sound* right.
Before the mode gate the engine runs the splice engine **once** over the whole candidate plan -- every
candidate that cleared the tiering rules enabled together, in the mode it would be enabled in -- and reads each
candidate's predicted join. The guard only ever demotes `auto` to `review`; it never promotes, never rejects,
and never touches an edit a human already enabled. A demoted decision's last rule is
`join quality: <reason>`, one of:

| reason | what the splice engine found |
|---|---|
| `speech runs up to both sides of the cut` | no silence within the analysis window before *and* after the span |
| `the refined span was clamped to a neighbouring cut` | the refinement could not extend without erasing the keep fragment next to it |
| `no pause at the join` | a non-filler cut whose join leaves no gap at all (`gap_source: "none"`) |
| `the pause left at the join <n> ms exceeds gap_max_ms <m> ms` | a filler join whose leftover pause could not be trimmed back to the policy's ceiling, because the word guard or a protected region blocked the extension |
| `join analysis unavailable (<error>)` | the analysis itself failed; the candidate goes to the human rather than being enabled unheard |

Every guarded decision (demoted or not) carries `join`: the `refined` span, `gap_ms`, `gap_source`,
`crossfade_ms` and `predicted_flags` the export is expected to produce. The key is absent on decisions made
before the guard ran (protected, invalid, already enabled). With `splice.enabled: false` there is nothing to
predict with: the guard is skipped and every affected decision carries the rule `join guard off`.

The prediction is of *the candidate set*, not of one edit in isolation: the guard analyses every surviving
candidate enabled together (as the spec requires), and each join is refined against its neighbours. A
candidate can therefore be demoted because of a neighbour that the mode gate or the removal budget later
sends to `review` itself, and the join the export finally produces can differ from the predicted one. This
is deterministic -- the candidate set is a pure function of the plan -- but `join` on an `auto` decision is
a prediction, not a promise.

#### Error Responses
- `400 Bad Request`: `autopilot.mode` is `off` for the profile, the profile's `autopilot`/`ai_suggest`/
  `loudness` block is invalid (including a true-peak ceiling the EBU R128 s1 rule forbids), or `run_ai: true`
  without `ai_suggest.command` configured.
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

| Query | Values | Default |
|---|---|---|
| `measure` | `true` \| `false` | `false` |

`measure=true` adds the post-render join QC (scores and flags, splice rule 8).
It is off by default because an audition is not an export: scoring decodes a
window around every join and the preview player shows none of it. The job's
`result.measured` says which it was. An export always measures and ignores the
parameter.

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

### `PUT /api/episodes/{id}/parts/{part}/editor/draft-backups`

Backs the editor's current draft up into the project (`out/<episode>/parts/<part>/editor-drafts/<sha256>.json`)
so an unsaved draft survives a reload, a crash or a change of browser. The snapshot is content-addressed: the
returned `revision` is the sha256 of its bytes, and backing the identical draft up twice returns the same one.
`plan.json` is never touched.

#### Request body

```json
{
  "revision": "<saved plan sha256>",
  "items": [ /* PlanItem[] */ ],
  "history": {
    "past": [ [ /* PlanItem[] */ ] ],
    "future": [ [ /* PlanItem[] */ ] ]
  }
}
```

`history` is optional and is the editor's undo stack: `past[-1]` is the next Undo, `future[0]` the next Redo.
The server keeps the newest **30** `past` and **10** `future` snapshots and drops the rest -- truncation, never
refusal, because losing the oldest undo steps is a much better outcome than losing the backup. It is stored
*inside* the same snapshot as the items (no second file, no sidecar that could be restored on its own) and
counts against the same 4 MB cap. A body without `history` produces a byte-identical snapshot to one written
before this field existed.

#### Response (200 OK)

```json
{ "revision": "<sha256 of the draft snapshot>" }
```

#### Error responses
- `400 Bad Request`: `editor-drafts/` is a symbolic link.
- `409 Conflict`: `revision` is not the saved plan's revision. The local draft is kept; nothing was written.
- `413 Payload Too Large`: the snapshot (items **and** history) exceeds 4 MB.
- `422 Unprocessable Entity`: duplicate edit ids, or a non-finite timestamp.
- `507 Insufficient Storage`: the part has reached 1000 backups / 256 MB.

---

### `GET /api/episodes/{id}/parts/{part}/editor/history/{version}`

Loads one archived version: a saved plan from `editor-history/` by default, or a draft snapshot from
`editor-drafts/` with `?drafts=true`. `version` is the archive's sha256 and `revision` (query) must be the
current plan revision.

#### Response (200 OK)

```json
{ "items": [ /* PlanItem[] */ ], "revision": "<current plan revision>",
  "history": { "past": [], "future": [] } }
```

`history` is present only for a draft (`drafts=true`) that was backed up with one, so restoring a draft
restores the ability to undo the restore. It is re-validated and re-bounded on the way out, and a snapshot
whose history cannot be read is served without it rather than refused.

#### Error responses
- `400 Bad Request`: `version` is not a 64-character hex digest.
- `404 Not Found`: no such archived version.
- `409 Conflict`: `revision` is stale, or the archive belongs to different source audio.
- `422 Unprocessable Entity`: the archive is larger than 4 MB, unreadable, or fails its integrity check
  (its content does not hash to the name it is stored under).

---

### `POST /api/episodes/{id}/parts/{part}/editor/migrate`

Carries a saved plan onto this part's **current** `*.clean.wav` (Part F3). Re-running `clean` after the
voice chain changes can produce a byte-different WAV of the same programme; every plan made against the
old render then names a digest that no longer exists, and `audit_plan` refuses it. This updates the plan's
`source` (path + digest) in place, keeps every item and split exactly where it is, and stamps each item
with `provenance: "migrated_from:<first 12 hex of the old digest>"`. The plan being replaced is archived
to `editor-history/` like any other save. Takes the episode edit lock.

#### Request

```json
{ "from_revision": "<64-hex editor-history revision>", "revision": "<64-hex current plan revision>",
  "profile": "default" }
```

All three fields are optional. Omit `from_revision` to migrate the plan currently on `plan.json` (the
usual repair), or name an archived revision to migrate a version that was already replaced. `revision`
is the optimistic-concurrency guard every other editor write requires: it is optional here because a
caller reaching for migration may never have been able to open the plan, but when you send it, a
mismatch is a `409` and nothing is written — send it whenever you have it.

Migration also carries this part's **AI evidence** onto the new fingerprint. `ai-suggestions/<fp>.json`,
`editorial/<fp>.json` and their `runs/` directories are named after
`sha256(source digest + profile + transcript bytes)`, so changing the source digest would otherwise
orphan every reviewed suggestion, consensus vote and editorial summary the plan's `ai-*` items came
from. The newest archive whose recorded `source_hash` is the digest being left behind is copied to the
new name, with `provenance.migrated_from` naming the old fingerprint and digest; the old archives are
never deleted, and an archive already present under the new fingerprint is never overwritten.

Nothing is written when there is nothing to do: without `from_revision`, a plan whose `source.sha256`
already matches the audio returns `"no_op": true` and leaves `plan.json` byte-for-byte alone (stamping
`provenance` on every item would invalidate `audit`, `apply` and `assemble` for no change).

The CLI equivalent is
`python -m podcast_autopilot plan migrate <episode.yaml> [--part P] [--from REV] [--revision REV]`,
which accepts a unique prefix (at least 8 hex characters) of `--from` as well as the whole digest.

#### Response (200 OK)

```json
{ "plan": { /* the migrated plan document */ }, "revision": "<new plan revision>",
  "migrated_from": "<the source digest the plan used to claim>",
  "archived": "<revision of the plan this replaced>",
  "evidence": { "status": "checked", "fingerprint": "<new AI fingerprint>",
                "suggestions": { "status": "migrated", "from": "<old archive>", "suggestions": 40, "runs": 1 },
                "editorial":   { "status": "migrated", "from": "<old archive>", "marks": 137, "runs": 1 } } }
```

`evidence.*.status` is one of `migrated`, `already-present` (the new fingerprint already had an
archive), `nothing-to-migrate` (no archive recorded the old digest), `unreadable`/`not-a-run` (the
archive is damaged), or — at the top level — `no-transcript` / `no-op`.

#### Error responses
- `404 Not Found`: no such part, or no such archived version.
- `409 Conflict`: the episode is busy (a render or another edit holds the lock), or `revision` is not the
  digest of the plan on disk.
- `422 Unprocessable Entity`: `from_revision` is not a 64-character hex digest; the archive fails its
  integrity check; the cleaned audio cannot be read; or the audio's duration differs from the plan's by
  more than 1 ms — that is a different recording, not a re-render, and nothing is written.

---

## Audio QC

### `GET /api/episodes/{id}/parts/{part}/qc`

Measures loudness, true peak, sample peak, RMS, DC offset, clipping and long silence for one part. Read-only
and lock-free. See `docs/AUDIO-QC.md` for what each measurement does and does not prove.

| Query | Values | Default |
|---|---|---|
| `variant` | `source` \| `edited` | `source` |
| `min_silence_sec` | number > 0 | `3.0` |
| `target_loudness_lufs` | number | the part's profile target, dual-mono compensated |
| `max_true_peak_dbtp` | number | the part's profile ceiling |

The default targets come from the profile named in the part's `plan.json` (falling back to `default`), resolved
through `loudness.preset` and the EBU R128 s1 true-peak rule, and lowered by 3 LU on a mono file only when
the profile opted into `loudness.dual_mono_compensation` (off by default). The response repeats what was used:

```json
{
  "integrated_loudness_lufs": -15.9, "true_peak_dbtp": -1.8, "loudness_range_lu": 5.2,
  "target_loudness_lufs": -16.0, "max_true_peak_dbtp": -1.5,
  "loudness_preset": "podcast", "dual_mono_compensated": false,
  "compliant": true, "warnings": [],
  "analyzed_audio": {"variant": "source", "filename": "EP5.clean.wav", "sha256": "..."}
}
```

Passing `target_loudness_lufs` explicitly switches compensation off: the caller has named the number it wants.
`variant=edited` also returns `render_receipt.status` (`current` | `stale` | `unverified`).

#### Error responses
- `404 Not Found`: no audio for the part, or `variant=edited` with no export rendered.
- `409 Conflict`: the file changed while it was being measured.
- `422 Unprocessable Entity`: unknown `variant`, or a non-finite/non-positive setting.

---

### `GET /api/episodes/{id}/parts/{part}/loudness`

EBU R128 loudness **over time** for the part's source or export: one `ffmpeg -af ebur128=peak=true` pass,
parsed into a series a meter can draw. Read-only and lock-free.

| Query | Values | Default |
|---|---|---|
| `variant` | `source` \| `edited` | `source` |

#### Response (200 OK)

```json
{
  "points": [{"t": 0.1, "m": -23.4, "s": -24.1, "i": -70.0, "tp": -6.2}],
  "point_count": 2000, "frames": 39412, "duration_s": 3941.2,
  "integrated": -18.9, "lra": 5.2, "true_peak": -1.8,
  "variant": "source", "filename": "EP5.clean.wav", "sha256": "...",
  "target_i": -16.0, "target_tp": -1.5,
  "loudness_preset": "podcast", "dual_mono_compensated": false
}
```

- Per point: `t` seconds, `m` momentary (400 ms), `s` short-term (3 s), `i` the running integrated value, and
  `tp` the frame's true peak (the loudest channel). Every point value is a number a chart can plot: `-120.7`
  is the filter's floor, i.e. "nothing measured here", not a real level.
- `integrated`, `lra` and `true_peak` are the final figures from the filter's summary block, and are `null`
  only when ffmpeg did not produce them.
- `frames` is how many 100 ms lines the filter printed; `points` is those downsampled to at most **2000**,
  keeping each bucket's *loudest* sample for `m`/`s`/`tp` so an overshoot survives the downsampling, and its
  last sample for the cumulative `i`.
- `target_i` / `target_tp` are the profile's delivery targets -- dual-mono compensated only if the profile
  opted in, exactly as the QC endpoint reports them -- not `ebur128`'s own -23 LUFS reference, which is
  deliberately not returned.
- Cached as `out/<episode>/parts/<part>/loudness-<variant>.json`, keyed by the sha256 of the file measured: a
  re-render invalidates it, and nothing else can. Symbolic links are refused, as in every other reader. Only
  the *measurement* is cached: `target_i`, `target_tp`, `loudness_preset` and `dual_mono_compensated` come
  from the profile and are re-resolved on every response, so editing the part's profile moves the target line
  without re-measuring the audio.

#### Error responses
- `400 Bad Request`: the part audio (or its directory) is a symbolic link.
- `404 Not Found`: no audio for the part, or `variant=edited` with no export rendered.
- `409 Conflict`: the file changed during the pass.
- `422 Unprocessable Entity`: unknown `variant`.
- `500 Internal Server Error`: ffmpeg failed, or produced no measurements.

---

## Episode Splitting

One long recording, published as several episodes (Part E2). The recording is edited once and rendered
once -- `apply` still writes exactly one `<part>.edited.wav` per part, byte-identical whether or not the
plan carries splits. Splitting happens at assemble time.

### Splits in the edit plan

`plan.json` gains an optional `splits` array. It is **omitted entirely when empty**, so a plan written
before splits existed survives a load-and-save byte-identically (its digest is the editor revision, the
apply stage's cache key and the export freshness check), and an older reader is unaffected.

```json
{
  "schema": "podcast-autopilot.edit-plan/v1",
  "items": [ /* ... */ ],
  "splits": [
    { "id": "split-0001", "at": 1980.25, "title": "EP10 券商與投行", "episode": 10 }
  ]
}
```

| field | meaning |
|---|---|
| `id` | unique within the plan; `split-NNNN` by convention |
| `at` | **source** time (seconds) on this part, exactly like a `PlanItem`'s `start`/`end` |
| `title` | the title of the episode this split starts; empty falls back to the manifest's title |
| `episode` | the new episode's number; omitted (or `null`) means one more than the episode before it |

The first episode starts at 0 with the manifest's own `episode` and `title`; each split starts a new
episode that runs to the next split or to the end of the recording. `audit_plan` is the gate, and each
error names the split:

- strictly increasing `at`, and at least **30 s** (`audit.MIN_SPLIT_GAP_S`) between two boundaries
- inside `(0, duration)`
- never inside an enabled `cut` or `mute` item, or inside an enabled `protect` region -- an episode that
  begins in audio the render removes has no first sample
- unique ids, finite `at`, non-negative `episode`
- **a unique episode number**: no split may claim the number another split claims, nor the manifest's own
  (a split with no `episode` claims "one more than the episode before it", and that resolved number counts
  too). Every episode is written to `out/<id>/ep<NN>/ep<NN>.mp3`, so a collision would have the second
  render overwrite the first. The editor and the `splits` CLI both know the manifest's number and refuse
  the save (`split-0001: episode number 9 is already taken by the manifest; two episodes cannot both be
  written to ep09`); `run.episode_number_errors` is the cross-part backstop and fails the `assemble`
  stage before any ffmpeg runs.

### Splits in the editor draft

`PUT /api/episodes/{id}/parts/{part}/editor` and
`PUT /api/episodes/{id}/parts/{part}/editor/draft-backups` accept `splits` alongside `revision`, `items`
and `render`:

```json
{
  "revision": "<saved plan sha256>",
  "items": [ /* PlanItem[] */ ],
  "splits": [ { "id": "split-0001", "at": 1980.25, "title": "EP10", "episode": 10 } ]
}
```

Omitting `splits` (or sending `null`) leaves the saved plan's own splits untouched, so a client written
before episode splitting can never silently drop a boundary another session added; sending `[]` clears
them. `GET .../editor` returns them inside `plan` (absent when there are none), and
`GET .../editor/history/{version}` always returns a `splits` array beside its `items`, and it is **that
version's own** splits, not the live plan's -- restoring a version that predates a boundary restores the
absence of it, so `[]` is a real answer and not "the endpoint said nothing". The archived items are
audited against the archived splits, so restoring can no longer fail with a `422` naming a boundary the
user is not restoring.

On a bad boundary the response is `422` and the detail names the split:

```json
{ "detail": ["split-0002: at 1995s is only 15s after the previous split; episodes must be at least 30s long"] }
```

Duplicate split ids are refused before the audit sees them
(`{"detail": "Split identifiers must be unique."}`).

### The receipt segment map

A split is a *source* time, but an episode is cut out of the *edited* WAV, so the part receipt
(`out/{id}/parts/{part}/receipt.json`) records where every kept span landed in the render:

```json
{
  "schema": "podcast-autopilot.receipt/v1",
  "segments": [
    { "source_start": 0.0, "source_end": 5.0,  "output_start": 0.0,   "output_end": 5.0 },
    { "source_start": 8.0, "source_end": 20.0, "output_start": 4.975, "output_end": 16.955 }
  ],
  "joins": [ /* ... */ ]
}
```

Rows are in output order. A segment starts one crossfade *before* the previous one ends, because the two
overlap for that long in the filtergraph -- the same arithmetic the renderer itself uses, so the receipt
cannot claim an offset the file does not have. The key is additive and omitted when a caller renders
without it, so a receipt written before Part E2 is unchanged.

`apply.output_time_for_source(segments, t)` maps a source time into the render: inside a kept span it
passes straight through, and a split that falls inside a removed span **snaps forward** to the next kept
sample (the first sample that actually survived).

### Rendering and the CLI

`run.render_episode_splits(...)` cuts each episode's range out of the already-rendered part WAVs
(sample-accurate `atrim`, 5 ms fades at both ends) and assembles each one separately, so every episode
gets the manifest's intro/outro/BGM, its own chapters, its own receipt and its own ID3 tags:

- output: `out/<episode>/ep<NN>/ep<NN>.mp3`, one per episode number
- chapters that fall inside an episode's range are re-based to that episode's own timeline; a chapter at
  exactly the split point starts the new episode. Manifest chapter times are on the **finished export's**
  timeline (`intro + parts + 0.5 s room tone between parts + outro`), not on the edited-parts-only
  "programme" timeline the split offsets live on, so the selection window is shifted by the intro's
  duration and by `assemble.ROOM_TONE_GAP_S` per preceding part boundary before a chapter is filed
  (`run.episode_ranges(..., lead_in=...)`, `run.rebase_chapters(..., lead_in=...)`). Each episode carries
  the intro too, so a chapter at a boundary lands *after* the new episode's intro; the first episode keeps
  its original chapter times verbatim, and the last episode keeps everything through the outro
- multi-part manifests: splits are per part and applied in part order, so a split in part 2 starts a new
  episode after part 1's content
- the `assemble` stage's cache key includes every split, so moving a boundary re-exports
- `RUN_REPORT.md` gains an `### Episodes (N)` table listing every episode produced

```
python -m podcast_autopilot splits <episode.yaml> [--part <stem>] --at 33:00 --title "EP10 券商與投行" --episode 10
python -m podcast_autopilot splits <episode.yaml> [--part <stem>] --list
```

`--at` accepts `mm:ss`, `hh:mm:ss` or a bare number of seconds. `--part` is required only for a
multi-part episode. The command runs the same `audit_plan` gate as the editor and writes through
`save_plan_with_history`, so the replaced revision is archived under `editor-history/` and the change has
an undo point. It prints one JSON line on success and exits **1** on any refusal (unknown part, missing
`--at`, unparseable timecode, a part that was never run, or an audit error -- which is printed naming the
split).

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
