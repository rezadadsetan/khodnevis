import json

import httpx
import pytest

from app.pipeline import llm


def _mock(monkeypatch, fn):
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body["model"])
        return fn(body, len(seen))

    monkeypatch.setattr(llm, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(llm, "_preferred", {})
    return seen


def ok(text="{}"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def test_falls_back_on_exhausted_provider_and_remembers(monkeypatch):
    def fn(body, n):
        if body["model"] == "google/a":
            return httpx.Response(502, json={"error": {"message": "all configured keys returned permanent per-key errors", "type": "upstream_credentials_exhausted"}})
        return ok("hi")

    seen = _mock(monkeypatch, fn)
    assert llm.chat([{"role": "user", "content": "x"}], json_mode=False, model="google/a, google/b") == "hi"
    assert seen == ["google/a", "google/b"]  # permanent error: no retry of google/a
    llm.chat([{"role": "user", "content": "x"}], json_mode=False, model="google/a, google/b")
    assert seen[-1] == "google/b" and len(seen) == 3  # starts with the model that worked


def test_retries_transient_errors(monkeypatch):
    seen = _mock(monkeypatch, lambda body, n: httpx.Response(503, text="overloaded") if n < 3 else ok("done"))
    assert llm.chat([{"role": "user", "content": "x"}], json_mode=False, model="m") == "done"
    assert len(seen) == 3


def test_all_models_fail_reports_each(monkeypatch):
    _mock(monkeypatch, lambda body, n: httpx.Response(400, json={"error": {"message": f"Unknown model {body['model']}"}}))
    with pytest.raises(llm.LLMError) as e:
        llm.chat([{"role": "user", "content": "x"}], json_mode=False, model="a,b")
    assert "a:" in str(e.value) and "b:" in str(e.value)
