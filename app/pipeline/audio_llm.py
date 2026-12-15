"""Transcription by a multimodal LLM that listens to the audio (e.g. Gemini via your gateway).

For Persian conversation this is far more accurate than Whisper: it understands context,
names and English loanwords, and separates speakers. The audio is split into chunks at
natural pauses (so sentences aren't cut), each chunk is transcribed with approximate
timestamps, and speakers are kept consistent by telling each chunk who was identified so far.
"""
from __future__ import annotations

import base64
import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from ..config import settings
from . import llm
from .audio import ffmpeg_path
from .analytics import parse_time

log = logging.getLogger(__name__)

PROMPT = """Transcribe this audio clip verbatim. It is part {n} of {total} of one recording \
(this part starts at {offset} into the recording). Main language: {lang}.

Rules:
- Write exactly what is said, in the original language, with standard spelling (Persian with half-spaces). \
Do not summarise, translate, correct grammar or add anything.
- Write names, companies and English terms correctly (use the glossary if given).
- Start a new line at EVERY change of speaker, including short reactions like "بله", "آره", "ممنون".
- Label speakers SPEAKER_00, SPEAKER_01, ... consistently with the speakers already identified (if listed).
- "t" is the time (mm:ss) where the line starts, measured from the start of THIS clip.
- Long monologues: split into lines of 1-3 sentences, each with its own "t".

Context:
{context}

Reply with ONLY a JSON object:
{{"lines": [{{"t": "00:00", "speaker": "SPEAKER_00", "text": "..."}}], \
"speakers": {{"SPEAKER_00": "short description, e.g. HR recruiter from company X"}}}}"""


def _fmt(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def speech_spans(wav_path: Path) -> list[tuple[float, float]]:
    """(start, end) seconds of detected speech, using Silero VAD bundled with faster-whisper."""
    from faster_whisper.vad import get_speech_timestamps

    from .transcribe import load_wav

    audio = load_wav(wav_path)
    return [(s["start"] / 16000, s["end"] / 16000) for s in get_speech_timestamps(audio)]


def choose_cuts(spans: list[tuple[float, float]], duration: float, chunk: float, window: float = 45.0) -> list[float]:
    """Cut points near every `chunk` seconds, placed in the middle of the longest pause nearby."""
    gaps = [((a_end + b_start) / 2, b_start - a_end) for (_, a_end), (b_start, _) in zip(spans, spans[1:])]
    cuts, last = [], 0.0
    while duration - last > chunk * 1.5:  # never leave a tiny last piece
        target = last + chunk
        nearby = [(mid, length) for mid, length in gaps if abs(mid - target) <= window and mid > last + chunk / 2]
        cut = max(nearby, key=lambda g: (g[1], -abs(g[0] - target)))[0] if nearby else target
        cuts.append(round(cut, 2))
        last = cut
    return cuts


def _extract_mp3(wav: Path, start: float, end: float, dst: Path) -> bytes:
    cmd = [ffmpeg_path(), "-y", "-loglevel", "error", "-ss", f"{start:.2f}", "-to", f"{end:.2f}", "-i", str(wav),
           "-ac", "1", "-ar", "16000", "-b:a", "48k", str(dst)]
    subprocess.run(cmd, check=True, capture_output=True)
    return dst.read_bytes()


def _ask(audio_b64: str, prompt: str) -> dict:
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "input_audio", "input_audio": {"data": audio_b64, "format": "mp3"}},
    ]}]
    last: Exception | None = None
    for _ in range(2):
        reply = llm.chat(messages, model=settings.audio_model)
        try:
            return llm.parse_json(reply)
        except llm.LLMError as e:
            last = e
    raise last  # type: ignore[misc]


def transcribe(
    wav_path: Path,
    duration: float,
    language: str,
    title: str,
    agenda: str,
    num_speakers: int,
    on_progress: Callable[[float], None] | None = None,
) -> list[dict]:
    if not settings.audio_model:
        raise llm.LLMError("TRANSCRIBE_ENGINE=llm_audio needs AUDIO_MODEL in .env (e.g. google/gemini-3.8-flash, "
                           "or a comma-separated fallback list)")
    lang = {"fa": "Persian (Farsi)", "en": "English"}.get(language, "Persian (Farsi)")
    cuts = choose_cuts(speech_spans(wav_path), duration, settings.audio_chunk_seconds) if duration else []
    bounds = list(zip([0.0] + cuts, cuts + [duration]))

    segments: list[dict] = []
    speakers: dict[str, str] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for n, (start, end) in enumerate(bounds, 1):
            context = [f"Title: {title or '(none)'}"]
            if agenda.strip():
                context.append("Agenda: " + agenda.strip().replace("\n", "; "))
            if settings.glossary.strip():
                context.append("Glossary: " + settings.glossary.strip())
            if num_speakers > 0:
                context.append(f"Number of speakers in the whole recording: {num_speakers}")
            if speakers:
                context.append("Speakers identified so far: " + "; ".join(f"{k} = {v}" for k, v in speakers.items()))
            if segments:
                context.append("Last lines before this clip: " + " | ".join(
                    f"{s['speaker']}: {s['text']}" for s in segments[-3:]))
            prompt = PROMPT.format(n=n, total=len(bounds), offset=_fmt(start), lang=lang, context="\n".join(context))

            data = _extract_mp3(wav_path, start, end, Path(tmp) / f"part{n}.mp3")
            result = _ask(base64.b64encode(data).decode(), prompt)
            for k, v in (result.get("speakers") or {}).items():
                speakers.setdefault(str(k), str(v))
            segments.extend(_to_segments(result.get("lines") or [], start, end))
            if on_progress:
                on_progress(n / len(bounds))
            log.info("Audio LLM transcribed part %d/%d (%s-%s)", n, len(bounds), _fmt(start), _fmt(end))
    return segments


def _to_segments(lines: list, start: float, end: float) -> list[dict]:
    """Convert clip-relative lines to absolute, monotonic segments; each ends where the next starts."""
    rows = []
    prev = start
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        text = str(ln.get("text") or "").strip()
        if not text:
            continue
        rel = parse_time(ln.get("t"))
        t = start + rel if rel is not None else prev
        t = min(max(t, prev), end)  # keep order and stay inside the clip
        spk = str(ln.get("speaker") or "SPEAKER_00")
        if not spk.startswith("SPEAKER_"):
            spk = "SPEAKER_00"
        rows.append({"start": round(t, 2), "text": text, "speaker": spk, "source": "llm_audio"})
        prev = t
    for a, b in zip(rows, rows[1:]):
        a["end"] = max(b["start"], a["start"])
    if rows:
        rows[-1]["end"] = round(end, 2)
    # Lines that share a start time (model gave no/duplicate times) get spread evenly
    i = 0
    while i < len(rows):
        j = i
        while j + 1 < len(rows) and rows[j + 1]["start"] == rows[i]["start"]:
            j += 1
        if j > i:
            s0, e0 = rows[i]["start"], rows[j]["end"]
            step = (e0 - s0) / (j - i + 1)
            for k in range(i, j + 1):
                rows[k]["start"] = round(s0 + step * (k - i), 2)
                rows[k]["end"] = round(s0 + step * (k - i + 1), 2)
        i = j + 1
    return rows
