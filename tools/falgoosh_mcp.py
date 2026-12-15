#!/usr/bin/env python3
"""Local MCP server (stdio) for Claude Code, Claude Desktop, Cursor and Codex. Standard library only.

It reads recordings with an API token; it cannot delete anything or see audio.

Claude Code:
    claude mcp add falgoosh --env FALGOOSH_URL=https://falgoosh.example.com --env FALGOOSH_TOKEN=fgk_... \
        -- python /path/to/falgoosh_mcp.py
Claude Desktop / Cursor (JSON config):
    {"mcpServers": {"falgoosh": {"command": "python", "args": ["/path/to/falgoosh_mcp.py"],
      "env": {"FALGOOSH_URL": "https://falgoosh.example.com", "FALGOOSH_TOKEN": "fgk_..."}}}}
Codex (~/.codex/config.toml):
    [mcp_servers.falgoosh]
    command = "python"
    args = ["/path/to/falgoosh_mcp.py"]
    env = { FALGOOSH_URL = "https://falgoosh.example.com", FALGOOSH_TOKEN = "fgk_..." }

Give the token only the scopes the assistant needs (meetings:read, meetings:ask, series:read).
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from falgoosh_cli import Client, fmt_time  # noqa: E402

PROTOCOL = "2025-06-18"

TOOLS = [
    {"name": "list_recordings", "description": "List recent recordings (meetings, classes, interviews, calls, voice notes) the token can see.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 30}}}},
    {"name": "get_recording", "description": "Minutes, summary, decisions, action items and (optionally) the full timestamped transcript of one recording.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}, "include_transcript": {"type": "boolean", "default": False}},
                     "required": ["id"]}},
    {"name": "search", "description": "Find an exact phrase in transcripts and minutes. Persian spelling variants are normalised.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "series": {"type": "string"}}, "required": ["query"]}},
    {"name": "ask", "description": "Ask a question about one recording, a series, or the latest recordings. The answer cites meeting ids and times.",
     "inputSchema": {"type": "object", "properties": {"question": {"type": "string"}, "meeting_id": {"type": "integer"},
                                                      "series": {"type": "string"}}, "required": ["question"]}},
    {"name": "list_series", "description": "List series (recurring meetings or courses).", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "open_action_items", "description": "Open action items with owner and due date across visible recordings.",
     "inputSchema": {"type": "object", "properties": {"series": {"type": "string"}}}},
]


def call(c: Client, name: str, args: dict) -> str:
    if name == "list_recordings":
        rows = c.get("/api/meetings")[: int(args.get("limit") or 30)]
        return "\n".join(f"#{m['id']} [{m['kind']}] {m['title']} — {m['created_at'][:10]} — {m['status']} — {fmt_time(m['duration'])}"
                         + (f" — series: {m['series']}" if m.get("series") else "") for m in rows) or "No recordings."
    if name == "get_recording":
        m = c.get(f"/api/meetings/{int(args['id'])}")
        out = {"id": m["id"], "title": m["title"], "kind": m["kind"], "date": m["created_at"], "series": m["series"],
               "status": m["status"], "minutes": m.get("minutes")}
        if args.get("include_transcript"):
            names = m.get("speaker_names") or {}
            out["transcript"] = "\n".join(f"[{fmt_time(r['start'])}] {names.get(r.get('speaker'), r.get('speaker'))}: {r['text']}"
                                          for r in m.get("transcript") or [])
        return json.dumps(out, ensure_ascii=False, indent=1)
    if name == "search":
        hits = c.get("/api/search", q=args["query"], series=args.get("series"))
        return "\n".join(f"#{h['meeting_id']} {h['title']} · {h['where']}"
                         + (f" {fmt_time(h['time'])}" if h.get("time") is not None else "") + f": {h['text'][:300]}" for h in hits) or "No matches."
    if name == "ask":
        if args.get("meeting_id"):
            r = c.post_json(f"/api/meetings/{int(args['meeting_id'])}/ask", {"question": args["question"]})
        else:
            r = c.post_json("/api/ask", {"question": args["question"], "series": args.get("series")})
        cites = "\n".join(f"- #{x['meeting_id']} {x.get('title', '')}" + (f" at {fmt_time(x['time'])}" if x.get("time") is not None else "")
                          + f": “{x['quote']}”" for x in r.get("citations", []))
        return r["answer"] + ("\n\nSources:\n" + cites if cites else "")
    if name == "list_series":
        return "\n".join(f"{s['name']} ({s['meetings']} recordings)" for s in c.get("/api/series")) or "No series."
    if name == "open_action_items":
        items = c.get("/api/action-items", status="open", series=args.get("series"))
        return "\n".join(f"- {i['task']} — owner: {i['owner'] or 'unassigned'} — due: {i['due'] or 'none'} — from #{i['meeting_id']} {i['meeting_title']}"
                         for i in items) or "No open action items."
    raise ValueError(f"Unknown tool {name}")


def main() -> None:
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    client = None
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:  # notification
            continue
        try:
            if method == "initialize":
                result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "falgoosh", "version": "1.0.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                client = client or Client()
                p = msg.get("params", {})
                try:
                    result = {"content": [{"type": "text", "text": call(client, p["name"], p.get("arguments") or {})}]}
                except SystemExit as e:  # HTTP errors from the client
                    result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            else:
                raise LookupError(method)
            reply = {"jsonrpc": "2.0", "id": mid, "result": result}
        except LookupError:
            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        except Exception as e:  # noqa: BLE001
            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
