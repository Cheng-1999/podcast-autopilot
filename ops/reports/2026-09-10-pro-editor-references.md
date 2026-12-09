# Part R — professional and AI podcast editors: first-hand reference survey

Access date for every URL below: 2026-09-10. Method: vendor sites, official docs, official
changelogs and GitHub only. Facts taken from search-result snippets rather than a page I opened
are marked (snippet). Everything I could not open first-hand is listed under "Unverified" at the end.
No price, version number or feature claim here comes from memory.

## Descript

Sources: [filler words](https://help.descript.com/script-editing/filler-words),
[shorten word gaps](https://help.descript.com/script-editing/shorten-word-gaps),
[Studio Sound](https://help.descript.com/effects-animations-transitions/studio-sound),
[auto-leveling](https://help.descript.com/hc/en-us/articles/10255953830157-Auto-leveling),
[export audio](https://help.descript.com/hc/en-us/articles/10255754857741-Export-an-audio-file).

- Automatic: filler-word detection (underlined in the script, English transcripts per the help page);
  gap shortening with a rule ("more than"/"between" X, shorten to e.g. 200 ms) and a "Shorten all"
  bulk action; Studio Sound denoise/dereverb at file scope with an intensity slider; auto-leveling on
  by default, nudging clips to ~-16 dB; Remove Retakes marks earlier takes of a re-recorded phrase
  as ignored text (snippet).
- Human keeps: per-instance decisions in a review panel — Delete, Delete and replace with gap,
  Ignore (audio removed, text struck through), Remove from transcript only.
- Confidence/undo/audition: no numeric confidence published. Review panel shows timestamp plus audio
  preview per hit; an **Avoid harsh cuts** toggle analyses surrounding audio and skips removals that
  would create an awkward transition. Undo is the ordinary editor undo (not documented on these pages).
- Loudness: export normalization presets **Off, Peak, -14, -16, -18, -23, -24 LUFS**; MP3/WAV/M4A,
  32-256 kbps, mono/stereo, 44.1/48 kHz.

## Hindenburg PRO

Sources: [features](https://hindenburg.com/products/radio-podcast/features/),
[Pro guides index](https://hindenburg.com/academy/guides/guides-hindenburg-pro/).

- Automatic: Auto Level aligns incoming audio using EBU loudness standards and detects speech vs
  music automatically; Magic Levels reduces mic bleed, applies loudness-based gain riding and ducks
  music under dialogue; Voice Profiler builds a tonal reference (generic, personal, or "learn from
  this track's audio") and aligns later recordings to it.
- Human keeps: all structural editing — the Clipboard holds soundbites off the timeline so the editor
  arranges by theme/character; publishing target selection.
- Undo/audition: non-destructive editing, "revisit decisions", draft versions saved without
  duplicating audio files. No per-decision confidence surface is published.
- Loudness: the features page lists LUFS targets **-23 (EBU), -24 (PRSS), -16/-18/-14 for podcasts**;
  the export dialog exposes loudness normalization.

## Adobe Podcast (Enhance Speech / Studio)

Sources: [Enhance Speech v2](https://podcast.adobe.com/en/enhancespeech),
[Enhance](https://podcast.adobe.com/en/enhance).

- Automatic: noise and echo removal on spoken voice; v2 adds a strength/mix slider balancing speech,
  music and ambience rather than the v1 all-or-nothing filter; bulk upload; browser Studio (beta).
- Human keeps: everything editorial — Enhance is a filter, not an editor. No cut proposals.
- Limits published on the product page: up to 4 hours per day, files up to 1 GB; MP4/MOV and audio.
- Loudness: no LUFS target published on the pages I opened.

## Auphonic

Sources: [features](https://auphonic.com/features),
[singletrack algorithms](https://auphonic.com/help/algorithms/singletrack.html),
[production settings](https://auphonic.com/help/web/production.html),
[Auphonic Editor](https://auphonic.com/help/web/auphoniceditor.html).

- Automatic: adaptive leveler (speech/music separation, MaxLRA), noise/reverb/breath reduction with
  independent amounts, Studio Voice reconstruction, de-ess/de-plosive, loudness normalization plus a
  true-peak limiter with **4x oversampling**, multitrack ducking/gating/mic-bleed removal, and
  **automatic cutting**: silence (voice-activity based, keeps natural breaks), filler words
  ("uhm/uh/mh" and equivalents, multiple languages), coughs/throat-clearing/sneezes, music.
- Three cut handling modes: really cut, fade the region to silence, or **export uncut audio plus a
  cut list** for an external editor. This is the cleanest "propose, do not apply" model in the survey.
- Human keeps: reviewing every machine cut in the Auphonic Editor — cuts are colour-coded by origin
  (yellow silence, purple filler, red respiratory, orange music, blue user-added); each can be
  adjusted with edge sliders, deactivated, reactivated or deleted; machine cuts the human modified
  get a **red dot** marker. Denoise method is editable per segment.
- Audition/undo: place the playhead before a cut and play to hear the join; an undo button reverses
  steps while on the result page (history is lost when leaving the page); **Apply Changes**
  reprocesses free of charge. Input vs output comparison and audio statistics sit in the same view.
- Loudness: targets are a free field in LUFS; docs name **-16 LUFS** (podcast/mobile), **-14**
  (Spotify/Tidal), **-23** (EBU R128), **-24** (ATSC A/85), **-27** (Netflix), **-18..-23 dB RMS**
  (audiobook/ACX). Max true peak "Auto" resolves to **-1 dBTP for targets >= -23 LUFS** and
  **-2 dBTP for <= -24 LUFS**. With the dual-mono flag a -16 LUFS target yields **-19 LUFS for mono**
  productions (3 LU attenuation) (snippet from the same help set).
- Throughput: processing takes roughly 5% of file length.

## REAPER

Source: official changelog [whatsnew.txt](https://www.reaper.fm/whatsnew.txt) (downloaded and grepped
locally; the user guide itself is a PDF I did not parse).

- Ripple editing is a first-class mode with its own Options submenu, per-track and ripple-all
  variants, preferences for whether ripple-all affects regions/markers and the tempo map, interaction
  rules with locked and grouped items, and mouse modifiers that enable/disable ripple per drag.
- Dynamic Split / Trim-Remove Silence is the automatic editor: preset support, an action to re-split
  using the most recent settings, leading/trailing pad handling, track edit-grouping awareness, and
  explicit "support ripple editing when removing silence".
- Render normalizes to **target peak, true peak, or loudness (RMS or LUFS)**, iterates for precision
  on LUFS-I, and reports per-rendered-file peak, true peak, clips/overs, RMS, LUFS-M/S/I and LRA;
  renders can shade the areas that do not contribute to LUFS-I. Media items can also be normalized
  to LUFS with a mono adjustment.
- Human keeps: everything — REAPER proposes nothing, it only makes the manual operation cheap.

## Ardour

Sources: [features](https://ardour.org/features.html),
[Strip Silence](https://manual.ardour.org/editing-and-arranging/strip-silence-from-audio-regions/),
[Loudness Analyzer and Normalizer](https://manual.ardour.org/mixing/basic-mixing/loudness-analyzer-and-normalizer/).

- Non-destructive, non-linear editing with **unlimited undo/redo that persists across sessions** —
  the strongest undo guarantee in the survey.
- Strip Silence is the automatic trim: parameters are Threshold (dBFS), Minimum length (samples) and
  Fade length (samples, added to both ends); changing a parameter **live-highlights the silent
  segments and reports the count and duration of the shortest segments** before anything is applied,
  and it trims regions rather than destroying audio. Applies to all selected regions (batch).
- Loudness Analyzer & Normalizer (Session > Loudness assistant) analyses freewheeling or realtime,
  graphs integrated / short (3 s) / momentary (400 ms) loudness, and normalizes against any
  combination of Peak, True Peak, Integrated, Max Short, Max Momentary, showing Measured, Target and
  **Delta** per parameter and the resulting single gain. Published presets include EBU R128
  (-1 dBTP / -23 LUFS), EBU R128 S1 (adds -18 max short), ATSC A/85 (-2 dBTP / -24 LUFS),
  AES Streaming (-1 dBTP / -18 LUFS).

## auto-editor (WyattBlue)

Source: [README](https://github.com/WyattBlue/auto-editor) (raw), repo metadata via GitHub API:
**5,183 stars**, last push 2026-09-07, public domain.

- Fully automatic on one command; default edit method is audio loudness thresholding, with
  `--edit motion:threshold=0.02` and boolean combinations such as `--edit "(or audio:0.03 motion:0.06)"`;
  dB units accepted. `--margin` (default 0.2 s) pads each kept span.
- Internally labels frames 0 (cut) / 1 (keep) with `--when` actions over up to 256 classes.
- Human keeps: review happens elsewhere — it exports timeline XML for Premiere, DaVinci Resolve,
  Final Cut Pro and others, so the human audits cuts in a real NLE.
- No confidence score, no audition UI, no loudness target: it is a detector plus an EDL writer.

## Riverside

Sources: [Magic Audio overview](https://support.riverside.fm/hc/en-us/articles/15079835638301-Magic-Audio-tracks-Overview),
[remove filler words](https://support.riverside.com/hc/en-us/articles/13364581561245-Remove-filler-words)
(both returned 403/redirect to my fetcher; the details below are snippets).

- Automatic: Magic Audio regenerates parts of the waveform, removing noise and reverb, per track or
  all tracks; **intensity defaults to 70%** and is a raw/enhanced blend slider (snippet). Filler-word
  removal is a toggle in AI tools with three methods — **Smart** (mix of cuts and mutes to preserve
  flow), **Cut**, **Mute** (snippet). "Remove pauses" lets the user set what silence length to keep.
- Human keeps: text-based editing on the auto-generated transcript (select words/phrases, Backspace
  removes the audio); choosing the removal method; deciding the pause threshold.
- Downloads with Magic Audio are 100% enhanced with no intensity control (snippet). No LUFS target
  published on the pages found.

## Podcastle

Source: [Magic Dust help article](https://help.podcastle.ai/en/articles/6245274-how-to-apply-or-undo-magic-dust)
(now served from help.async.com after a 308 redirect).

- Automatic: Magic Dust = noise reduction, equalization, vocal smoothing, and in the AI Assistant also
  auto-leveling and silence removal; applicable per clip, to a multi-clip selection, or to a whole
  project. Auto-leveling adjusts a track to a target loudness (target value not published) (snippet);
  Remove Silence is a right-click action on a track (snippet).
- Confidence/undo/audition: an intensity slider after application, and plain Ctrl+Z / Undo button.
  No per-decision review list.

## Other OSS silence/filler cutters

GitHub API star counts, 2026-09-10: `WyattBlue/auto-editor` **5,183**; `carykh/jumpcutter` **3,150**
(last push 2024-02-28, threshold-based silent-frame cutter); `lagmoellertim/unsilence` **593**
(below the 1k bar, CLI plus library for removing silent parts). A GitHub search for silence-removal
editors returned nothing else above 1k stars, so auto-editor is effectively the only maintained OSS
reference implementation.

## Gap table (feature x this repo)

| Feature seen in the market | This repo | Proof |
|---|---|---|
| Filler-word detection with pause+probability gating | has (Chinese-first, fail-closed on first/last word) | README.md `plan-fillers` |
| Retake/repeat detection | has (char 4-gram Jaccard, keeps last take) | README.md `plan-repeats` |
| Silence/pause proposals | has | README.md `run` pipeline (`plan-pauses`) |
| Proposals stay disabled until a human enables them | has (stricter than Descript/Riverside) | README.md `plan-fillers`, `enabled: false` |
| Cut-by-cut review list with per-cut restore | has | docs/AUDIO-EDITOR.md "Cut audio (uncheck to restore)" |
| A/B audition of the splice vs original | has | docs/AUDIO-EDITOR.md item 3 (splice-preview) |
| Clip gain + fade in/out + crossfade curves | has | docs/AUDIO-EDITOR.md item 4 (-12..+12 dB, tri/qsin/esin/log/hsin) |
| Protected no-cut regions | has (no market equivalent found) | docs/AUDIO-EDITOR.md "Protected source regions" |
| Independent multi-model review, approve/reject/abstain | has (unique in this survey) | docs/ADR-001-AI-REVIEWS.md |
| Loudness + true peak + clipping + DC + silence QC report | has (+-2 LU tolerance) | docs/AUDIO-QC.md |
| Loudness normalization with oversampled look-ahead limiter | has | README.md `clean` (4x oversampling) |
| Mute / replace-with-gap instead of cutting | lacks | docs/AUDIO-EDITOR.md lists only cut + restore |
| Splice-quality guard before proposing a cut | lacks | docs/AUDIO-EDITOR.md; audit is removal-limit based |
| Published per-platform loudness presets and auto true-peak rule | partial (profile targets only) | README.md `--profile default|spotify`; docs/AUDIO-QC.md |
| Mono/dual-mono loudness compensation (-16 stereo -> -19 mono) | lacks | docs/AUDIO-QC.md has no dual-mono rule |
| Gap shortening to a target length rather than full removal | lacks | README.md `plan-pauses` removes, does not retarget |
| Cut list / EDL / NLE XML export | lacks | README.md command list |
| Persistent undo history across sessions | partial (100 in-memory changes; drafts snapshotted) | docs/AUDIO-EDITOR.md "Data and concurrency"; Remaining work #1 |
| Cut colour-coding by origin (silence/filler/repeat/manual/AI) | lacks | docs/AUDIO-EDITOR.md edit list |
| Loudness graph (integrated/short/momentary) before render | lacks | docs/AUDIO-QC.md reports numbers only |
| Async, cancellable render/preview | lacks | docs/AUDIO-EDITOR.md Remaining work #2 |
| Voice profile / per-speaker tonal matching | lacks | README.md `clean` is profile-driven EQ/denoise |
| Multitrack ducking + mic-bleed removal | partial (music ducking at assemble only) | README.md `assemble` (sidechain-ducked music) |
| Denoise/dereverb with intensity control | partial (engine choice, no per-clip intensity) | README.md `denoise.engine` |
| Transcript-driven delete (select text -> cut audio) | partial (transcript seeking only) | docs/AUDIO-EDITOR.md; spec Part B1 pending |

## Ten prioritized recommendations

1. **Mute / replace-with-gap mode for filler and repeat items** (S) — Descript, Riverside and Auphonic
   all ship it because timing-preserving removal is the safe default for tight speech.
2. **Splice-quality guard before a cut is proposed** (M) — mirror Descript's "avoid harsh cuts":
   measure the join and demote a candidate to review rather than proposing an audible edit.
3. **Publish loudness presets and an auto true-peak rule** (S) — -14/-16/-18/-23/-24 LUFS with
   -1 dBTP above -23 and -2 dBTP at or below -24, matching Auphonic, Descript and Ardour presets.
4. **Dual-mono loudness compensation** (S) — a mono part normalized to -16 LUFS plays 3 LU loud
   against stereo; Auphonic corrects this to -19 automatically and our parts are often mono.
5. **Colour-code the edit list by cut origin and mark human-modified machine cuts** (S) — Auphonic's
   yellow/purple/red/blue plus red-dot convention makes a long review auditable at a glance.
6. **Gap retargeting instead of gap deletion** (M) — Descript shortens gaps over X to Y ms; this
   preserves breathing room and is a lower-risk automatic edit than full pause removal.
7. **Cut-list export (JSON EDL + FCP XML)** (M) — auto-editor's entire review strategy and Auphonic's
   "uncut audio plus cut list" mode; it lets users finish in REAPER/Ardour instead of trusting our render.
8. **Server-persisted undo history with per-cut revert** (M) — Ardour's cross-session unlimited undo
   is the reference; the 100-change in-memory stack is the weakest link in our review loop.
9. **Loudness graph panel (integrated / short 3 s / momentary 400 ms) with target-vs-measured delta**
   (M) — Ardour's LAN and REAPER's render statistics both show the delta before committing a render.
10. **Async cancellable preview/render jobs** (L) — every web tool in this survey renders
    asynchronously; whole-part synchronous rendering blocks the review loop on long episodes.

## Unverified

- Hindenburg's mono -19 LUFS auto-adjust: only a support-forum feature request, not official docs.
- Adobe Enhance free-vs-premium duration/size tiers: helpx.adobe.com returned 403; only the product
  page figures (4 h/day, 1 GB) are first-hand.
- Descript Studio Sound loudness target, and whether auto-leveling's "~-16 dB" is LUFS: not published.
- Descript Remove Retakes and the four legacy filler removal actions: snippet only; that article route 404'd.
- Auphonic filler/silence detection thresholds and leveler preset numbers: not published.
- Riverside Magic Audio 70% default intensity, Smart/Cut/Mute methods, remove-pauses thresholds:
  snippet only; support.riverside.com returned 403 to my fetcher.
- Podcastle silence-removal parameters and auto-leveling target loudness: snippet only; the Magic Dust
  article now redirects to help.async.com, so the product's current branding is itself uncertain.
- Ardour ripple-edit modes: no ripple page found in the official manual TOC; only Strip Silence, undo
  persistence and the Loudness Analyzer are verified.
- REAPER facts come from the official changelog, not the user guide PDF; Dynamic Split's parameter
  names and defaults were not read first-hand.
- Pricing and AI-credit costs for every product: deliberately not recorded.
