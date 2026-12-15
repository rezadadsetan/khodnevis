"""Optional speaker diarization. CPU Sherpa-ONNX uses local models in data/voices.
The alternative pyannote.audio backend requires its own dependencies and access.
"""
from __future__ import annotations

import os
import logging
import threading
from pathlib import Path

from ..config import settings

log = logging.getLogger(__name__)

_pipeline = None
_lock = threading.Lock()


def _voice_models():
    folder = Path(os.getenv("VOICE_MODELS_DIR") or settings.data_dir / "voices")
    return folder / "sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx", folder / "speaker.onnx"


def cpu_turns(wav_path: Path, num_speakers: int, progress=None):
    """Run local ONNX segmentation and voice clustering on normalized mono PCM."""
    import sherpa_onnx as so
    from .transcribe import load_wav

    segmentation, embedding = _voice_models()
    config = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(segmentation), window_shift_ratio=0.2
            ), num_threads=2, provider="cpu",
        ),
        embedding=so.SpeakerEmbeddingExtractorConfig(
            model=str(embedding), num_threads=2, provider="cpu"
        ),
        clustering=so.FastClusteringConfig(
            num_clusters=num_speakers if num_speakers > 0 else -1, threshold=0.5
        ),
        min_duration_on=0.3, min_duration_off=0.35,
    )
    if not config.validate():
        raise RuntimeError("Speaker models are unavailable")
    engine = so.OfflineSpeakerDiarization(config)
    samples = load_wav(wav_path)
    if num_speakers == 1 or len(samples) < 16000:
        return [(0., len(samples)/16000, "0")]
    if progress is None:
        result = engine.process(samples)
    else:
        def update(done, total):
            progress(done / max(total, 1))
            return 0
        result = engine.process(samples, callback=update)
    return [(turn.start, turn.end, str(turn.speaker)) for turn in result.sort_by_start_time()]


def available() -> bool:
    if not settings.diarization_enabled:
        return False
    if settings.diarization_model == "sherpa":
        from importlib.util import find_spec
        return find_spec("sherpa_onnx") is not None and all(p.is_file() for p in _voice_models())
    try:
        import pyannote.audio  # noqa: F401
    except ImportError:
        log.warning("DIARIZATION_ENABLED=true but pyannote.audio is not installed; skipping.")
        return False
    return True


def _get_pipeline():
    global _pipeline
    with _lock:
        if _pipeline is None:
            import torch
            from pyannote.audio import Pipeline

            kwargs = {}
            if settings.hf_token:
                kwargs["use_auth_token"] = settings.hf_token
            _pipeline = Pipeline.from_pretrained(settings.diarization_model, **kwargs)
            if torch.cuda.is_available():
                _pipeline.to(torch.device("cuda"))
        return _pipeline


def diarize(wav_path: Path, num_speakers: int = 0) -> list[tuple[float, float, str]]:
    """Return a list of (start, end, speaker_label) turns."""
    if settings.diarization_model == "sherpa":
        return cpu_turns(wav_path, num_speakers)
    pipeline = _get_pipeline()
    kwargs = {"num_speakers": num_speakers} if num_speakers > 0 else {}
    annotation = pipeline(str(wav_path), **kwargs)
    return [(t.start, t.end, spk) for t, _, spk in annotation.itertracks(yield_label=True)]


def assign_speakers(segments: list[dict], turns: list[tuple[float, float, str]]) -> list[dict]:
    """Give each transcript segment the speaker whose turns overlap it the most."""
    if not turns:
        return segments
    # Normalise labels to SPEAKER_00, SPEAKER_01 ... in order of first appearance
    order: dict[str, str] = {}
    for _, _, spk in sorted(turns):
        if spk not in order:
            order[spk] = f"SPEAKER_{len(order):02d}"

    result = []
    for seg in segments:
        words = seg.pop("_words", None)
        nearby = [(a, b, order[sp]) for a, b, sp in turns if a < seg["end"] and b > seg["start"]]
        if not nearby:
            middle = (seg["start"] + seg["end"]) / 2
            nearest = min(turns, key=lambda t: min(abs(t[0] - middle), abs(t[1] - middle)))
            seg.update(speaker=order[nearest[2]], speaker_uncertain=True)
            result.append(seg)
            continue

        def best(start, end, fallback):
            totals = {}
            for a, b, label in nearby:
                shared = min(end, b) - max(start, a)
                if shared > 0:
                    totals[label] = totals.get(label, 0.) + shared
            return max(totals, key=totals.get, default=fallback)

        primary = best(seg["start"], seg["end"], nearby[0][2])
        if not words or len({t[2] for t in nearby}) == 1 or seg.get("decoder_loop"):
            result.append(dict(seg, speaker=primary))
            continue
        groups = []
        for a, b, word in words:
            label = best(a, b, groups[-1][0] if groups else primary)
            if not groups or groups[-1][0] != label:
                groups.append((label, []))
            groups[-1][1].append((a, b, word))
        for label, group in groups:
            text = "".join(w[2] for w in group).strip()
            if text:
                result.append(dict(seg, start=round(group[0][0], 2), end=round(group[-1][1], 2),
                                   speaker=label, text=text))
    return result


