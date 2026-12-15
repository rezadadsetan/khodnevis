"""Minimal client for any OpenAI-compatible /chat/completions endpoint
(vLLM, Ollama, LiteLLM, LM Studio, text-generation-inference, OpenAI, Azure gateways...)."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from ..config import settings

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


# Seconds to wait before retrying a temporary error (429 / 5xx). Tests set this to (0, 0).
RETRY_BACKOFF: tuple[float, ...] = (3, 10)
_PERMANENT = ("permanent", "exhausted", "insufficient_quota", "unknown model", "not found", "no credits")
# Remember which model of a fallback list last worked, so later calls start there
_preferred: dict[str, str] = {}


def _models(spec: str) -> list[str]:
    return [m.strip() for m in spec.split(",") if m.strip()]


def _client() -> httpx.Client:
    verify: bool | str = settings.llm_verify_ssl
    if settings.llm_ca_bundle:
        verify = settings.llm_ca_bundle
    headers = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    return httpx.Client(timeout=settings.llm_timeout, verify=verify, headers=headers)


def chat(messages: list[dict], json_mode: bool | None = None, model: str | None = None) -> str:
    """Call the chat endpoint. `model` (or LLM_MODEL) may be a comma-separated fallback list:
    if a model fails (quota exhausted, unknown, provider down) the next one is tried."""
    spec = model or settings.llm_model
    models = _models(spec)
    if not models:
        raise LLMError("LLM_MODEL is not set. Configure LLM_BASE_URL / LLM_API_KEY / LLM_MODEL in .env")
    pref = _preferred.get(spec)
    if pref in models:
        models.remove(pref)
        models.insert(0, pref)
    errors = []
    for m in models:
        try:
            out = _chat_one(messages, json_mode, m)
            _preferred[spec] = m
            return out
        except LLMError as e:
            errors.append(f"{m}: {e}")
            if len(models) > 1:
                log.warning("Model %s failed (%s); trying next model", m, str(e)[:200])
            if e.status is not None and e.status < 500 and e.status not in (400, 401, 403, 404, 429):
                break
    raise LLMError(" | ".join(errors), status=None)


def _chat_one(messages: list[dict], json_mode: bool | None, model: str) -> str:
    url = settings.llm_base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {"model": model, "messages": messages}
    if settings.llm_reasoning_effort:
        body["reasoning_effort"] = settings.llm_reasoning_effort
    if settings.llm_temperature is not None:
        body["temperature"] = settings.llm_temperature
    use_json = settings.llm_json_mode if json_mode is None else json_mode
    if use_json:
        body["response_format"] = {"type": "json_object"}

    with _client() as client:
        resp = _post_with_retry(client, url, body)
        # Some models/servers reject optional parameters (e.g. reasoning models only allow
        # the default temperature; some servers lack response_format). Drop and retry.
        for _ in range(2):
            if resp.status_code != 400:
                break
            err = resp.text.lower()
            if "temperature" in body and "temperature" in err:
                log.info("LLM rejected temperature; retrying with the model default")
                body.pop("temperature")
            elif "response_format" in body:
                log.info("LLM rejected response_format; retrying without JSON mode")
                body.pop("response_format")
            else:
                break
            resp = _post_with_retry(client, url, body)
    if resp.status_code >= 400:
        raise LLMError(f"LLM request failed ({resp.status_code}): {resp.text[:500]}", status=resp.status_code)
    try:
        return resp.json()["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, ValueError) as e:
        raise LLMError(f"Unexpected LLM response: {resp.text[:500]}") from e


def _post_with_retry(client: httpx.Client, url: str, body: dict) -> httpx.Response:
    """Retry temporary failures (rate limits, overloaded or flaky upstream) with a short backoff."""
    import time

    for wait in (*RETRY_BACKOFF, None):
        try:
            resp = client.post(url, json=body)
        except httpx.TransportError as e:
            if wait is None:
                raise LLMError(f"Cannot reach LLM server {url}: {e}") from e
            log.info("LLM connection error (%s); retrying in %ss", e, wait)
            time.sleep(wait)
            continue
        transient = resp.status_code == 429 or resp.status_code >= 500
        if not transient or wait is None or any(p in resp.text.lower() for p in _PERMANENT):
            return resp
        log.info("LLM returned %s; retrying in %ss", resp.status_code, wait)
        time.sleep(wait)
    return resp  # pragma: no cover


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def parse_json(text: str) -> dict:
    """Parse a JSON object out of a model reply, tolerating code fences and reasoning tags."""
    text = _THINK.sub("", text).strip()
    text = _FENCE.sub("", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    raise LLMError(f"Model did not return valid JSON. Start of reply: {text[:300]!r}")


def chat_json(system: str, user: str, retries: int = 1, model: str | None = None) -> dict:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    last_err: Exception | None = None
    for _ in range(retries + 1):
        reply = chat(messages, model=model)
        try:
            return parse_json(reply)
        except LLMError as e:
            last_err = e
            messages = messages + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": "That was not valid JSON. Reply again with ONLY the JSON object."},
            ]
    raise last_err  # type: ignore[misc]
