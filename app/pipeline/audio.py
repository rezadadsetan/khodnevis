"""Audio helpers built on FFmpeg and PCM WAV."""
from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path


def ffmpeg_path() -> str:
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    from imageio_ffmpeg import get_ffmpeg_exe
    return get_ffmpeg_exe()


def to_wav16k(src: Path, dst: Path) -> Path:
    """Convert any audio/video file to 16 kHz mono WAV (what Whisper and pyannote expect)."""
    cmd = [
        ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(dst),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed to read the file: {res.stderr.strip()[-500:]}")
    return dst


def duration_seconds(path: Path) -> float:
    # The worker always probes the normalized PCM WAV.
    with wave.open(str(path), "rb") as stream:
        return stream.getnframes() / stream.getframerate()
