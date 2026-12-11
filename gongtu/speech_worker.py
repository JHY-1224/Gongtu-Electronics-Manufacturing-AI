"""Bound short audio input before handing it to the project owner's ASR runtime."""

import contextlib
import json
import runpy
import subprocess
import sys
import wave
from pathlib import Path

DEMUXERS = {
    ".wav": "wav", ".m4a": "mov", ".mp3": "mp3", ".webm": "matroska",
    ".ogg": "ogg", ".opus": "ogg", ".flac": "flac",
}


def main():
    from imageio_ffmpeg import get_ffmpeg_exe

    source, scratch, engine = (Path(s) for s in sys.argv[1:])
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
    with contextlib.redirect_stdout(sys.stderr):
        sys.argv = [str(engine), str(wav), "--output", str(output), "--language", "Chinese", "--no-align"]
        runpy.run_path(str(engine), run_name="__main__")
    transcript, = output.rglob("逐字稿.txt")
    status = json.loads((transcript.parent / "status.json").read_text())
    if status["status"] != "complete":
        raise RuntimeError("ASR 任务未完成")
    print(json.dumps({
        "transcript": transcript.read_text(encoding="utf-8").strip(),
        "duration_seconds": round(duration, 3),
        "review_intervals": status["review_intervals"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
