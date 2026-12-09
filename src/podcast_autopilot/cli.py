from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from . import apply as apply_mod
from . import assemble as assemble_mod
from . import audit as audit_mod
from . import autopilot as autopilot_mod
from . import clips as clips_mod
from . import plan as plan_mod
from . import probe as probe_mod
from . import receipts as receipts_mod
from . import redundancy as redundancy_mod
from . import run as run_mod
from . import splice as splice_mod
from . import transcribe as transcribe_mod
from . import voice_chain as voice_chain_mod
from .config import AISuggestConfigError, AppConfig, AutopilotConfigError, SpliceConfigError, load_config
from .ffmpeg import generate_synthetic_audio
from .pauses import write_pause_plan

app = typer.Typer(add_completion=False, help="podcast-autopilot: CPU-only podcast post-production autopilot")


# Three invented lines, not podcast data: `ai-check --editorial` has to prove a
# provider can answer the editorial contract without sending anyone's episode.
SYNTHETIC_EDITORIAL_SEGMENTS = [
    {"start": 0.0, "end": 4.0, "text": "This is a synthetic protocol check, not a real recording."},
    {"start": 4.0, "end": 8.0, "text": "Nothing here is worth cutting; it exists only to test the reply format."},
    {"start": 8.0, "end": 12.0, "text": "Answer with the editorial JSON object and empty lists."},
]
SYNTHETIC_EDITORIAL_DURATION_S = 12.0


@app.command("ai-check")
def ai_check(
    provider: str = typer.Argument(..., help="claude, codex, or antigravity"),
    timeout: float = typer.Option(45.0, min=1, max=300, help="Per-process timeout in seconds"),
    editorial: bool = typer.Option(False, "--editorial", help="Check the editorial object contract instead of the cut-array one"),
) -> None:
    """Run a synthetic CLI protocol check (uses provider quota; no podcast data)."""
    from . import ai_editorial as ai_editorial_mod
    from .ai_adapters import adapter_command, run_adapter
    from .ai_suggest import AISuggestError

    try:
        adapter_command(provider)  # Reject unknown names before launching anything.
        if editorial:
            prompt = ai_editorial_mod.build_prompt(
                {"title": "Synthetic protocol check", "part": "synthetic", "language": "en"},
                SYNTHETIC_EDITORIAL_SEGMENTS,
                SYNTHETIC_EDITORIAL_DURATION_S,
                "minimal",
                {"max_removed_fraction": 0.25, "protected": []},
            )
            payload = run_adapter(provider, prompt, timeout, expect=dict)
            # Anything the validator had to drop means the contract was not
            # followed, which is exactly what this check exists to detect.
            parsed = ai_editorial_mod.parse_editorial(payload, SYNTHETIC_EDITORIAL_DURATION_S)
            if parsed.dropped:
                raise AISuggestError("AI adapter did not follow the editorial response contract")
        else:
            response = run_adapter(provider, "Synthetic protocol check. Do not use tools. Return ONLY an empty JSON array.", timeout)
            if response != []:
                raise AISuggestError("AI adapter did not follow the synthetic response contract")
    except AISuggestError as exc:
        typer.echo(json.dumps({"ok": False, "provider": provider, "error": str(exc)}))
        raise typer.Exit(1)
    typer.echo(json.dumps({"ok": True, "provider": provider,
                           "contract": "editorial" if editorial else "cuts",
                           "scope": "synthetic protocol only; not audio quality or sandbox certification"}))


corpus_app = typer.Typer(add_completion=False, help="Build benchmark corpora from real, already-edited episodes")
app.add_typer(corpus_app, name="corpus")


