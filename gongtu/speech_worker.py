"""Bound short audio input before handing it to the project owner's ASR runtime."""

import contextlib
import json
import runpy
import subprocess
import sys
import wave
from pathlib import Path

from .asr_context import ASR_CONTEXT, ASR_CONTEXT_SHA256, normalize_terms
from .asr_guard import audio_rejection, prompt_echo
from .asr_identifiers import correct_identifiers, needs_auxiliary, retry_parameters

DEMUXERS = {
    ".wav": "wav", ".m4a": "mov", ".mp3": "mp3", ".webm": "matroska",
    ".ogg": "ogg", ".opus": "ogg", ".flac": "flac",
}


def transcribe(engine, wav, output, context, backend="qwen"):
    with contextlib.redirect_stdout(sys.stderr):
        sys.argv = [str(engine), str(wav), "--output", str(output), "--language", "Chinese", "--no-align",
                    "--engine", backend]
        if context:
            sys.argv.extend(["--hotword", context])
        runpy.run_path(str(engine), run_name="__main__")
    transcript, = output.rglob("逐字稿.txt")
    status = json.loads((transcript.parent / "status.json").read_text())
    if status["status"] != "complete":
        raise RuntimeError("ASR 任务未完成")
    return transcript.read_text(encoding="utf-8").strip(), status


def retry_audio(wav, scratch, rate):
    if rate == 16000:
        return wav
    target = scratch / "retry.wav"
    with wave.open(str(wav)) as original, wave.open(str(target), "wb") as revised:
        revised.setparams(original.getparams())
        revised.setframerate(rate)
        revised.writeframes(original.readframes(original.getnframes()))
    return target


def main():
    from imageio_ffmpeg import get_ffmpeg_exe

    source, scratch, engine = (Path(s) for s in sys.argv[1:4])
    auxiliary_only = sys.argv[4:] == ["--auxiliary-only"]
    wav = scratch / "bounded.wav"
    output = scratch / "transcript"
    try:
        subprocess.run(
            [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-f", DEMUXERS[source.suffix], "-i", str(source), "-map", "0:a:0",
             "-t", "61", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
            check=True, capture_output=True, timeout=20,
        )
        with wave.open(str(wav)) as audio:
            duration = audio.getnframes() / audio.getframerate()
        if not 0 < duration <= 60:
            raise ValueError
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"invalid_audio": True}))
        return
    if reason := audio_rejection(wav):
        print(json.dumps({"transcript": "", "rejection_reason": reason}))
        return
    if auxiliary_only:
        text, meta = transcribe(engine, wav, output, "", "whisper")
        print(json.dumps({"text": text, "revision": meta["settings"]["model_revisions"]["whisper-turbo"]}))
        return
    model_transcript, status = transcribe(engine, wav, output, ASR_CONTEXT)
    if prompt_echo(model_transcript, ASR_CONTEXT):
        print(json.dumps({"transcript": "", "rejection_reason": "prompt_echo"}))
        return
    draft, corrections = normalize_terms(model_transcript)
    retry_text = ""
    retry_error = False
    if parameters := retry_parameters(draft):
        context, rate = parameters
        try:
            retry_text, _ = transcribe(engine, retry_audio(wav, scratch, rate), scratch / "retry-transcript", context)
            if prompt_echo(retry_text, context, ASR_CONTEXT):
                retry_text = ""
                retry_error = True
        except (OSError, ValueError, RuntimeError, SystemExit):
            retry_error = True
    auxiliary_text = ""
    auxiliary_error = False
    auxiliary_revision = None
    normalized_draft = draft
    draft, identifier_edits, suggestions = correct_identifiers(normalized_draft, retry_text)
    if needs_auxiliary(normalized_draft, suggestions):
        try:
            auxiliary_text, auxiliary_status = transcribe(engine, wav, scratch / "auxiliary-transcript", "", "whisper")
            auxiliary_revision = auxiliary_status["settings"]["model_revisions"]["whisper-turbo"]
            draft, identifier_edits, suggestions = correct_identifiers(normalized_draft, retry_text, auxiliary_text)
        except (OSError, ValueError, RuntimeError, ImportError, KeyError, SystemExit):
            auxiliary_error = True
    print(json.dumps({
        "transcript": draft,
        "model_transcript": model_transcript,
        "term_corrections": corrections + identifier_edits,
        "identifier_suggestions": suggestions,
        "retry_transcript": retry_text,
        "retry_error": retry_error,
        "auxiliary_transcript": auxiliary_text,
        "auxiliary_error": auxiliary_error,
        "auxiliary_model": "whisper-turbo" if auxiliary_revision else None,
        "auxiliary_revision": auxiliary_revision,
        "asr_context_sha256": ASR_CONTEXT_SHA256,
        "duration_seconds": round(duration, 3),
        "review_intervals": status["review_intervals"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