def missing_speech(rows, turns, duration):
    """Find uncaptioned gaps backed by at least 2.5 seconds of detected speech."""
    cursor = 0.0
    for boundary, end in [(s["start"], s["end"]) for s in rows] + [(duration, duration)]:
        if boundary - cursor >= 2.5:
            spans = []
            for a, b, _ in sorted(turns):
                a, b = max(a, cursor), min(b, boundary)
                if b <= a:
                    continue
                if spans and a <= spans[-1][1]:
                    spans[-1] = (spans[-1][0], max(spans[-1][1], b))
                else:
                    spans.append((a, b))
            for a, b in spans:
                if b - a >= 2.5:
                    yield max(cursor, a - .16), min(boundary, b + .16)
        cursor = max(cursor, end)


def recover_speech(rows, turns, path):
    """Only add a marked hypothesis inside a gap. Never replace the primary text."""
    from .transcribe import captions, flag_decoder_loops, flag_number_conflicts, get_model, load_wav
    from .audio import duration_seconds
    gaps = list(missing_speech(rows, turns, duration_seconds(path)))
    if not gaps:
        return rows
    samples = load_wav(path)
    extra = []
    for start, end in gaps:
        window = samples[round(16000*start):round(16000*end)]
        segments, _ = get_model().transcribe(
            window, language="fa", beam_size=3, vad_filter=False, word_timestamps=True,
            temperature=0, no_repeat_ngram_size=4, condition_on_previous_text=False,
        )
        for seg in segments:
            if seg.no_speech_prob > .45 or seg.avg_logprob < -.55:
                continue
            for row in captions(seg, keep_words=True):
                if (len(row["text"].split()) < 2 or row["end"] <= row["start"]
                        or len(row["text"].split()) > 6*(row["end"]-row["start"])
                        or flag_decoder_loops([row])[0].get("decoder_loop")):
                    continue
                row.update(start=round(start + row["start"], 2), end=round(min(end, start + row["end"]), 2),
                           recovered=True, needs_review=True)
                if row["end"] <= row["start"]:
                    continue
                if "_words" in row:
                    row["_words"] = [(a+start, min(b+start,end), w) for a,b,w in row["_words"]]
                extra.append(row)
    return flag_number_conflicts(sorted(rows + extra, key=lambda row: row["start"]))


def refine_unmatched(rows, turns, wav_path):
    """Check unmatched captions against this recording's own voice groups, in memory."""
    import numpy as np
    import sherpa_onnx as so
    from .transcribe import load_wav

    missing = [r for r in rows if r.get("speaker_uncertain") and r["end"]-r["start"] >= 1.4]
    labels = list(dict.fromkeys(t[2] for t in sorted(turns)))
    if not missing or len(labels) < 2:
        return
    samples = load_wav(wav_path)
    encoder = so.SpeakerEmbeddingExtractor(so.SpeakerEmbeddingExtractorConfig(
        model=str(_voice_models()[1]), num_threads=1, provider="cpu"))

    def unit(v):
        return v / max(1e-8, np.linalg.norm(v))

    def embed(a, b):
        mid = (a+b)/2
        stream = encoder.create_stream()
        stream.accept_waveform(16000, samples[int(max(a,mid-2)*16000):int(min(b,mid+2)*16000)])
        stream.input_finished()
        if encoder.is_ready(stream):
            return unit(np.asarray(encoder.compute(stream)))
        return None

    prototypes = []
    for label in labels:
        clean = [(a,b) for a,b,k in turns if k == label and b-a >= 3
                 and not any(l != k and a < y and b > x for x,y,l in turns)]
        vectors = []
        for i in np.linspace(0,len(clean)-1,min(22,len(clean)),dtype=int):
            v = embed(*clean[i])
            if v is not None:
                vectors.append(v)
        if len(vectors) < 3:
            return
        prototypes.append(unit(np.mean(vectors,axis=0)))
    matrix = np.stack(prototypes)
    for row in missing:
        v = embed(row["start"], row["end"])
        if v is None:
            continue
        scores = matrix @ v
        best, second = np.argsort(scores)[-2:][::-1]
        if scores[best] >= .50 and scores[best]-scores[second] >= .14:
            row.update(speaker=f"SPEAKER_{best:02d}", speaker_uncertain=False, speaker_inferred=True)
