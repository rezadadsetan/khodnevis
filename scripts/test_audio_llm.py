"""Test whether an LLM on your gateway can transcribe audio directly (e.g. Gemini).

Usage:
    .venv/bin/python scripts/test_audio_llm.py recording.m4a --model google/gemini-3.8-flash --minutes 3

Uses LLM_BASE_URL / LLM_API_KEY from .env. Sends the first N minutes as a small mp3 using
the OpenAI-compatible "input_audio" message format. Prints the transcript and saves it to
data/compare/<file>.<model>.txt so you can compare it with the Whisper output.
"""
import argparse
import base64
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.pipeline import llm  # noqa: E402

PROMPT = (
    "Transcribe this Persian phone call verbatim, in Persian script with standard spelling. "
    "Start a new line at every change of speaker and prefix each line with the speaker, like "
    "'گوینده ۱:' and 'گوینده ۲:'. Write company names and English terms correctly. "
    "Do not summarise, translate or add anything."
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--model", required=True)
    ap.add_argument("--minutes", type=float, default=3)
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        mp3 = Path(tmp) / "clip.mp3"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", args.file, "-t", str(args.minutes * 60),
                        "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3)], check=True)
        data = base64.b64encode(mp3.read_bytes()).decode()

    print(f"Sending {args.minutes} min of audio to {args.model} via {settings.llm_base_url} ...")
    t0 = time.time()
    try:
        text = llm.chat(
            [{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "input_audio", "input_audio": {"data": data, "format": "mp3"}},
            ]}],
            json_mode=False,
            model=args.model,
        )
    except llm.LLMError as e:
        print("\nFAILED:", e)
        print("\nIf the error mentions input_audio / content type, this gateway or model does not accept audio.")
        sys.exit(1)
    out = Path("data/compare")
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{Path(args.file).stem}.{args.model.replace('/', '_')}.txt"
    path.write_text(text, encoding="utf-8")
    print(f"\nDone in {time.time() - t0:.0f}s -> {path}\n")
    print(text)


if __name__ == "__main__":
    main()
