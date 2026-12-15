"""Gemini Developer API adapter for transcript correction."""
import time

import httpx

from ..config import settings

SCHEMA = {
    "type": "OBJECT",
    "properties": {"segments": {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": {"i": {"type": "INTEGER"}, "text": {"type": "STRING"}},
            "required": ["i", "text"],
        },
    }},
    "required": ["segments"],
}
_pause_until = 0.0


def correct(system: str, user: str, *, audio_data: str | None = None) -> dict:
    import json

    global _pause_until
    if time.monotonic() < _pause_until:
        raise RuntimeError("Gemini quota cooldown")
    keys = list(dict.fromkeys(key.strip() for key in settings.gemini_api_keys.split(",") if key.strip()))
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_cleanup_model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": user}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
            "temperature": 0.1,
            "maxOutputTokens": 10000,
        },
    }
    if audio_data:
        body["contents"][0]["parts"].append({"inline_data": {"mime_type": "audio/mpeg", "data": audio_data}})
    for key in keys:
        for attempt in range(2):
            try:
                response = httpx.post(url, headers={"x-goog-api-key": key}, json=body, timeout=110)
            except httpx.TransportError:
                if attempt:
                    raise
                time.sleep(2)
                continue
            if response.status_code in (502, 503, 504) and attempt == 0:
                time.sleep(2)
                continue
            break
        if response.status_code in (401, 403):
            continue
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After", "")
            _pause_until = time.monotonic() + (max(60, int(retry_after)) if retry_after.isdecimal() else 60)
        if response.is_error:
            raise RuntimeError(f"Gemini returned HTTP {response.status_code}")
        candidate = response.json()["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            raise ValueError("Gemini did not complete correction")
        return json.loads("".join(
            part.get("text", "") for part in candidate["content"]["parts"] if not part.get("thought")
        ))
    raise RuntimeError("No configured Gemini key was accepted")
