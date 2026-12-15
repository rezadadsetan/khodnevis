"""Speech-to-text with faster-whisper (runs fully offline once the model is downloaded)."""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
from pathlib import Path
from typing import Callable

from ..config import settings

log = logging.getLogger(__name__)

_model = None
_model_device: str | None = None
_model_lock = threading.Lock()
_gpu_broken = False  # set when CUDA libraries fail, so we stay on CPU for this run


def _add_nvidia_dll_dirs() -> None:
    """On Windows, make CUDA DLLs installed via pip (nvidia-cublas-cu12, nvidia-cudnn-cu12)
    findable by CTranslate2. On Linux the libraries are found through the normal paths."""
    if sys.platform != "win32":
        return
    import site

    roots = [Path(p) for p in site.getsitepackages()] + [Path(site.getusersitepackages())]
    for root in roots:
        nvidia = root / "nvidia"
        if not nvidia.is_dir():
            continue
        for bin_dir in nvidia.glob("*/bin"):
            try:
                os.add_dll_directory(str(bin_dir))
            except OSError:
                pass
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


_add_nvidia_dll_dirs()

_GPU_ERRORS = ("cublas", "cudnn", "cuda", "cudart", "out of memory")


def _resolve_device() -> tuple[str, str]:
    device = settings.whisper_device
    compute = settings.whisper_compute_type
    if _gpu_broken:
        return "cpu", "int8" if compute in ("auto", "float16") else compute
    if device == "auto":
        try:
            import ctranslate2

            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:  # pragma: no cover
            device = "cpu"
    if compute == "auto":
        compute = "float16" if device == "cuda" else "int8"
    return device, compute


def get_model():
    global _model, _model_device
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            device, compute = _resolve_device()
            log.info("Loading Whisper model %s on %s (%s)", settings.whisper_model, device, compute)
            _model = WhisperModel(settings.whisper_model, device=device, compute_type=compute, **({"cpu_threads": settings.whisper_threads} if settings.whisper_threads else {}))
            _model_device = device
        return _model


def _fall_back_to_cpu(err: Exception) -> bool:
    """If a GPU library failed, switch to CPU. Returns True if a retry makes sense."""
    global _model, _gpu_broken
    if _model_device != "cuda" or not any(k in str(err).lower() for k in _GPU_ERRORS):
        return False
    log.warning(
        "GPU transcription failed (%s). Falling back to CPU, which is much slower. "
        "To use the GPU, install the CUDA libraries: see README 'GPU on Windows'.", err
    )
    with _model_lock:
        _model, _gpu_broken = None, True
    return True


