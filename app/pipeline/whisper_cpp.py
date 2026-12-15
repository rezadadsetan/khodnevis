"""Run CPU whisper.cpp with the same GGML weights used by Handy."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

from ..config import settings


def _cli_path(path: str | Path) -> str:
    # Relative paths avoid the non-ASCII working-directory prefix on Windows.
    path = Path(path)
    if os.name == "nt" and path.is_absolute() and path.drive == Path.cwd().drive:
        return os.path.relpath(path)
    return str(path)


def decode(wav: Path, language: str):
    with tempfile.TemporaryDirectory() as folder:
        prefix = Path(folder) / "transcript"
        command = [
            settings.whisper_cpp_cli, "-ng", "-m", _cli_path(settings.whisper_cpp_model),
            "-l", language or "auto", "-t", str(settings.whisper_threads or 4),
            "-f", _cli_path(wav), "-oj", "-of", str(prefix),
        ]
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        result = json.loads(prefix.with_suffix(".json").read_text(encoding="utf8"))
    rows = [
        dict(start=item["offsets"]["from"] / 1000, end=item["offsets"]["to"] / 1000,
             text=item["text"].strip(), speaker="SPEAKER_00")
        for item in result["transcription"] if item["text"].strip()
    ]
    return rows, result["result"]["language"]
