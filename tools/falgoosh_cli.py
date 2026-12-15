#!/usr/bin/env python3
"""Falgoosh from the terminal. Standard library only.

Setup:
    export FALGOOSH_URL=https://falgoosh.example.com
    export FALGOOSH_TOKEN=fgk_...            # Settings → Developer → API tokens
    export FALGOOSH_INSECURE=1               # only while the server uses a self-signed certificate

Examples:
    falgoosh_cli.py list
    falgoosh_cli.py show 12 --format md
    falgoosh_cli.py search "بودجه"
    falgoosh_cli.py ask "چه تصمیمی دربارهٔ انتشار گرفتیم؟" --series "جلسهٔ هفتگی"
    falgoosh_cli.py upload meeting.m4a --kind meeting --title "جلسهٔ هفتگی" --wait
    falgoosh_cli.py events --after 120
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


class Client:
    def __init__(self, url: str | None = None, token: str | None = None, insecure: bool | None = None):
        self.url = (url or os.environ.get("FALGOOSH_URL", "")).rstrip("/")
        self.token = token or os.environ.get("FALGOOSH_TOKEN", "")
        if not self.url or not self.token:
            raise SystemExit("FALGOOSH_URL and FALGOOSH_TOKEN must be set.")
        insecure = os.environ.get("FALGOOSH_INSECURE") == "1" if insecure is None else insecure
        self.ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()

    def request(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None, raw: bool = False):
        req = urllib.request.Request(self.url + path, data=body, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", **(headers or {})})
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=600) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("detail", detail)
            except ValueError:
                pass
            raise SystemExit(f"HTTP {e.code}: {detail}") from None
        return data.decode("utf-8") if raw else json.loads(data or b"null")

    def get(self, path: str, **params):
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return self.request("GET", path + ("?" + q if q else ""))

    def post_json(self, path: str, payload: dict):
        return self.request("POST", path, json.dumps(payload).encode(), {"Content-Type": "application/json"})

    def upload(self, file_path: str, fields: dict, idempotency_key: str | None = None):
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            if v is not None and v != "":
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        name = os.path.basename(file_path)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        with open(file_path, "rb") as f:
            data = f.read()
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}",
                   "Idempotency-Key": idempotency_key or uuid.uuid4().hex}
        return self.request("POST", "/api/meetings", b"".join(parts), headers)


def fmt_time(sec) -> str:
    sec = int(sec or 0)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="falgoosh", description="Falgoosh meeting assistant CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list recordings")
    p = sub.add_parser("show", help="show one recording")
    p.add_argument("id", type=int)
    p.add_argument("--format", choices=["md", "json"], default="md")
    p = sub.add_parser("search", help="search transcripts and minutes")
    p.add_argument("query")
    p = sub.add_parser("ask", help="ask a question")
    p.add_argument("question")
    p.add_argument("--meeting", type=int)
    p.add_argument("--series")
    p = sub.add_parser("upload", help="upload an audio or video file")
    p.add_argument("file")
    p.add_argument("--kind", choices=["meeting", "class", "interview", "call", "note"], default="meeting")
    p.add_argument("--title", default="")
    p.add_argument("--series", default="")
    p.add_argument("--language", choices=["fa", "en", "auto"], default="fa")
    p.add_argument("--wait", action="store_true", help="wait until processing finishes")
    p = sub.add_parser("events", help="list changes since an event id")
    p.add_argument("--after", type=int, default=0)
    sub.add_parser("series", help="list series")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    c = Client()

    if a.cmd == "list":
        for m in c.get("/api/meetings"):
            print(f"{m['id']:>5}  {m['status']:<12} {fmt_time(m['duration']):>8}  {m['kind']:<9} {m['title']}")
    elif a.cmd == "show":
        if a.format == "json":
            print(json.dumps(c.get(f"/api/meetings/{a.id}"), ensure_ascii=False, indent=2))
        else:
            print(c.request("GET", f"/api/meetings/{a.id}/export.md", raw=True))
    elif a.cmd == "search":
        for h in c.get("/api/search", q=a.query):
            t = f" {fmt_time(h['time'])}" if h.get("time") is not None else ""
            print(f"[{h['meeting_id']}{t}] {h['title']} · {h['where']}: {h['text'][:200]}")
    elif a.cmd == "ask":
        if a.meeting:
            r = c.post_json(f"/api/meetings/{a.meeting}/ask", {"question": a.question})
        else:
            r = c.post_json("/api/ask", {"question": a.question, "series": a.series})
        print(r["answer"])
        for x in r.get("citations", []):
            t = f" {fmt_time(x['time'])}" if x.get("time") is not None else ""
            print(f"  ↳ [{x['meeting_id']}{t}] {x.get('title', '')}: {x['quote']}")
    elif a.cmd == "upload":
        m = c.upload(a.file, {"kind": a.kind, "title": a.title, "series": a.series, "language": a.language})
        print(f"queued as {m['id']}")
        while a.wait:
            time.sleep(10)
            d = c.get(f"/api/meetings/{m['id']}")
            print(f"  {d['status']} {round((d.get('progress') or 0) * 100)}%", file=sys.stderr)
            if d["status"] in ("done", "failed"):
                print(d.get("error") or (d.get("minutes") or {}).get("summary", ""))
                return 0 if d["status"] == "done" else 1
    elif a.cmd == "events":
        for e in c.get("/api/events", after=a.after):
            print(f"{e['id']:>6}  {e['created_at']}  {e['type']:<15} meeting {e['meeting_id']}")
    elif a.cmd == "series":
        for s in c.get("/api/series"):
            print(f"{s['meetings']:>4}  {s['name']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