def load_wav(wav_path: Path):
    """Read the 16 kHz mono 16-bit WAV produced by ffmpeg into a float32 array.

    We decode ourselves instead of letting faster-whisper do it, because its decoder
    depends on PyAV, whose API changes between releases.
    """
    import wave

    import numpy as np

    with wave.open(str(wav_path), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise RuntimeError("Expected 16 kHz mono 16-bit WAV")
        frames = w.readframes(w.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(
    wav_path: Path,
    language: str,
    duration: float,
    on_progress: Callable[[float], None] | None = None,
) -> tuple[list[dict], str]:
    """Return (segments, detected_language). Each segment: {start, end, text, speaker}."""
    if settings.transcribe_engine == "whisper_cpp":
        from .whisper_cpp import decode
        rows, detected = decode(wav_path, language)
        if on_progress:
            on_progress(1.0)
        return flag_number_conflicts(flag_decoder_loops(rows)), detected
    try:
        return _transcribe(wav_path, language, duration, on_progress)
    except RuntimeError as e:
        if not _fall_back_to_cpu(e):
            raise
        return _transcribe(wav_path, language, duration, on_progress)


def flag_number_conflicts(rows):
    """Mark nearby tenfold discrepancies for playback without guessing a value."""
    recent = {}
    for row in rows:
        for match in re.finditer(r"(?<![\d.,٫٬])\d+(?:[,٬]\d{3})*(?!\d|[.,٫٬]\d)", row["text"]):
            digits = match.group().replace(",", "").replace("٬", "")
            if not 3 <= len(digits) <= 16:
                continue
            value = int(digits)
            if value < 100:
                continue
            for other in (value * 10, value // 10 if value % 10 == 0 else None):
                prev = recent.get(other)
                if prev and row["start"] - prev["end"] <= 60:
                    for part in (prev, row):
                        if not part.get("reviewed"):
                            part.update(needs_review=True, number_conflict=True)
            recent[value] = row
    return rows


def flag_decoder_loops(rows: list[dict]) -> list[dict]:
    """Suppress very dense repeated phrases, retaining the exact hypothesis for review."""
    for row in rows:
        if row.get("reviewed") or row.get("decoder_loop"):
            continue
        tokens = row["text"].split()
        seconds = max(0.1, row["end"] - row["start"])
        if len(tokens) < 8:
            continue
        keys = [w.strip(".,?!،؟؛:") for w in tokens]
        for width in range(1, min(10, len(keys) // 4) + 1):
            repeats = 1
            for i in range(width, len(keys)):
                repeats = repeats + 1 if keys[i] == keys[i-width] else 1
                length = repeats + width - 1
                if length < max(8, 4 * width):
                    continue
                if len(tokens) / seconds < 6 and length < 14:
                    continue
                start = i - length + 1
                end = i + 1
                while end < len(keys) and keys[end] == keys[end-width]:
                    end += 1
                row.setdefault("raw", row["text"])
                row["decoder_loop"] = row["needs_review"] = True
                # A burst shorter than one second cannot support an entire sentence.
                if seconds < 1:
                    row["text"] = "[نامفهوم]"
                else:
                    row["text"] = " ".join(tokens[:start+width] + ["[تکرار مشکوک]"] + tokens[end:])
                break
            if row.get("decoder_loop"):
                break
    return rows


def retry_loops(rows, wav_path, model):
    """Retry affected windows alone so a decoding loop cannot consume the next turn."""
    if not any(r.get("decoder_loop") for r in rows):
        return rows
    samples = load_wav(wav_path)
    out = []
    i = 0
    while i < len(rows):
        first = rows[i]
        i += 1
        if not first.get("decoder_loop") or first.get("reviewed"):
            out.append(first)
            continue
        start = first["start"]
        group = [first]
        while i < len(rows) and rows[i].get("decoder_loop") and not rows[i].get("reviewed"):
            if rows[i]["start"] - group[-1]["end"] > .5 or rows[i]["end"] - start > 24:
                break
            group.append(rows[i])
            i += 1
        end = group[-1]["end"]
        if end - start < 1:
            out.extend(group)
            continue
        window = samples[round(start * 16000):round(end * 16000)]
        alt, _ = model.transcribe(window, language="fa", beam_size=3, temperature=0,
                                  vad_filter=False, condition_on_previous_text=False,
                                  no_repeat_ngram_size=4, without_timestamps=True)
        parts = list(alt)
        text = " ".join(s.text.strip() for s in parts).strip()
        words = text.split()
        candidate = dict(start=start, end=end, text=text, speaker=first["speaker"])
        if (not text or len(words) > 6 * (end-start)
                or any(s.avg_logprob < -.65 or s.no_speech_prob > .65 for s in parts)
                or flag_decoder_loops([candidate])[0].get("decoder_loop")):
            out.extend(group)
        else:
            candidate.update(raw=" ".join(r["raw"] for r in group),
                             retried=True, needs_review=True)
            out.append(candidate)
    return out


def split_speech(seg):
    """Split long Persian captions only at measured word boundaries."""
    words = getattr(seg, "words", None)
    if not words or "".join(w.word for w in words).strip() != seg.text.strip():
        yield seg.start, seg.end, seg.text.strip(), False
        return
    start = 0
    for i, word in enumerate(words):
        elapsed = word.end - words[start].start
        last = i + 1 == len(words)
        if last or elapsed >= 10 or (elapsed >= 2 and (
                word.word.rstrip().endswith((".", "؟", "!", "?")) or
                words[i + 1].start - word.end >= 0.55)):
            group = words[start:i+1]
            text = "".join(w.word for w in group).strip()
            uncertain = sum(w.probability < 0.4 for w in group) * 4 >= len(group)
            yield group[0].start, word.end, text, uncertain
            start = i + 1


def captions(seg, keep_words=False):
    """Keep the original word boundaries until speaker alignment is complete."""
    words = getattr(seg, "words", None) or []
    pos = 0
    for start, end, text, uncertain in split_speech(seg):
        if not text:
            continue
        row = {"start": round(start, 2), "end": round(end, 2), "text": text, "speaker": "SPEAKER_00"}
        if uncertain or getattr(seg, "avg_logprob", 0) < -0.35:
            row["needs_review"] = True
        if keep_words and words:
            chunk = []
            while pos < len(words):
                w = words[pos]
                pos += 1
                chunk.append((w.start, w.end, w.word))
                if w.end >= end:
                    break
            if "".join(w[2] for w in chunk).strip() == text:
                row["_words"] = chunk
        yield row


def quiet_boundaries(samples):
    """Contiguous 16 kHz intervals with cuts near quiet points; never discard samples."""
    import numpy as np
    size = len(samples)
    if size < 202 * 16000:
        return [0, size]
    blocks = samples[:size//1600 * 1600].reshape(-1, 1600)
    power = np.einsum("ij,ij->i", blocks, blocks) / 1600
    smooth = np.convolve(power, [.2, .6, .2], "same")
    cuts = [(j + int(np.argmin(smooth[j:j+160]))) * 1600 + 800
            for j in range(1720, len(power)-300, 1800)]
    return [0, *cuts, size]


def _transcribe(wav_path, language, duration, on_progress):
    model = get_model()
    lang = None if language in ("", "auto") else language
    persian = lang == "fa"
    vad = {"min_silence_duration_ms": 500}
    if persian:
        vad.update(threshold=0.28, min_silence_duration_ms=750, speech_pad_ms=500)
    samples = load_wav(wav_path)
    windows = [(0, None)]
    if persian and duration >= 202:
        cuts = quiet_boundaries(samples)
        windows = zip(cuts, cuts[1:])
    out = []
    detected = lang
    for left, right in windows:
        segments, info = model.transcribe(
            samples if right is None else samples[left:right],
            language=lang,
            beam_size=settings.whisper_beam_size,
            vad_filter=True,
            vad_parameters=vad,
            word_timestamps=persian,
            **({"temperature": 0.0, "no_repeat_ngram_size": 6} if persian else {}),
            initial_prompt=settings.whisper_initial_prompt or settings.glossary or None,
            condition_on_previous_text=False,
        )
        detected = info.language
        offset = left / 16000
        for seg in segments:
            for row in captions(seg, settings.diarization_enabled):
                if offset:
                    for key in ("start", "end"):
                        row[key] = round(row[key] + offset, 2)
                    if "_words" in row:
                        row["_words"] = [(a+offset,b+offset,w) for a,b,w in row["_words"]]
                out.append(row)
            if on_progress and duration > 0:
                on_progress(min((offset + seg.end) / duration, 1.0))
    if persian:
        out = flag_number_conflicts(retry_loops(flag_decoder_loops(out), wav_path, model))
    return out, detected
