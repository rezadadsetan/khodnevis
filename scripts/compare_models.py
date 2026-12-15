"""Week-1 accuracy test: transcribe one recording with several Whisper models and compare.

Usage (from the project folder):
    .venv/bin/python scripts/compare_models.py path/to/recording.m4a --models small medium large-v3 --language fa

Writes one transcript per model to ./data/compare/<file>.<model>.txt and prints speed.
Read them side by side and count obvious mistakes in a few paragraphs: that tells you
which model is good enough for your speakers, microphones and vocabulary.
Optional: --reference ref.txt (a hand-corrected transcript) prints a word error rate (WER).
"""
import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from faster_whisper import WhisperModel  # noqa: E402

from app.pipeline import audio  # noqa: E402
from app.pipeline.transcribe import _resolve_device, load_wav  # noqa: E402


def wer(ref: str, hyp: str) -> float:
    r, h = ref.split(), hyp.split()
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(len(r), 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--models", nargs="+", default=["small", "medium", "large-v3"])
    ap.add_argument("--language", default="fa")
    ap.add_argument("--reference", help="hand-corrected transcript to compute WER")
    ap.add_argument("--minutes", type=float, default=0, help="only use the first N minutes (faster test)")
    args = ap.parse_args()

    src = Path(args.file)
    out_dir = Path("data/compare")
    out_dir.mkdir(parents=True, exist_ok=True)
    device, compute = _resolve_device()

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        audio.to_wav16k(src, wav)
        if args.minutes:
            cut = Path(tmp) / "cut.wav"
            import subprocess
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-t", str(args.minutes * 60), str(cut)], check=True)
            wav = cut
        dur = audio.duration_seconds(wav)
        print(f"Audio: {dur / 60:.1f} min · device={device} compute={compute}\n")
        ref = Path(args.reference).read_text(encoding="utf-8") if args.reference else None

        for name in args.models:
            t0 = time.time()
            model = WhisperModel(name, device=device, compute_type=compute)
            load = time.time() - t0
            t0 = time.time()
            segs, _ = model.transcribe(load_wav(wav), language=None if args.language == "auto" else args.language,
                                       beam_size=5, vad_filter=True, condition_on_previous_text=False)
            text = "\n".join(s.text.strip() for s in segs)
            took = time.time() - t0
            path = out_dir / f"{src.stem}.{name}.txt"
            path.write_text(text, encoding="utf-8")
            line = f"{name:>10}: {took:6.0f}s ({took / max(dur, 1):.2f}x real-time, load {load:.0f}s) -> {path}"
            if ref:
                line += f"  WER={wer(ref, text) * 100:.1f}%"
            print(line)
            del model


if __name__ == "__main__":
    main()
