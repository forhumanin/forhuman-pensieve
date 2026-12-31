"""OpenCode: a database, ~/.local/share/opencode/opencode.db"""
import json
import sqlite3
from pathlib import Path

import linear
from agents.common import FIELDS, UPSERT, agent_said, agent_used, tool_answered, you_sent

NAME = "OpenCode"
LOGS = ".local/share/opencode/opencode.db"


def opencode_message(db, m, d, session, helper):
    ts, id = m["time_created"] / 1000, "opencode:" + m["id"]
    if m["type"] == "user":
        if not helper:
            you_sent(db, id, ts, session, d.get("text") or "")
        return
    agent_said(db, id, ts, session, linear.plain(d.get("content")))
    for b in d.get("content") or []:
        if isinstance(b, dict) and b.get("type") == "tool" and b.get("name"):
            state = b.get("state") if isinstance(b.get("state"), dict) else {}
            call = "opencode:%s:%s" % (m["id"], b.get("id"))
            agent_used(db, call, ts, session, b["name"], state.get("input"))
            tool_answered(db, call, state.get("content") or state.get("output"))


def scan(db, path, machine):
    """Per-message counts, plus one row per session for calls made outside messages."""
    if not Path(path).exists():
        return
    src = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)
    src.row_factory = sqlite3.Row
    try:
        for s in src.execute("SELECT * FROM session_v2").fetchall():
            if "title" in s.keys() and s["title"]:
                db.execute("INSERT OR REPLACE INTO titles VALUES (?,?)", (s["id"], s["title"]))
            base = dict(tool="OpenCode", machine=machine, session=s["id"], folder=s["directory"],
                        subagent=int(bool(s["parent_id"])), origin="")
            rest = dict(input=s["tokens_input"], output=s["tokens_output"] + s["tokens_reasoning"],
                        cache_read=s["tokens_cache_read"], cache_write=s["tokens_cache_write"])
            rows = []
            for m in src.execute("SELECT id, seq, type, time_created, data FROM session_message "
                                 "WHERE session_id=? AND type IN ('assistant','user')", (s["id"],)):
                if s["fork_session_id"] and m["id"].endswith("_%d" % m["seq"]):
                    continue  # a fork copies its parent's messages under new ids ending in their number
                d = json.loads(m["data"])
                opencode_message(db, m, d, s["id"], bool(s["parent_id"]))
                t = d.get("tokens")
                if not t:
                    continue
                cache = t.get("cache") or {}
                row = dict(input=t.get("input") or 0,
                           output=(t.get("output") or 0) + (t.get("reasoning") or 0),
                           cache_read=cache.get("read") or 0, cache_write=cache.get("write") or 0)
                for k in FIELDS:
                    rest[k] -= row[k]
                rows.append(dict(base, **row, id="opencode:" + m["id"], ts=m["time_created"] / 1000,
                                 model=(d.get("model") or {}).get("id")))
            rest = {k: max(0, v) for k, v in rest.items()}
            rows.append(dict(base, **rest, id="opencode:%s:other" % s["id"],
                             ts=s["time_created"] / 1000,
                             model=json.loads(s["model"] or "{}").get("id")))
            for row in rows:
                db.execute(UPSERT.split("ON CONFLICT")[0].replace("INSERT", "INSERT OR REPLACE", 1), row)
    finally:
        src.close()