@corpus_app.command("export")
def corpus_export(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    part: Optional[str] = typer.Option(None, "--part", help="Only this part stem; default is every part"),
    out: Path = typer.Option(Path("benchmarks/corpus/real"), "--out", help="Directory to write one case JSON per part"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
) -> None:
    """Write one benchmark case per part from the human's own saved decisions.

    The answer key is `plan.json` as the human left it -- enabled cut/filler/
    repeat spans as `gold_cuts`, enabled protects as `gold_protected` -- and
    the candidates are every row in `autopilot.json`, tier and confidence
    intact, so `benchmark` can report what the machine enabled on its own
    separately from what it merely offered. No audio and no transcript text is
    copied; only digests, so a case that no longer matches its material can be
    recognised instead of silently re-scored.
    """
    from .eval_benchmark import build_case

    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is not None:
        if part not in stems:
            typer.echo(f"CORPUS EXPORT FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        stems = [part]

    destination = Path(out)
    destination.mkdir(parents=True, exist_ok=True)
    written = 0
    failed = False
    for stem in stems:
        part_dir = parts_dir / stem
        plan_path = part_dir / "plan.json"
        if not plan_path.is_file():
            failed = True
            typer.echo(json.dumps({"part": stem, "ok": False, "error": f"{plan_path} is missing; run the pipeline first"},
                                  ensure_ascii=False))
            continue
        transcript_path = part_dir / "transcript.json"
        case = build_case(
            f"{Path(episode_yaml).stem}-{stem}", stem,
            plan_mod.load_plan(plan_path),
            autopilot_mod.read_record(part_dir),
            plan_sha256=audit_mod.sha256_of_file(plan_path),
            transcript_sha256=audit_mod.sha256_of_file(transcript_path) if transcript_path.is_file() else None,
        )
        case_path = destination / f"{case.case_id}.json"
        case_path.write_text(json.dumps(case.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        written += 1
        typer.echo(json.dumps({"part": stem, "ok": True, "case": str(case_path),
                               "gold_cuts": len(case.gold_cuts), "gold_protected": len(case.gold_protected),
                               "candidates": len(case.candidate_cuts or [])}, ensure_ascii=False))
    typer.echo(json.dumps({"written": written, "out": str(destination)}, ensure_ascii=False))
    if failed:
        raise typer.Exit(code=1)


@app.command("benchmark")
def benchmark(
    corpus: Optional[Path] = typer.Option(None, "--corpus", help="Path to custom evaluation corpus directory containing JSON benchmark cases"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Optional path to write benchmark JSON report"),
) -> None:
    """Run autonomous podcast edit benchmark evaluation comparing against human ground truth."""
    from .eval_benchmark import run_benchmark_suite

    results = run_benchmark_suite(corpus)
    formatted = json.dumps(results, indent=2)
    if output:
        output_path = Path(output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(formatted, encoding="utf-8")
        typer.echo(f"Benchmark results written to {output_path}")
    typer.echo(formatted)
    if not results["summary"]["all_passed"]:
        raise typer.Exit(1)


def _load_app_config(config_path: Optional[Path]) -> AppConfig:
    return load_config(config_path)


VALID_WHISPER_MODEL_SIZES = ("small", "medium", "large-v3")


def _validate_model_size(model: Optional[str]) -> None:
    if model is not None and model not in VALID_WHISPER_MODEL_SIZES:
        raise typer.BadParameter(
            f"must be one of {VALID_WHISPER_MODEL_SIZES}, got {model!r}", param_hint="--model"
        )


@app.command()
def probe(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to a config YAML file"),
) -> None:
    """Print ffprobe + integrated loudness info for an audio file as JSON."""
    config = _load_app_config(config_path)
    info = probe_mod.probe_audio(audio_path, config)
    typer.echo(json.dumps(info, indent=2, ensure_ascii=False))


@app.command("plan-pauses")
def plan_pauses(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Detect long pauses and write an auditable edit plan."""
    config = _load_app_config(config_path)
    plan_path, plan = write_pause_plan(audio_path, out_dir, config)
    removed = sum(item.end - item.start for item in plan.items if item.enabled and item.kind == "cut")
    new_duration = plan.predicted_duration if plan.predicted_duration is not None else plan.source.duration - removed
    typer.echo("cuts | seconds removed | new duration")
    typer.echo(f"{sum(item.kind == 'cut' and item.enabled for item in plan.items):5d} | {removed:15.3f} | {new_duration:11.3f}")
    typer.echo(f"plan: {plan_path}")


@app.command()
def apply(
    plan_path: Path = typer.Argument(..., exists=True, readable=True),
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Audit and render an edit plan, then write its receipt."""
    config = _load_app_config(config_path)
    plan = plan_mod.load_plan(plan_path)
    result = audit_mod.audit_plan(plan, audio_path)
    if not result.ok:
        typer.echo("AUDIT FAILED:\n" + "\n".join(result.errors), err=True)
        raise typer.Exit(code=1)
    transcript_path = Path(plan_path).parent / "transcript.json"
    transcript = None
    if transcript_path.is_file():
        try:
            transcript = transcribe_mod.load_transcript(transcript_path)
        except (OSError, ValueError):
            transcript = None  # Detector-only splice; see apply_plan_with_joins.
    output, rendered_joins = apply_mod.apply_plan_with_joins(
        plan, audio_path, out_dir, config, transcript=transcript
    )
    receipt = receipts_mod.write_receipt(
        plan, audio_path, plan_path, output, output.parent, config,
        joins=rendered_joins if rendered_joins else None,
    )
    typer.echo(f"output: {output}\nreceipt: {receipt}\nseconds removed: {result.total_cut_duration:.3f}")
    if rendered_joins:
        listen = splice_mod.listen_joins(rendered_joins)
        typer.echo(f"joins: {len(rendered_joins)} spliced, {len(listen)} to listen to")


@app.command()
def transcribe(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    model: Optional[str] = typer.Option(None, "--model", help="small|medium|large-v3 (default: config.whisper_model_size, else small)"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to a config YAML file"),
) -> None:
    """Transcribe audio to zh-TW (faster-whisper, CPU int8) and write transcript.json/.srt/.md."""
    _validate_model_size(model)
    config = _load_app_config(config_path)
    model_size = model or config.whisper_model_size

    target_dir = Path(out_dir) / audio_path.stem
    target_dir.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    data = transcribe_mod.transcribe_audio(audio_path, model_size=model_size, config=config)
    elapsed = time.monotonic() - started

    transcribe_mod.save_transcript(data, target_dir / "transcript.json")
    transcribe_mod.write_srt(data["segments"], target_dir / "transcript.srt")
    transcribe_mod.write_markdown(data["segments"], target_dir / "transcript.md")

    typer.echo(
        f"TRANSCRIBE OK: model={model_size} language={data['language']} "
        f"segments={len(data['segments'])} opencc_chars_changed={data['opencc_chars_changed']} "
        f"elapsed={elapsed:.1f}s"
    )
    typer.echo(f"out: {target_dir}")


def _resolve_profile_config_path(profile: str, base_dir: Optional[Path] = None) -> Optional[Path]:
    """Resolve `profiles/<profile>.yaml` (falling back to the `.example.yaml`
    template) under `base_dir`, or the current working directory if omitted --
    the CLI's convention of running from the project root."""
    base = Path(base_dir) if base_dir is not None else Path(".")
    profile_path = base / "profiles" / f"{profile}.yaml"
    if not profile_path.is_file():
        profile_path = base / "profiles" / f"{profile}.example.yaml"
    return profile_path if profile_path.is_file() else None


@app.command()
def clean(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    profile: str = typer.Option("default", "--profile"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Denoise, clean, compress, and loudness-normalize an audio file."""
    if config_path is None:
        config_path = _resolve_profile_config_path(profile)
    config = _load_app_config(config_path)
    try:
        output, receipt = voice_chain_mod.clean_audio(audio_path, out_dir, config)
    except voice_chain_mod.VoiceChainError as exc:
        typer.echo(f"CLEAN FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"CLEAN OK: output={output}\nreceipt={receipt}")


@app.command("plan-fillers")
def plan_fillers(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    model: Optional[str] = typer.Option(None, "--model", help="small|medium|large-v3 (default: config.whisper_model_size, else small)"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to a config YAML file"),
) -> None:
    """Detect filler words and add disabled 'filler' proposals to <stem>'s edit plan.

    Reuses out/<stem>/transcript.json if present instead of re-transcribing.
    """
    _validate_model_size(model)
    config = _load_app_config(config_path)
    model_size = model or config.whisper_model_size

    target_dir = Path(out_dir) / audio_path.stem
    target_dir.mkdir(parents=True, exist_ok=True)

    transcript_path = target_dir / "transcript.json"
    if transcript_path.is_file():
        data = transcribe_mod.load_transcript(transcript_path)
    else:
        data = transcribe_mod.transcribe_audio(audio_path, model_size=model_size, config=config)
        transcribe_mod.save_transcript(data, transcript_path)
        transcribe_mod.write_srt(data["segments"], target_dir / "transcript.srt")
        transcribe_mod.write_markdown(data["segments"], target_dir / "transcript.md")

    words = transcribe_mod.words_from_transcript(data)
    candidates = transcribe_mod.detect_fillers(
        words,
        filler_words=config.filler_words,
        pause_threshold_s=config.filler_pause_threshold_s,
        min_probability=config.filler_min_probability,
        pre_roll_s=config.filler_pre_roll_s,
        post_roll_s=config.filler_post_roll_s,
        audio_path=audio_path,
    )

    source_info = probe_mod.probe_audio(audio_path, config)
    source = plan_mod.SourceInfo(
        path=str(audio_path),
        sha256=audit_mod.sha256_of_file(audio_path),
        duration=source_info["duration"],
        sr=source_info["sr"],
        channels=source_info["channels"],
    )
    created = datetime.now(timezone.utc).isoformat()

    plan_path = target_dir / "plan.json"
    if plan_path.is_file():
        edit_plan = plan_mod.load_plan(plan_path)
    else:
        profile = plan_mod.ProfileInfo(name=config.profile_name, sha256=None)
        edit_plan = plan_mod.make_identity_keep_plan(source, profile, created)

    # Idempotent: re-running replaces stale disabled proposals instead of
    # appending duplicates (which would overlap and fail audit); matching
    # proposals and any human-enabled filler items are preserved.
    edit_plan.items = transcribe_mod.merge_filler_items(edit_plan.items, candidates)

    result = audit_mod.audit_plan(edit_plan, audio_path)
    if not result.ok:
        typer.echo("AUDIT FAILED:\n" + "\n".join(result.errors), err=True)
        raise typer.Exit(code=1)

    plan_mod.save_plan(edit_plan, plan_path)
    typer.echo(f"PLAN-FILLERS OK: {len(candidates)} filler proposals (disabled) written to {plan_path}")


@app.command("plan-repeats")
def plan_repeats(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    model: Optional[str] = typer.Option(None, "--model", help="small|medium|large-v3 (default: config.whisper_model_size, else small)"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to a config YAML file"),
) -> None:
    """Detect near-duplicate (retake) segments and add disabled 'repeat' proposals to <stem>'s edit plan.

    Reuses out/<stem>/transcript.json if present instead of re-transcribing.
    """
    _validate_model_size(model)
    config = _load_app_config(config_path)
    model_size = model or config.whisper_model_size

    target_dir = Path(out_dir) / audio_path.stem
    target_dir.mkdir(parents=True, exist_ok=True)

    transcript_path = target_dir / "transcript.json"
    if transcript_path.is_file():
        data = transcribe_mod.load_transcript(transcript_path)
    else:
        data = transcribe_mod.transcribe_audio(audio_path, model_size=model_size, config=config)
        transcribe_mod.save_transcript(data, transcript_path)
        transcribe_mod.write_srt(data["segments"], target_dir / "transcript.srt")
        transcribe_mod.write_markdown(data["segments"], target_dir / "transcript.md")

    segments = transcribe_mod.segments_from_transcript(data)
    candidates = redundancy_mod.detect_repeats(
        segments,
        min_similarity=config.repeat_min_similarity,
        window_s=config.repeat_window_s,
        min_chars=config.repeat_min_chars,
    )

    source_info = probe_mod.probe_audio(audio_path, config)
    source = plan_mod.SourceInfo(
        path=str(audio_path),
        sha256=audit_mod.sha256_of_file(audio_path),
        duration=source_info["duration"],
        sr=source_info["sr"],
        channels=source_info["channels"],
    )
    created = datetime.now(timezone.utc).isoformat()

    plan_path = target_dir / "plan.json"
    if plan_path.is_file():
        edit_plan = plan_mod.load_plan(plan_path)
    else:
        profile = plan_mod.ProfileInfo(name=config.profile_name, sha256=None)
        edit_plan = plan_mod.make_identity_keep_plan(source, profile, created)

    # Idempotent: re-running replaces stale disabled proposals instead of
    # appending duplicates (which would overlap and fail audit); matching
    # proposals and any human-enabled repeat items are preserved.
    edit_plan.items = redundancy_mod.merge_repeat_items(edit_plan.items, candidates)

    result = audit_mod.audit_plan(edit_plan, audio_path)
    if not result.ok:
        typer.echo("AUDIT FAILED:\n" + "\n".join(result.errors), err=True)
        raise typer.Exit(code=1)

    plan_mod.save_plan(edit_plan, plan_path)
    typer.echo(f"PLAN-REPEATS OK: {len(candidates)} repeat proposals (disabled) written to {plan_path}")


@app.command()
def clips(
    audio_path: Path = typer.Argument(..., exists=True, readable=True),
    model: Optional[str] = typer.Option(None, "--model", help="small|medium|large-v3 (default: config.whisper_model_size, else small)"),
    render: bool = typer.Option(False, "--render", help="Also cut each candidate to out/<stem>/clips/<n>.mp3 + .srt"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to a config YAML file"),
) -> None:
    """Score transcript-driven clip candidates for social cuts; --render cuts each one to MP3+SRT.

    Reuses out/<stem>/transcript.json if present instead of re-transcribing. An
    optional LLM re-rank runs when ANTHROPIC_API_KEY is set; otherwise the local
    scorer's order is the result.
    """
    _validate_model_size(model)
    config = _load_app_config(config_path)
    model_size = model or config.whisper_model_size

    target_dir = Path(out_dir) / audio_path.stem
    target_dir.mkdir(parents=True, exist_ok=True)

    transcript_path = target_dir / "transcript.json"
    if transcript_path.is_file():
        data = transcribe_mod.load_transcript(transcript_path)
    else:
        data = transcribe_mod.transcribe_audio(audio_path, model_size=model_size, config=config)
        transcribe_mod.save_transcript(data, transcript_path)
        transcribe_mod.write_srt(data["segments"], target_dir / "transcript.srt")
        transcribe_mod.write_markdown(data["segments"], target_dir / "transcript.md")

    candidates = clips_mod.build_candidates(data, config)
    candidates = clips_mod.rerank_with_llm(candidates, config)

    source_info = probe_mod.probe_audio(audio_path, config)
    source = plan_mod.SourceInfo(
        path=str(audio_path),
        sha256=audit_mod.sha256_of_file(audio_path),
        duration=source_info["duration"],
        sr=source_info["sr"],
        channels=source_info["channels"],
    )

    clips_path = target_dir / "clips.json"
    clips_mod.write_clips_json(
        candidates,
        source={"path": str(audio_path), "sha256": source.sha256, "duration": source.duration},
        transcript_record={"path": str(transcript_path), "sha256": audit_mod.sha256_of_file(transcript_path)},
        keywords=config.clips.keywords if config.clips else [],
        out_path=clips_path,
    )

    plan_path = target_dir / "plan.json"
    if plan_path.is_file():
        edit_plan = plan_mod.load_plan(plan_path)
    else:
        created = datetime.now(timezone.utc).isoformat()
        profile = plan_mod.ProfileInfo(name=config.profile_name, sha256=None)
        edit_plan = plan_mod.make_identity_keep_plan(source, profile, created)

    edit_plan.items = clips_mod.merge_clip_items(edit_plan.items, candidates)

    result = audit_mod.audit_plan(edit_plan, audio_path)
    if not result.ok:
        typer.echo("AUDIT FAILED:\n" + "\n".join(result.errors), err=True)
        raise typer.Exit(code=1)
    plan_mod.save_plan(edit_plan, plan_path)

    typer.echo(f"CLIPS OK: {len(candidates)} candidate(s) written to {clips_path}")
    for c in candidates:
        typer.echo(f"  {c['id']}: [{c['start']:.1f}s-{c['end']:.1f}s] score={c['score']:.2f}")

    if render:
        clips_dir = target_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        for idx, c in enumerate(candidates, start=1):
            clips_mod.render_clip(audio_path, c["start"], c["end"], clips_dir / f"{idx}.mp3", config)
            clips_mod.write_clip_srt(data["segments"], c["start"], c["end"], clips_dir / f"{idx}.srt")
        typer.echo(f"RENDER OK: {len(candidates)} clip(s) in {clips_dir}")


@app.command()
def selftest(
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to a config YAML file"),
) -> None:
    """Generate a synthetic file and run probe -> plan -> audit -> apply -> receipt end to end."""
    config = _load_app_config(config_path)

    work_dir = Path(out_dir) / "_selftest"
    source_path = work_dir / "selftest_source.wav"
    generate_synthetic_audio(source_path, duration=30.0, config=config)

    source_info = probe_mod.probe_audio(source_path, config)

    source = plan_mod.SourceInfo(
        path=str(source_path),
        sha256=audit_mod.sha256_of_file(source_path),
        duration=source_info["duration"],
        sr=source_info["sr"],
        channels=source_info["channels"],
    )
    profile = plan_mod.ProfileInfo(name="selftest", sha256=None)
    created = datetime.now(timezone.utc).isoformat()
    edit_plan = plan_mod.make_identity_keep_plan(source, profile, created)

    plan_path = work_dir / "selftest.plan.json"
    plan_mod.save_plan(edit_plan, plan_path)

    loaded_plan = plan_mod.load_plan(plan_path)
    result = audit_mod.audit_plan(loaded_plan, source_path)
    if not result.ok:
        typer.echo("AUDIT FAILED:\n" + "\n".join(result.errors), err=True)
        raise typer.Exit(code=1)

    output_path = apply_mod.apply_plan(loaded_plan, source_path, out_dir, config)
    receipt_path = receipts_mod.write_receipt(
        loaded_plan, source_path, plan_path, output_path, output_path.parent, config
    )

    output_info = probe_mod.probe_audio(output_path, config)
    delta = abs(output_info["duration"] - source_info["duration"])
    if delta > 0.05:
        typer.echo(f"SELFTEST FAILED: duration delta {delta * 1000:.1f}ms exceeds 50ms tolerance", err=True)
        raise typer.Exit(code=1)

    typer.echo(
        f"SELFTEST OK: input={source_info['duration']:.3f}s output={output_info['duration']:.3f}s "
        f"delta={delta * 1000:.1f}ms"
    )
    typer.echo(f"receipt: {receipt_path}")


@app.command()
def assemble(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Join parts, intro/outro, ducked BGM and chapters into a tagged episode MP3."""
    config = _load_app_config(config_path)
    try:
        result = assemble_mod.assemble_episode(episode_yaml, out_dir, config)
    except assemble_mod.AssembleError as exc:
        typer.echo(f"ASSEMBLE FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"ASSEMBLE OK: output={result['output']} duration={result['duration']:.3f}s "
        f"lufs={result['loudness']['input_i']:.1f} tp={result['loudness']['input_tp']:.1f}"
    )
    typer.echo(f"receipt: {result['receipt']}")


@app.command()
def run(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    profile: str = typer.Option("default", "--profile"),
    model: Optional[str] = typer.Option(None, "--model", help="small|medium|large-v3 (default: config.whisper_model_size, else small)"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    skip: list[str] = typer.Option([], "--skip", help=f"Stage(s) to skip: {run_mod.ALL_STAGES}"),
    force: bool = typer.Option(False, "--force", help="Ignore cached stage outputs and rerun everything"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview which stages would run/be cached; no side effects"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Run the full per-part pipeline (probe->clean->plan-pauses->transcribe->
    plan-fillers->plan-repeats->autopilot->audit->apply) for every part in an episode
    manifest, then assemble. Stage outputs are cached; --force reruns
    everything. Writes <out-dir>/<episode>/RUN_REPORT.md.
    """
    _validate_model_size(model)
    profile_config_path = config_path if config_path is not None else _resolve_profile_config_path(profile)
    config = _load_app_config(profile_config_path)
    model_size = model or config.whisper_model_size

    try:
        report = run_mod.run_episode(
            episode_yaml,
            config,
            profile_name=profile,
            profile_config_path=profile_config_path,
            model_size=model_size,
            out_dir=out_dir,
            skip=skip,
            force=force,
            dry_run=dry_run,
        )
    except (run_mod.RunError, assemble_mod.AssembleError, voice_chain_mod.VoiceChainError) as exc:
        typer.echo(f"RUN FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    # A preview must not clobber the report of the last real run (its per-stage
    # timings are not recoverable from the cache), so it gets its own file.
    report_name = "RUN_REPORT.dry-run.md" if dry_run else "RUN_REPORT.md"
    report_path = run_mod.write_run_report(report, report.episode_root / report_name)
    typer.echo(f"RUN {'DRY-RUN ' if dry_run else ''}OK: report={report_path}")
    if report.assemble_result:
        typer.echo(f"output: {report.assemble_result['output']}")


@app.command()
def autopilot(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    profile: str = typer.Option("default", "--profile"),
    part: Optional[str] = typer.Option(None, "--part", help="Only this part stem; default is every part"),
    ai: bool = typer.Option(False, "--ai", help="Request fresh AI suggestions instead of reusing the archived ones"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Tier a run's proposals into auto/review/rejected and save the decisions.

    Reads out/<episode>/parts/<stem>/plan.json, applies the profile's
    `autopilot:` policy (see autopilot.py) and writes the new plan plus
    autopilot.json. Prints one JSON summary per part; exits 1 if any part
    failed. Without --ai nothing is ever sent anywhere: only AI suggestions
    already archived for the current source, transcript and profile are used.
    """
    profile_config_path = config_path if config_path is not None else _resolve_profile_config_path(profile)
    try:
        config = _load_app_config(profile_config_path)
    except (AISuggestConfigError, AutopilotConfigError) as exc:
        typer.echo(f"AUTOPILOT FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if config.autopilot.mode == "off":
        typer.echo(
            f"AUTOPILOT FAILED: autopilot.mode is 'off' for profile {profile!r}; "
            "set it to review, assist or full",
            err=True,
        )
        raise typer.Exit(code=1)

    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is not None:
        if part not in stems:
            typer.echo(f"AUTOPILOT FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        stems = [part]

    failed = False
    for stem in stems:
        part_dir = parts_dir / stem
        plan_path = part_dir / "plan.json"
        clean_wav = part_dir / f"{stem}.clean.wav"
        try:
            if not plan_path.is_file() or not clean_wav.is_file():
                raise RuntimeError(f"run the pipeline first; {plan_path} or {clean_wav} is missing")
            previous_revision = hashlib.sha256(plan_path.read_bytes()).hexdigest()
            edit_plan = plan_mod.load_plan(plan_path)
            if ai:
                suggestions = _fresh_ai_suggestions(part_dir, profile, config, plan_path, clean_wav)
            else:
                suggestions = autopilot_mod.load_archived_suggestions(part_dir, profile, edit_plan.source.sha256)
            # The editor queue's skipped proposals are part of the policy input
            # here too, so the CLI cannot undo a refusal the human made.
            declined = set(autopilot_mod.record_declined(autopilot_mod.read_record(part_dir)))
            result = autopilot_mod.run_autopilot(edit_plan, clean_wav, config, suggestions, declined=declined,
                                                 transcript=run_mod.part_transcript(part_dir))
            # Same write path as the editor endpoint: the replaced revision is
            # archived under editor-history/, so this run has an undo point.
            plan_mod.save_plan_with_history(plan_path, previous_revision, result.plan)
            record_path = autopilot_mod.write_record(part_dir, result.record)
        except Exception as exc:  # noqa: BLE001 - one bad part must not hide the others
            failed = True
            detail = getattr(exc, "detail", None) or str(exc)
            typer.echo(json.dumps({"part": stem, "ok": False, "error": str(detail)}, ensure_ascii=False))
            continue
        typer.echo(json.dumps({"part": stem, "ok": True, "mode": result.record["mode"],
                               "record": str(record_path), "summary": result.record["summary"]},
                              ensure_ascii=False))
    if failed:
        raise typer.Exit(code=1)


@app.command()
def editorial(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    profile: str = typer.Option("default", "--profile"),
    part: Optional[str] = typer.Option(None, "--part", help="Only this part stem; default is every part"),
    style: str = typer.Option("natural", "--style", help="minimal | natural | tight"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Ask the configured proposer for an editorial read of each part.

    On-demand and never part of `run`: it costs an inference call. Marks are
    validated fail closed, cut/tighten marks become audited candidates in the
    part's AI archive (where the Queue and `autopilot` already look for them),
    and everything else is stored for a human. `plan.json` is never written.
    Prints one JSON summary per part; exits 1 if any part failed.
    """
    from . import ai_editorial as ai_editorial_mod

    if style not in ai_editorial_mod.STYLES:
        typer.echo(f"EDITORIAL FAILED: --style must be one of {ai_editorial_mod.STYLES}", err=True)
        raise typer.Exit(code=1)
    profile_config_path = config_path if config_path is not None else _resolve_profile_config_path(profile)
    try:
        config = _load_app_config(profile_config_path)
    except (AISuggestConfigError, AutopilotConfigError, SpliceConfigError) as exc:
        typer.echo(f"EDITORIAL FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if ai_editorial_mod.resolve_proposer(config) is None:
        typer.echo(
            f"EDITORIAL FAILED: no editorial proposer is configured for profile {profile!r}; "
            "set ai_suggest.command or ai_suggest.proposer",
            err=True,
        )
        raise typer.Exit(code=1)

    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is not None:
        if part not in stems:
            typer.echo(f"EDITORIAL FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        stems = [part]

    # Lazy for the same reason as `_fresh_ai_suggestions`: server.routes imports
    # this module, and the CLI must stay importable without FastAPI loaded.
    from .server.routes import run_editorial_pass

    failed = False
    for stem in stems:
        part_dir = parts_dir / stem
        plan_path = part_dir / "plan.json"
        clean_wav = part_dir / f"{stem}.clean.wav"
        transcript_path = part_dir / "transcript.json"
        try:
            for required in (plan_path, clean_wav, transcript_path):
                if not required.is_file():
                    raise RuntimeError(f"run the pipeline first; {required} is missing")
            result = run_editorial_pass(part_dir, profile, style, config, plan_path, transcript_path, clean_wav)
        except Exception as exc:  # noqa: BLE001 - one bad part must not hide the others
            failed = True
            detail = getattr(exc, "detail", None) or str(exc)
            typer.echo(json.dumps({"part": stem, "ok": False, "error": str(detail)}, ensure_ascii=False))
            continue
        typer.echo(json.dumps({
            "part": stem, "ok": True, "run_id": result["run_id"], "style": result["style"],
            "summary": result["summary"],
            "counts": {"marks": len(result["marks"]), "candidates": len(result["candidates"]),
                       "chapters": len(result["chapters"]), "flags": len(result["flags"]),
                       "protect": len(result["protect"]), "dropped": len(result["dropped"])},
        }, ensure_ascii=False))
    if failed:
        raise typer.Exit(code=1)


@app.command()
def joins(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    part: Optional[str] = typer.Option(None, "--part", help="Only this part stem; default is every part"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
) -> None:
    """Print the splice engine's joins from each part's last receipt.

    Read-only: it reports what the last render decided and measured, and never
    renders or edits anything. A part whose receipt has no joins (rendered
    before the splice engine, or with `splice.enabled: false`) says so.
    """
    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is not None:
        if part not in stems:
            typer.echo(f"JOINS FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        stems = [part]

    missing = True
    for stem in stems:
        receipt_path = parts_dir / stem / "receipt.json"
        rows = run_mod._receipt_joins(receipt_path)
        typer.echo(f"# {stem}")
        if not rows:
            typer.echo(f"  no joins recorded in {receipt_path}")
            continue
        missing = False
        typer.echo(f"  {'cut':<18} {'requested':>17} {'refined':>17} {'gap':>10} {'xfade':>10} {'score':>6}  flags")
        for row in rows:
            requested = row.get("requested") or [0.0, 0.0]
            refined = row.get("refined") or requested
            score = row.get("score")
            # A mute inserts nothing: its `gap_ms` is the muted duration, not
            # room tone laid into a join, and printing it as a gap reads as an
            # insertion that never happened.
            gap = "     -   " if row.get("gap_source") == "mute" else f"{float(row.get('gap_ms', 0.0)):6.0f} ms"
            typer.echo(
                f"  {str(row.get('cut_id') or '-'):<18}"
                f" {requested[0]:7.3f}-{requested[1]:<9.3f}"
                f" {refined[0]:7.3f}-{refined[1]:<9.3f}"
                f" {gap}"
                f" {float(row.get('crossfade_ms', 0.0)):6.0f} ms"
                f" {('-' if score is None else f'{float(score):.2f}'):>6}"
                f"  {','.join(row.get('flags') or []) or '-'}"
            )
    if missing:
        raise typer.Exit(code=1)


@app.command()
def splits(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    part: Optional[str] = typer.Option(None, "--part", help="Part stem; required to add, default is every part when listing"),
    at: Optional[str] = typer.Option(None, "--at", help="Where the new episode starts, in source time: 33:00, 1:02:30 or 1980.25"),
    title: str = typer.Option("", "--title", help="Title of the episode the split starts"),
    episode: Optional[int] = typer.Option(None, "--episode", help="Episode number; default is one more than the episode before"),
    list_only: bool = typer.Option(False, "--list", help="Print the splits already in each part's plan and exit"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Mark where one recording becomes several episodes (Part E2).

    A split is a boundary in *source* time on one part: the first episode
    starts at 0 with the manifest's own number and title, each split starts a
    new episode that runs to the next split or the end of the recording. The
    plan goes through exactly the editor's gate -- `audit_plan`, which refuses
    a boundary that is out of order, inside removed or protected audio, or
    less than 30 s from its neighbour -- and is written through
    `save_plan_with_history`, so the change has an undo point.
    """
    # Loaded for its side effect: a profile that will not parse must fail here,
    # before a split is written into a plan that cannot then be rendered.
    _load_app_config(config_path)
    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is not None and part not in stems:
        typer.echo(f"SPLITS FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
        raise typer.Exit(code=1)

    if list_only or at is None:
        if not list_only:
            typer.echo("SPLITS FAILED: --at is required to add a split (or pass --list)", err=True)
            raise typer.Exit(code=1)
        missing = True
        for stem in ([part] if part is not None else stems):
            plan_path = parts_dir / stem / "plan.json"
            typer.echo(f"# {stem}")
            if not plan_path.is_file():
                typer.echo(f"  no plan at {plan_path}")
                continue
            missing = False
            rows = plan_mod.load_plan(plan_path).splits
            if not rows:
                typer.echo("  no splits")
                continue
            for row in rows:
                number = "auto" if row.episode is None else str(row.episode)
                typer.echo(f"  {row.id:<14} at {row.at:10.3f}s  ep {number:<5} {row.title}")
        if missing:
            raise typer.Exit(code=1)
        return

    if part is None:
        if len(stems) != 1:
            typer.echo(f"SPLITS FAILED: --part is required for a multi-part episode (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        part = stems[0]

    try:
        at_seconds = assemble_mod.parse_timecode(at)
    except assemble_mod.AssembleError as exc:
        typer.echo(f"SPLITS FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    part_dir = parts_dir / part
    plan_path = part_dir / "plan.json"
    clean_wav = part_dir / f"{part}.clean.wav"
    if not plan_path.is_file() or not clean_wav.is_file():
        typer.echo(f"SPLITS FAILED: run the pipeline first; {plan_path} or {clean_wav} is missing", err=True)
        raise typer.Exit(code=1)

    previous_revision = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    edit_plan = plan_mod.load_plan(plan_path)
    existing = {split.id for split in edit_plan.splits}
    index = 1
    while f"split-{index:04d}" in existing:
        index += 1
    new_split = plan_mod.SplitPoint(id=f"split-{index:04d}", at=at_seconds, title=title, episode=episode)
    edit_plan.splits = sorted([*edit_plan.splits, new_split], key=lambda split: split.at)

    # The manifest's own number goes in so the gate can refuse a split that
    # claims it (or another split's): both episodes would render to the same
    # ep<NN>/ep<NN>.mp3 and the second would overwrite the first.
    result = audit_mod.audit_plan(edit_plan, clean_wav, episode=manifest.episode)
    if not result.ok:
        for error in result.errors:
            typer.echo(f"SPLITS FAILED: {error}", err=True)
        raise typer.Exit(code=1)

    plan_mod.save_plan_with_history(plan_path, previous_revision, edit_plan)
    typer.echo(json.dumps({
        "part": part, "ok": True, "id": new_split.id, "at": at_seconds,
        "title": title, "episode": episode, "splits": len(edit_plan.splits),
    }, ensure_ascii=False))


def _fresh_ai_suggestions(part_dir: Path, profile: str, config: AppConfig, plan_path: Path, clean_wav: Path) -> list[dict]:
    """Run the proposer + reviewers through the Review page's own helper.

    Imported lazily: server.routes imports this module, and the CLI must stay
    usable (and importable) without FastAPI in the picture.
    """
    if not config.ai_suggest_command:
        raise RuntimeError("--ai requires ai_suggest.command in the profile")
    transcript_path = part_dir / "transcript.json"
    if not transcript_path.is_file():
        raise RuntimeError(f"--ai requires {transcript_path}; transcribe the part first")
    from .server.routes import generate_ai_suggestions

    return generate_ai_suggestions(part_dir, profile, config, plan_path, transcript_path, clean_wav)["suggestions"]


EXAMPLE_PART_NAMES = ["example-part-1.wav", "example-part-2.wav"]
# Seconds per placeholder part; examples/episode.example.yaml's chapters must fit
# inside len(EXAMPLE_PART_NAMES) * EXAMPLE_PART_DURATION_S (tests/test_run.py).
EXAMPLE_PART_DURATION_S = 20.0


@app.command("make-example")
def make_example(
    out_dir: Path = typer.Option(Path("examples"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Generate the synthetic WAVs examples/episode.example.yaml's `parts` point at
    (tone + white noise, no real recording needed), so `run.ps1
    examples\\episode.example.yaml` works right after a fresh clone. Skips any
    file that already exists.
    """
    config = _load_app_config(config_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in EXAMPLE_PART_NAMES:
        path = out_dir / name
        if path.is_file():
            continue
        generate_synthetic_audio(path, duration=EXAMPLE_PART_DURATION_S, config=config)
        typer.echo(f"generated {path}")
    typer.echo("MAKE-EXAMPLE OK")


if __name__ == "__main__":
    app()


cache_app = typer.Typer(add_completion=False, help="Inspect and repair the per-stage output cache")
app.add_typer(cache_app, name="cache")
plan_app = typer.Typer(add_completion=False, help="Work on a part's saved edit plan")
app.add_typer(plan_app, name="plan")


@cache_app.command("rekey")
def cache_rekey(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    profile: str = typer.Option("default", "--profile"),
    model: Optional[str] = typer.Option(None, "--model", help="small|medium|large-v3 (default: config.whisper_model_size)"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report what would be rekeyed; write nothing"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Carry an existing stage cache onto the per-stage config fingerprints.

    Part F2 replaced "the digest of the whole profile file" with "the digest of
    the settings this stage reads", so every cache record written by an older
    build misses once -- on a real episode, 20 minutes of `clean` and
    `transcribe` for nothing. This rewrites the profile half of each record
    whose source half still matches and whose outputs are all on disk. It never
    looks inside an output: it only asserts that the inputs are the ones the
    record already claimed.

    A record that does not carry the digest of the profile file *as it stands*
    is reported `settings-changed` and left alone: it was written under
    settings nobody can reconstruct, and rekeying it would mark a stage cached
    whose output the current settings would change. Editing a profile and then
    rekeying is therefore safe -- and useless, which is the point.
    """
    _validate_model_size(model)
    profile_config_path = config_path if config_path is not None else _resolve_profile_config_path(profile)
    config = _load_app_config(profile_config_path)
    try:
        summary = run_mod.rekey_stage_caches(
            episode_yaml, config, profile_name=profile,
            model_size=model or config.whisper_model_size, out_dir=out_dir, dry_run=dry_run,
            config_path=profile_config_path,
        )
    except (run_mod.RunError, assemble_mod.AssembleError) as exc:
        typer.echo(f"REKEY FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    for part in summary["parts"]:
        typer.echo(f"# {part['part']}")
        for stage, outcome in part["stages"].items():
            typer.echo(f"  {stage:<13} {outcome}")
    typer.echo(f"  {'assemble':<13} {summary['assemble']}")
    typer.echo(json.dumps({"rekeyed": summary["rekeyed"], "dry_run": dry_run}, ensure_ascii=False))


def _archived_plan_path(part_dir: Path, revision: str) -> Path:
    """The `editor-history/` file a `--from` argument names.

    A full 64-character revision, a unique prefix of one, or the file name
    itself: the digests in that directory are unreadable to a human and the
    one they have in hand usually came from a truncated listing.

    At least 8 hex characters, though: `--from ""` and `--from ".json"` used to
    prefix-match every archive at once and, whenever exactly one existed,
    silently restore it (Part F review L4).
    """
    history = Path(part_dir) / "editor-history"
    wanted = str(revision).strip()
    if wanted.endswith(".json"):
        wanted = wanted[: -len(".json")]
    if not re.fullmatch(r"[0-9a-f]{8,64}", wanted):
        raise RuntimeError(
            f"--from {revision!r} is not a revision: give at least 8 hex characters "
            "of the archived version's digest"
        )
    if not history.is_dir():
        raise RuntimeError(f"no archived versions under {history}")
    matches = sorted(path for path in history.glob("*.json") if path.stem.startswith(wanted))
    if not matches:
        raise RuntimeError(f"no archived version starting with {wanted!r} under {history}")
    if len(matches) > 1:
        raise RuntimeError(
            f"{wanted!r} matches {len(matches)} archived versions "
            f"({', '.join(path.stem[:12] for path in matches)}); use a longer prefix"
        )
    return matches[0]


@plan_app.command("migrate")
def plan_migrate(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    part: Optional[str] = typer.Option(None, "--part", help="Part stem; required for a multi-part episode"),
    from_revision: Optional[str] = typer.Option(None, "--from", help="editor-history revision (or a unique prefix) to migrate; default is the current plan.json"),
    revision: Optional[str] = typer.Option(None, "--revision", help="Refuse unless plan.json's current digest is this (guards against overwriting a save you have not seen)"),
    profile: str = typer.Option("default", "--profile"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    config_path: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Carry a saved plan onto the current clean WAV (Part F3).

    Re-running `clean` can produce a byte-different WAV of the same programme,
    which leaves every plan made against the old render pointing at a digest
    that no longer exists. This updates the plan's `source` in place, keeping
    every item and split and stamping each item with
    `provenance: migrated_from:<old digest>`. The plan being replaced is
    archived to `editor-history/` first, and a plan whose duration does not
    match the audio is refused rather than reinterpreted.
    """
    profile_config_path = config_path if config_path is not None else _resolve_profile_config_path(profile)
    config = _load_app_config(profile_config_path)
    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is None:
        if len(stems) != 1:
            typer.echo(f"MIGRATE FAILED: --part is required for a multi-part episode (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        part = stems[0]
    if part not in stems:
        typer.echo(f"MIGRATE FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
        raise typer.Exit(code=1)

    part_dir = parts_dir / part
    plan_path = part_dir / "plan.json"
    clean_wav = part_dir / f"{part}.clean.wav"
    if not plan_path.is_file() or not clean_wav.is_file():
        typer.echo(f"MIGRATE FAILED: run the pipeline first; {plan_path} or {clean_wav} is missing", err=True)
        raise typer.Exit(code=1)

    previous_revision = hashlib.sha256(plan_path.read_bytes()).hexdigest()
    if revision is not None and revision != previous_revision:
        typer.echo(
            f"MIGRATE FAILED: {plan_path} is at revision {previous_revision[:12]}, not {revision[:12]}; "
            "reload before migrating (nothing was written)", err=True)
        raise typer.Exit(code=1)

    try:
        source_path = plan_path if from_revision is None else _archived_plan_path(part_dir, from_revision)
        source_plan = plan_mod.load_plan(source_path)
        new_source = run_mod.source_info_for(clean_wav, config)
    except (RuntimeError, OSError, ValueError) as exc:
        typer.echo(f"MIGRATE FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    # Nothing to migrate: the plan on disk already describes this WAV. Writing
    # anyway would stamp `provenance` on every item and invalidate audit/apply/
    # assemble for no change at all -- 7.6 minutes on a real episode
    # (Part F review L5).
    if from_revision is None and source_plan.source.sha256 == new_source.sha256:
        typer.echo(json.dumps({
            "part": part, "ok": True, "no_op": True, "plan": str(plan_path),
            "source_sha256": new_source.sha256[:12],
            "reason": "plan.json already describes this clean WAV",
        }, ensure_ascii=False))
        return

    try:
        migrated = plan_mod.migrate_plan(source_plan, new_source, clean_wav)
    except (plan_mod.MigrationError, RuntimeError, OSError, ValueError) as exc:
        typer.echo(f"MIGRATE FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    plan_mod.save_plan_with_history(plan_path, previous_revision, migrated)
    evidence = autopilot_mod.migrate_ai_evidence(
        part_dir, profile, source_plan.source.sha256, new_source.sha256)
    typer.echo(json.dumps({
        "part": part,
        "ok": True,
        "from": str(source_path),
        "migrated_from": source_plan.source.sha256[:12],
        "source_sha256": new_source.sha256[:12],
        "items": len(migrated.items),
        "splits": len(migrated.splits),
        "archived": f"editor-history/{previous_revision}.json",
        "evidence": evidence,
        "plan": str(plan_path),
    }, ensure_ascii=False))


@plan_app.command("migrate-evidence")
def plan_migrate_evidence(
    episode_yaml: Path = typer.Argument(..., exists=True, readable=True),
    part: Optional[str] = typer.Option(None, "--part", help="Part stem; required for a multi-part episode"),
    from_source: Optional[str] = typer.Option(None, "--from", help="The old source digest (8+ hex chars); default: read it from the plan's migrated_from provenance"),
    profile: str = typer.Option("default", "--profile"),
    out_dir: Path = typer.Option(Path("out"), "--out-dir"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would be copied; write nothing"),
) -> None:
    """Repair the AI evidence of a plan that was migrated before Part F review M3.

    `plan migrate` now carries `ai-suggestions/` and `editorial/` onto the new
    fingerprint itself, so this is only for parts migrated by an older build:
    their plan already names the new digest, so there is nothing left to
    migrate *the plan* with. The old digest is recovered from the
    `provenance: migrated_from:<12 hex>` stamp the migration left on every
    item, resolved against the `source_hash` each archive records.

    Writes nothing outside `ai-suggestions/` and `editorial/`, never deletes an
    old archive, and never overwrites an archive already under the new name.
    """
    manifest = assemble_mod.load_manifest(episode_yaml)
    parts_dir = Path(out_dir) / Path(episode_yaml).stem / "parts"
    stems = [Path(entry).stem for entry in manifest.parts]
    if part is None:
        if len(stems) != 1:
            typer.echo(f"MIGRATE FAILED: --part is required for a multi-part episode (parts: {stems})", err=True)
            raise typer.Exit(code=1)
        part = stems[0]
    if part not in stems:
        typer.echo(f"MIGRATE FAILED: no part {part!r} in {episode_yaml} (parts: {stems})", err=True)
        raise typer.Exit(code=1)

    part_dir = parts_dir / part
    plan_path = part_dir / "plan.json"
    if not plan_path.is_file():
        typer.echo(f"MIGRATE FAILED: {plan_path} is missing; run the pipeline first", err=True)
        raise typer.Exit(code=1)

    try:
        current = plan_mod.load_plan(plan_path)
        prefix = from_source
        if prefix is None:
            stamps = autopilot_mod.plan_migrated_from(current)
            if len(stamps) != 1:
                raise ValueError(
                    f"{plan_path} carries {len(stamps)} distinct migrated_from stamps "
                    f"({', '.join(stamps) or 'none'}); name the old digest with --from")
            prefix = stamps[0]
        old_sha = autopilot_mod.resolve_archived_source(part_dir, prefix)
    except (OSError, ValueError) as exc:
        typer.echo(f"MIGRATE FAILED: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    result = autopilot_mod.migrate_ai_evidence(part_dir, profile, old_sha, current.source.sha256,
                                               dry_run=dry_run)
    typer.echo(json.dumps({
        "part": part, "ok": True, "dry_run": dry_run,
        "from": old_sha[:12], "to": current.source.sha256[:12],
        "evidence": result,
    }, ensure_ascii=False))
