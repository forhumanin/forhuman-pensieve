#!/usr/bin/env python3
"""Tokens and time per project per day, read from the local logs of coding agents.

  python3 tracker.py scan                      read new log lines into the database
  python3 tracker.py report [--by linear] [--days 7]
  python3 tracker.py time [--days 7]           your hours per Linear project
  python3 tracker.py serve [--port 4777]       rescan every 10 s, and serve the dashboard on 127.0.0.1

  python3 tracker.py login-on                  run serve by itself, now and at every login
  python3 tracker.py login-off                 stop that

serve also fetches Garmin health data every 15 minutes and Linear projects and issues every
5 minutes, once garmin.py and linear.py have a key, and notes every 10 seconds which app is
in front, for the time tracking in worktime.py.
Stores counts, times, session titles, issue numbers, folders, app and model names only.
What was said in a conversation is never saved.
"""
import argparse
import json
import os
import plistlib
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import garmin
import attention
import calls
import linear
import worktime
from paths import DATA

HERE = Path(__file__).resolve().parent
HOME = Path.home()
ART = {".jpg": "image/jpeg", ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".mp3": "audio/mpeg"}
BULK = 5  # a session that updated more issues than this was tidying a list, not working on each of them
FIELDS = ("input", "output", "cache_read", "cache_write")
VERSION = 1  # of the database. A higher number than the saved one reads all logs again

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
  id TEXT PRIMARY KEY,            -- one row per model request, however often it was logged
  tool TEXT NOT NULL, machine TEXT NOT NULL, session TEXT, model TEXT,
  ts REAL NOT NULL,               -- Unix time, UTC; days are worked out in local time
  folder TEXT NOT NULL, subagent INTEGER NOT NULL DEFAULT 0,
  input INTEGER NOT NULL, output INTEGER NOT NULL,
  cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
  origin TEXT NOT NULL,           -- sort key that decides which logged copy sets the folder
  background INTEGER NOT NULL DEFAULT 0  -- 1: worked out from session totals, see add_background
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
CREATE INDEX IF NOT EXISTS usage_session ON usage(session);
CREATE TABLE IF NOT EXISTS snapshots (  -- Claude Code's own running totals for a session
  session TEXT, place TEXT, start INTEGER, ts REAL, folder TEXT, model TEXT,
  input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
  PRIMARY KEY (session, place, model)
);
CREATE TABLE IF NOT EXISTS files (  -- how far each log is read, and the last time and folder seen in it
  path TEXT PRIMARY KEY, inode INTEGER, offset INTEGER, stamp TEXT, cwd TEXT
);
CREATE TABLE IF NOT EXISTS folders (folder TEXT PRIMARY KEY, git_root TEXT, key TEXT, project TEXT);
CREATE TABLE IF NOT EXISTS linear (session TEXT PRIMARY KEY, id TEXT, key TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS t3 (session TEXT PRIMARY KEY);  -- sessions of other agents that T3 Code started
CREATE TABLE IF NOT EXISTS messages (  -- when you sent a message, never what it said
  id TEXT PRIMARY KEY, ts REAL NOT NULL, session TEXT NOT NULL,
  born REAL NOT NULL              -- age of the log it was in: a fork repeats messages in a newer log
);
CREATE INDEX IF NOT EXISTS messages_ts ON messages(ts);
"""

# Copies of a request can appear in several files, some with zeroed counts. Keep the
# largest counts, and take folder and session from the copy with the smallest origin.
UPSERT = """
INSERT INTO usage VALUES (:id,:tool,:machine,:session,:model,:ts,:folder,:subagent,
                          :input,:output,:cache_read,:cache_write,:origin,0)
ON CONFLICT(id) DO UPDATE SET
  input=max(input,excluded.input), output=max(output,excluded.output),
  cache_read=max(cache_read,excluded.cache_read), cache_write=max(cache_write,excluded.cache_write),
  session =CASE WHEN excluded.origin<origin THEN excluded.session  ELSE session  END,
  ts      =CASE WHEN excluded.origin<origin THEN excluded.ts       ELSE ts       END,
  folder  =CASE WHEN excluded.origin<origin THEN excluded.folder   ELSE folder   END,
  subagent=CASE WHEN excluded.origin<origin THEN excluded.subagent ELSE subagent END,
  origin  =min(origin,excluded.origin)
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    os.chmod(path, 0o600)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    old = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    db.executescript(SCHEMA + linear.SCHEMA + calls.SCHEMA)
    if "files" in old and not {"messages", "links", "calls"} <= old:
        with db:
            db.execute("DELETE FROM files")  # older version: read the logs again to find your messages, issues and connector calls
    if db.execute("PRAGMA user_version").fetchone()[0] < VERSION:
        with db:
            if "files" in old:
                db.execute("DELETE FROM files")  # older version: read the logs again, now for every agent's messages, issues and calls
            db.execute("PRAGMA user_version=%d" % VERSION)
    if "stamp" not in [c["name"] for c in db.execute("PRAGMA table_info(files)")]:
        db.executescript("DROP TABLE files;" + SCHEMA)  # older version: read the logs again from the start
    return db


# ---------- sources ----------

def claude_row(line, path, offset, machine):
    """One usage row from a Claude Code log line, or None if it isn't a model reply."""
    if b'"assistant"' not in line:
        return None
    d = json.loads(line)
    if d.get("type") != "assistant":
        return None
    m = d.get("message") or {}
    u = m.get("usage")
    if not u or not m.get("id") or m.get("model") == "<synthetic>":
        return None
    counts = dict(input=u.get("input_tokens") or 0, output=u.get("output_tokens") or 0,
                  cache_read=u.get("cache_read_input_tokens") or 0,
                  cache_write=u.get("cache_creation_input_tokens") or 0)
    stamp = d["timestamp"]
    zeroed = 0 if any(counts.values()) else 1
    return dict(counts, id="claude:" + m["id"], tool="Claude Code", machine=machine,
                session=d.get("sessionId"), model=m.get("model"),
                ts=datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp(),
                folder=d.get("cwd") or "", subagent=int(bool(d.get("isSidechain"))),
                origin="%d|%s|%s|%012d" % (zeroed, stamp, path, offset))


def field(line, name):
    found = re.search(rb'"%s":\s*("(?:[^"\\]|\\.)*")' % name, line)
    return json.loads(found.group(1)) if found else None


def save_snapshot(db, line, stamp, cwd, path, offset):
    d = json.loads(line)
    if d.get("type") != "cost-state":
        return
    start = d.get("startTime") or 0
    ts = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else start / 1000
    for model, u in (d.get("modelUsage") or {}).items():
        db.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?)", (
            d["sessionId"], "%s|%012d" % (path, offset), start, ts, cwd or "", model,
            u["inputTokens"], u["outputTokens"], u["cacheReadInputTokens"], u["cacheCreationInputTokens"]))


def add_background(db, machine):
    """Count calls Claude Code makes but doesn't log (titles, safety checks and similar).

    Its running total for a session, minus the logged requests up to that moment, is what
    the log misses. The day and folder of those calls aren't recorded, so they are shared
    out in proportion to the session's logged tokens.
    """
    snaps = {}  # session -> place -> {start, ts, folder, use: {model: counts}}
    for r in db.execute("SELECT * FROM snapshots"):
        snap = snaps.setdefault(r["session"], {}).setdefault(
            r["place"], dict(start=r["start"], ts=r["ts"], folder=r["folder"], use={}))
        snap["use"][r["model"]] = [r[f] for f in FIELDS]
    size = lambda snap: sum(map(sum, snap["use"].values()))
    first = dict(db.execute("SELECT session, min(ts) FROM usage WHERE background=0 GROUP BY session").fetchall())
    db.execute("DELETE FROM usage WHERE background=1")
    for session, places in snaps.items():
        last = max(places.values(), key=lambda x: (size(x), x["ts"]))
        # A forked session starts from its parent's total: same start time, older requests.
        parents = [x for other, theirs in snaps.items() for x in theirs.values()
                   if other != session and x["start"] == last["start"] and size(x) <= size(last)
                   and first.get(other, 9e99) < first.get(session, 9e99)]
        inherited = max(parents, key=size)["use"] if parents else {}
        logged, shares = {}, {}
        for r in db.execute("""SELECT model, folder, date(ts,'unixepoch','localtime') AS day, min(ts) AS ts,
                sum(input) AS input, sum(output) AS output, sum(cache_read) AS cache_read,
                sum(cache_write) AS cache_write FROM usage
                WHERE session=? AND background=0 AND ts<=? GROUP BY 1,2,3 ORDER BY 3,2,1""", (session, last["ts"])):
            counts = [r[f] for f in FIELDS]
            logged[r["model"]] = [a + b for a, b in zip(logged.get(r["model"], [0] * 4), counts)]
            old = shares.get((r["day"], r["folder"]), (r["ts"], 0))
            shares[r["day"], r["folder"]] = (min(old[0], r["ts"]), old[1] + sum(counts))
        parts = [(ts, k[1], w) for k, (ts, w) in shares.items() if w] or [(last["ts"], last["folder"], 1)]
        whole = sum(w for _, _, w in parts)
        for model, own in last["use"].items():
            missing = [max(0, a - b - c) for a, b, c in
                       zip(own, inherited.get(model, [0] * 4), logged.get(model, [0] * 4))]
            done = 0
            for i, (ts, folder, w) in enumerate(parts):
                share = [m * (done + w) // whole - m * done // whole for m in missing]
                done += w
                if any(share):
                    db.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?,0,?,?,?,?,'',1)", (
                        "claude-background:%s:%s:%d" % (session, model, i), "Claude Code", machine,
                        session, model, ts, folder, *share))


def new_lines(db, path):
    """(offset, line, keep) for each complete line added to a log since the last scan.

    keep holds the stamp and cwd remembered for this log. The caller updates them.
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return
    seen = db.execute("SELECT * FROM files WHERE path=?", (str(path),)).fetchone()
    offset = seen["offset"] if seen and seen["inode"] == st.st_ino and seen["offset"] <= st.st_size else 0
    if offset == st.st_size and seen:
        return
    keep = dict(stamp=seen["stamp"], cwd=seen["cwd"]) if offset else dict(stamp=None, cwd=None)
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break  # still being written; read it next time
            yield offset, line, keep
            offset += len(line)
    db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
               (str(path), st.st_ino, offset, keep["stamp"], keep["cwd"]))


UNREADABLE = (ValueError, KeyError, TypeError, AttributeError)  # what a damaged or unknown log line causes


def age(path):
    st = path.stat()
    return getattr(st, "st_birthtime", st.st_ctime)


def moment(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


# What every agent has in common. A reader below only has to find these four things in its own logs.

def you_sent(db, id, ts, session, text, born=0):
    if text.strip():
        worktime.remember(db, id, ts, session, born)
        linear.remember(db, id, ts, session, linear.typed(text), born)


def agent_said(db, id, ts, session, text, born=0):
    linear.remember(db, id, ts, session, linear.said(text), born)


def agent_used(db, id, ts, session, tool, given, born=0):
    calls.remember(db, id, ts, session, tool, born)
    linear.remember(db, id, ts, session, linear.touched(tool, given), born)


def tool_answered(db, id, content):
    linear.answered(db, id, linear.plain(content))


def scan_claude(db, root, machine):
    bad = changed = 0
    for path in sorted(Path(root).glob("**/*.jsonl")):
        born = None
        for offset, line, keep in new_lines(db, path):
            changed = 1
            born = born or age(path)
            try:
                sent = None
                row = claude_row(line, path, offset, machine)
                if b'"cost-state"' in line[:200]:
                    save_snapshot(db, line, keep["stamp"], keep["cwd"], path, offset)
                if b'"promptSource"' in line:
                    sent = worktime.message(json.loads(line))
                    if sent:
                        worktime.remember(db, *sent, born)
                linear.scan_line(db, line, bool(sent), born)
                calls.scan_line(db, line, born)
            except UNREADABLE:
                row, bad = None, bad + 1
            if row:
                db.execute(UPSERT, row)
            if b'"timestamp":' in line and b'"cwd":' in line:
                keep["stamp"] = field(line, b"timestamp") or keep["stamp"]
                keep["cwd"] = field(line, b"cwd") or keep["cwd"]
    if changed:
        add_background(db, machine)
    return bad


def omp_message(db, d, m, session, born, helper):
    ts, id = moment(d["timestamp"]), "omp:%s:%s" % (d["id"], d["timestamp"])
    if m.get("role") == "user" and m.get("attribution", "user") == "user" and not helper:
        you_sent(db, id, ts, session, linear.plain(m.get("content")), born)
    elif m.get("role") == "assistant":
        agent_said(db, id, ts, session, linear.plain(m.get("content")), born)
        for b in m.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "toolCall":
                agent_used(db, "omp:" + b["id"], ts, session, b["name"], b.get("arguments"), born)
    elif m.get("role") == "toolResult":
        tool_answered(db, "omp:" + str(m.get("toolCallId")), m.get("content"))


def scan_omp(db, root, machine):
    """OMP logs: <folder>/<time>_<session>.jsonl, with sub-agents in <folder>/<time>_<session>/."""
    bad = 0
    for path in sorted(Path(root).glob("*/**/*.jsonl")):
        parts = path.relative_to(root).parts
        main, born = parts[1][:-len(".jsonl")] if len(parts) == 2 else parts[1], None
        session = main.split("_")[-1]
        for offset, line, keep in new_lines(db, path):
            if b'"usage"' not in line and b'"session"' not in line and b'"title"' not in line[:20] and b'"role":"' not in line.replace(b" ", b""):
                continue
            born = born or age(path)
            try:
                d = json.loads(line)
                if d.get("type") == "title" and d.get("title") and len(parts) == 2:
                    db.execute("INSERT OR REPLACE INTO titles VALUES (?,?)", (main.split("_")[-1], d["title"]))
                if d.get("type") == "session":
                    keep["cwd"] = d.get("cwd")
                # model_usage: calls outside the conversation, such as titles and suggestions
                m = d.get("message") if d.get("type") == "message" else d if d.get("type") == "model_usage" else None
                if d.get("type") == "message":
                    omp_message(db, d, m, session, born, len(parts) > 2)
                u = (m or {}).get("usage")
                if not u or d["type"] == "message" and m.get("role") != "assistant":
                    continue
                stamp = d["timestamp"]
                db.execute(UPSERT, dict(
                    # A fork copies the older entries with the same id and time, so they count once.
                    id="omp:%s:%s" % (d["id"], stamp), tool="OMP", machine=machine, session=main.split("_")[-1],
                    model=m.get("model"), ts=datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp(),
                    folder=keep["cwd"] or "", subagent=int(len(parts) > 2), input=u["input"], output=u["output"],
                    cache_read=u["cacheRead"], cache_write=u["cacheWrite"],
                    origin="%s|%s|%012d" % (stamp, "/".join(parts[1:]), offset)))
            except UNREADABLE:
                bad += 1
    return bad


CODEX_LINES = (b'"session_meta"', b'"turn_context"', b'"token_usage_record"', b'"token_count"', b'"user_message"', b'"agent_message"',
               b'"function_call', b'"mcp_tool_call_end"', b'"web_search_call"')


def codex_head(path):
    """(session, from when, you wrote in it, age) from a log's first line. Sub-agents and one-off runs have no messages of yours."""
    with open(path, "rb") as f:
        d = json.loads(f.readline())
    p = d["payload"] if d.get("type") == "session_meta" else {}
    source = json.dumps(p.get("source") or "").lower()
    yours = bool(p) and "subagent" not in source and source != '"exec"' and p.get("session_id", p.get("id")) == p.get("id")
    return p.get("session_id") or p.get("id"), moment(d["timestamp"]) + 2 if p.get("forked_from_id") else 0, yours, age(path)


def codex_event(db, d, p, session, since, yours, born):
    ts, kind = moment(d["timestamp"]), p.get("type")
    if not session or ts < since:  # a fork starts with a copy of the older conversation
        return
    if kind == "user_message" and yours:
        you_sent(db, "codex:%s:%s" % (session, d["timestamp"]), ts, session, p.get("message") or "", born)
    elif kind == "agent_message":
        agent_said(db, "codex:%s:%s" % (session, d["timestamp"]), ts, session, p.get("message") or "", born)
    elif kind == "function_call":
        where = (p.get("namespace") or "").rstrip("_")
        agent_used(db, "codex:" + p["call_id"], ts, session, where + "__" + p["name"] if where else p["name"], json.loads(p.get("arguments") or "{}"), born)
    elif kind == "mcp_tool_call_end":
        what = p["invocation"]
        agent_used(db, "codex:" + p["call_id"], ts, session, "mcp__%s__%s" % (what["server"], what["tool"]), what.get("arguments"), born)
    elif kind == "web_search_call":
        agent_used(db, "codex:%s" % (p.get("id") or session + d["timestamp"]), ts, session, "web_search", None, born)
    elif kind == "function_call_output":
        output = p.get("output")
        tool_answered(db, "codex:" + p["call_id"], output.get("content") if isinstance(output, dict) else output)


def scan_codex(db, home, machine):
    """Codex logs, which hold one token_usage_record per finished request."""
    bad = 0
    for path in sorted(p for d in ("sessions", "archived_sessions") for p in (Path(home) / d).glob("**/*.jsonl")):
        head = None
        for offset, line, keep in new_lines(db, path):
            if not any(k in line[:200] for k in CODEX_LINES):
                continue
            try:
                d = json.loads(line)
                p = d["payload"]
                if d["type"] in ("event_msg", "response_item") and p.get("type") != "token_count":
                    head = head or codex_head(path)
                    codex_event(db, d, p, *head)
                if d["type"] in ("session_meta", "turn_context"):
                    keep["cwd"] = p.get("cwd") or keep["cwd"]
                elif p.get("type") == "token_count" and p.get("info") and keep["stamp"] != "counted":
                    keep["stamp"] = "uncounted"  # used tokens without a record, see codex_gaps
                elif d["type"] == "token_usage_record":
                    u, stamp = p["usage"], d["timestamp"]
                    cached, written = u["cached_input_tokens"], u.get("cache_write_input_tokens") or 0
                    db.execute(UPSERT, dict(  # input_tokens includes the cached ones, output_tokens the reasoning
                        id="codex:" + (p.get("response_id") or "%s:%s" % (p["turn_id"], p["thread_token_usage"]["total_tokens"])),
                        tool="Codex", machine=machine, session=p["session_id"], model=p.get("model"),
                        ts=datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp(), folder=keep["cwd"] or "",
                        subagent=int(p["thread_id"] != p["session_id"]), input=u["input_tokens"] - cached - written,
                        output=u["output_tokens"], cache_read=cached, cache_write=written,
                        origin="%s|%s|%012d" % (stamp, path.name, offset)))
                    keep["stamp"] = "counted"
            except UNREADABLE:
                bad += 1
    return bad


def codex_gaps(db):
    """Older Codex versions logged only running totals, which aren't counted. Say so."""
    n = db.execute("SELECT count(*) FROM files WHERE stamp='uncounted'").fetchone()[0]
    return ["%d Codex sessions are from an older Codex version, and are not counted" % n] if n else []


def scan_t3(db, path):
    """T3 Code runs other agents, whose own logs are counted already. Only note which sessions are its own."""
    if not Path(path).exists():
        return
    src = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)
    try:
        for (payload,) in src.execute("SELECT payload_json FROM orchestration_v2_projection_provider_threads").fetchall():
            native = (json.loads(payload).get("nativeThreadRef") or {}).get("nativeId")
            if native:
                db.execute("INSERT OR IGNORE INTO t3 VALUES (?)", (native,))
    finally:
        src.close()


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


def scan_opencode(db, path, machine):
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


# ---------- folder -> project ----------

def git_root(folder):
    p = Path(folder)
    for d in [p, *p.parents]:
        if d == HOME or d == Path("/"):
            return None
        if (d / ".git").exists():
            return str(d)
    return None


def resolve(folder, root, config):
    """(key, name) of the project a folder belongs to. projects.json wins over the defaults."""
    folder = folder.split("/.claude/worktrees/")[0]
    under = lambda parent: folder == parent or folder.startswith(parent.rstrip("/") + "/")
    expand = lambda p: os.path.expanduser(p).rstrip("/")
    rules = [(expand(p), name) for name, paths in config.get("projects", {}).items() for p in paths]
    named = config.get("projects", {})  # a default with a configured name joins that project
    hits = [r for r in rules if under(r[0])]
    if hits:
        name = max(hits, key=lambda r: len(r[0]))[1]
        return name, name
    if "/scratch-workspaces/" in folder or "/.t3/scratch/" in folder:
        return "scratch", "Scratch (no project)"
    if root and under(root):
        name = os.path.basename(root)
        return (name if name in named else root), name
    parents = [expand(p) for p in config.get("containers", [])] + [str(HOME)]
    for parent in sorted(parents, key=len, reverse=True):
        if folder == parent:
            return parent, "Home folder" if parent == str(HOME) else os.path.basename(parent)
        if under(parent):
            name = folder[len(parent) + 1:].split("/")[0]
            return (name if name in named else parent + "/" + name), name
    return folder, folder or "Unknown"


def map_folders(db, config_path):
    config = json.loads(Path(config_path).read_text()) if Path(config_path).exists() else {}
    known = {r["folder"]: r for r in db.execute("SELECT * FROM folders")}
    for (folder,) in db.execute("SELECT DISTINCT folder FROM usage").fetchall():
        old = known.get(folder)
        root = git_root(folder) or (old["git_root"] if old else None)  # remember deleted repos
        key, name = resolve(folder, root, config)
        if not old or (old["git_root"], old["key"], old["project"]) != (root, key, name):
            db.execute("INSERT OR REPLACE INTO folders VALUES (?,?,?,?)", (folder, root, key, name))


def load_linear(db, folder):
    """The Linear project chosen for each session, saved by ~/.claude/linear-project/hook.py."""
    path = Path(folder) / "sessions.jsonl"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        r = json.loads(line)
        if r["id"]:
            db.execute("INSERT OR REPLACE INTO linear VALUES (?,?,?,?)", (r["session"], r["id"], r["key"], r["name"]))
    for p in json.loads((Path(folder) / "projects.json").read_text()):  # follow renames
        db.execute("UPDATE linear SET key=?, name=? WHERE id=?", (p["key"], p["name"], p["id"]))


def scan(db, args):
    machine = socket.gethostname().split(".")[0]
    bad, warnings = 0, []
    with db:
        for name, work in (("Claude Code", lambda: scan_claude(db, args.claude, machine)),
                           ("OpenCode", lambda: scan_opencode(db, args.opencode, machine)),
                           ("OMP", lambda: scan_omp(db, args.omp, machine)),
                           ("Codex", lambda: scan_codex(db, args.codex, machine)),
                           ("T3 Code", lambda: scan_t3(db, args.t3))):
            try:
                bad += work() or 0
            except (sqlite3.Error, OSError) + UNREADABLE as e:  # one agent's new format must not stop the others
                warnings.append("%s could not be read: %s: %s" % (name, type(e).__name__, e))
        map_folders(db, args.config)
        load_linear(db, args.linear)
        linear.load_hand(db, args.linear)
        warnings += codex_gaps(db)
    if bad:
        warnings.append("%d log lines could not be read" % bad)
    return warnings


# ---------- questions ----------

GROUPS = {"project": "p.key", "linear": "coalesce(l.id,'')", "day": "date(u.ts,'unixepoch','localtime')", "model": "u.model",
          "tool": "u.tool||CASE WHEN u.session IN (SELECT session FROM t3) THEN ' in T3 Code' ELSE '' END", "machine": "u.machine", "folder": "u.folder", "session": "u.session"}


def query(db, by, start=None, end=None):
    """Token sums grouped by any mix of GROUPS. start and end are local days, both included."""
    if not by or any(g not in GROUPS for g in by):
        raise ValueError("'by' must be one or more of: " + ", ".join(GROUPS))
    for d in (start, end):
        if d:
            date.fromisoformat(d)
    shown = dict(GROUPS, project="p.project", linear="coalesce(l.name,'Not assigned')")
    cols = ", ".join("%s AS %s" % (shown[g], g) for g in by)
    if "project" in by:
        cols += ", p.key AS project_key"
    if "linear" in by:
        cols += ", l.id AS linear_id, l.key AS linear_key"
    day = GROUPS["day"]
    sql = """SELECT %s, sum(input+output+cache_read+cache_write) AS total, sum(input) AS input,
             sum(output) AS output, sum(cache_read) AS cache_read, sum(cache_write) AS cache_write,
             sum(background*(input+output+cache_read+cache_write)) AS background,
             sum(1-background) AS requests, count(DISTINCT u.session) AS sessions
             FROM usage u JOIN folders p USING(folder) LEFT JOIN linear l USING(session)
             WHERE %s >= ? AND %s <= ? GROUP BY %s ORDER BY %s""" % (
        cols, day, day, ", ".join(GROUPS[g] for g in by), "day, total DESC" if "day" in by else "total DESC")
    return [dict(r) for r in db.execute(sql, (start or "0000", end or "9999"))]


def sessions(db, start=None, end=None):
    """Every session with tokens between two local days, those without a Linear project first."""
    for d in (start, end):
        if d:
            date.fromisoformat(d)
    return [dict(r) for r in db.execute("""SELECT u.session, min(%s) AS tool, min(u.ts) AS start, max(u.ts) AS last,
        min(p.project) AS folder, sum(input+output+cache_read+cache_write) AS total, l.id AS linear_id, l.name AS linear
        FROM usage u JOIN folders p USING(folder) LEFT JOIN linear l USING(session)
        WHERE %s >= ? AND %s <= ? AND u.session IS NOT NULL GROUP BY u.session HAVING total > 0
        ORDER BY l.id IS NOT NULL, total DESC""" % (GROUPS["tool"], GROUPS["day"], GROUPS["day"]), (start or "0000", end or "9999"))]


def assign_session(db, folder, body):
    """Set a session's Linear project, in the same file the question in Claude Code uses."""
    known = {p["id"]: p for p in worktime.projects(folder)}
    session, wanted = (body.get("session"), body.get("project")) if isinstance(body, dict) else (None, None)
    if not isinstance(wanted, str) or wanted not in known:
        raise ValueError("unknown project")
    row = isinstance(session, str) and db.execute("SELECT folder FROM usage WHERE session=? ORDER BY ts", (session,)).fetchone()
    if not row:
        raise ValueError("unknown session")
    fd = os.open(str(Path(folder) / "sessions.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(dict(known[wanted], session=session, ts=time.time(), cwd=row["folder"])) + "\n")
    with db:
        load_linear(db, folder)


KINDS = "sum(input) AS input, sum(output) AS output, sum(cache_read) AS cache_read, sum(cache_write) AS cache_write"
TOTAL = "coalesce(sum(input+output+cache_read+cache_write),0) AS total"


def details(db, folder, where="1", values=(), span=(0, 9e12)):
    """Everything about some of the usage: token kinds, hours or days, models, agents, projects and sessions.

    where picks rows of usage u joined with the session's project l. span: the same time as Unix times, for issue links.
    """
    source = " FROM usage u JOIN folders p USING(folder) LEFT JOIN linear l USING(session) WHERE u.ts>=? AND u.ts<? AND " + where
    span_values = tuple(span) + tuple(values)
    rows = lambda cols, tail="": [dict(r) for r in db.execute("SELECT " + cols + source + tail, span_values)]
    out = rows(TOTAL + "," + KINDS + ", sum(1-background) AS requests, count(DISTINCT u.session) AS sessions,"
               " sum(subagent*(input+output+cache_read+cache_write)) AS subagents, sum(background*(input+output+cache_read+cache_write)) AS background")[0]
    group = lambda name, expr: rows("%s AS %s, %s, %s" % (expr, name, TOTAL, KINDS), " GROUP BY 1 HAVING total>0 ORDER BY total DESC")
    out = {"tokens": {k: v or 0 for k, v in out.items()}, "models": group("model", "u.model"), "agents": group("tool", GROUPS["tool"]),
           "days": sorted(group("day", GROUPS["day"]), key=lambda r: r["day"]),
           "hours": sorted(group("hour", "CAST(strftime('%H',u.ts,'unixepoch','localtime') AS INTEGER)"), key=lambda r: r["hour"])}
    out["projects"] = rows("l.id AS id, coalesce(l.name,'Not assigned') AS name, l.key AS key, count(DISTINCT u.session) AS sessions, %s, %s" % (TOTAL, KINDS),
                           " GROUP BY coalesce(l.id,'') HAVING total>0 ORDER BY total DESC")
    found = rows("u.session, min(%s) AS tool, min(u.ts) AS start, max(u.ts) AS last, min(p.project) AS folder, l.id AS linear_id,"
                 " l.name AS linear, sum(1-background) AS requests, %s, %s" % (GROUPS["tool"], TOTAL, KINDS),
                 " AND u.session IS NOT NULL GROUP BY u.session HAVING total>0 ORDER BY last DESC")
    titles = dict(db.execute("SELECT session, title FROM titles").fetchall())
    sent = dict(db.execute("SELECT session, count(*) FROM messages WHERE ts>=? AND ts<? GROUP BY 1", span).fetchall())
    ever = {}
    known = linear.index(folder)
    for (session, issue), how in linear.links(db, folder).items():
        ever.setdefault(session, []).append(dict(id=issue, key=known[issue]["key"], title=known[issue]["title"], type=known[issue]["type"],
                                                 project=known[issue]["project"], **how))
    for r in found:
        r["title"], r["messages"], r["issues"] = titles.get(r["session"]) or None, sent.get(r["session"], 0), ever.get(r["session"], [])
        if not r["linear_id"]:  # a guess to accept with one click: the project most of its issues are in
            homes = [i["project"] for i in r["issues"] if i["project"]]
            r["suggest"] = max(sorted(set(homes)), key=homes.count) if homes else None
    out["sessions"] = found
    out["calls"] = calls.report(db, {r["session"] for r in found} if where != "1" else None, span)
    for r in found:
        r["calls"] = out["calls"]["sessions"].get(r["session"], 0)
    return out


def worked_issues(db, folder, sessions, span=(0, 9e12)):
    """The issues some sessions worked on, with those sessions' tokens. A session on several issues counts whole for each."""
    known, by, out = linear.index(folder), {r["session"]: r for r in sessions}, {}
    for (session, issue), how in linear.links(db, folder, *span).items():
        if session in by:
            o = out.setdefault(issue, dict(known[issue], sessions=[], total=0, last=0))
            o["sessions"].append(dict(session=session, kinds=how["kinds"], first=how["first"], last=how["last"]))
            o["total"] += by[session]["total"]
            o["last"] = max(o["last"], how["last"])
    return sorted(out.values(), key=lambda o: -o["last"])


def mark_bulk(issues):
    """Mark issues that were only changed along with many others in one session, such as a clean-up of the whole list."""
    count = {}
    for i in issues:
        for s in i["sessions"]:
            count[s["session"]] = count.get(s["session"], 0) + (s["kinds"] == ["updated"])
    for i in issues:
        i["bulk"] = all(s["kinds"] == ["updated"] and count[s["session"]] > BULK for s in i["sessions"])
    return issues


def local_day(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().date().isoformat() if stamp else None


def day_report(usage, db, health, folder, day, now):
    span, name = worktime.period(day, day), day.isoformat()
    out = dict(details(usage, folder, span=span), day=name)
    out["issues"] = mark_bulk(worked_issues(usage, folder, out["sessions"], span))
    listed = linear.load(folder)["issues"]
    out["completed"] = [i for i in listed if i["type"] == "completed" and local_day(i["completed"]) == name]
    out["due"] = [i for i in listed if i["due"] == name]
    out["time"] = worktime.summary(usage, db, folder, day, day, now)
    out["blocks"] = worktime.blocks(usage, db, folder, day, now)
    out["agents_at_work"] = worktime.side_by_side(usage, db, folder, day)
    out["health"] = (garmin.days(health, name, name) or [{}])[0]
    out["activities"] = garmin.activities(health, name, name)
    out["series"] = garmin.series(health, name)
    return out


def effort(usage, db, folder, today, now, days=7):
    """{project: what you and your agents put in over the last days, and when it was last worked on}"""
    out = {p: dict(seconds=0, agent=0, last=last) for p, last in usage.execute(
        "SELECT l.id, max(u.ts) FROM usage u JOIN linear l USING(session) WHERE background=0 GROUP BY 1")}
    for r in worktime.summary(usage, db, folder, today - timedelta(days=days - 1), today, now)["rows"]:
        e = out.setdefault(r["linear_id"], dict(seconds=0, agent=0, last=0))
        e["seconds"] += r["seconds"]
        e["agent"] += r["agent"]
    return out


def project_report(usage, db, folder, id, first, last, now):
    known = {p["id"]: p for p in linear.load(folder)["projects"]}
    if id not in known and id != "none":
        raise ValueError("unknown project")
    span = worktime.period(first, last)
    out = dict(details(usage, folder, "l.id=?", (id,), span), project=known.get(id, worktime.NONE))
    del out["projects"]
    worked = {i["id"]: i for i in worked_issues(usage, folder, out["sessions"], span)}
    own = [i for i in linear.load(folder)["issues"] if i["project"] == id]
    out["issues"] = [dict(i, sessions=[], total=0, last=0, **{}) if i["id"] not in worked else worked[i["id"]] for i in own]
    out["elsewhere"] = [i for k, i in worked.items() if i["project"] != id]  # issues of other projects its sessions touched
    out["time"] = [r for r in worktime.summary(usage, db, folder, first, last, now)["rows"] if r["linear_id"] == id]
    return out


def issue_report(usage, folder, id):
    issue = linear.index(folder).get(id)
    if not issue:
        raise ValueError("unknown issue")
    how = {s: v for (s, i), v in linear.links(usage, folder).items() if i == issue["id"]}
    marks = ",".join("?" * len(how))
    out = details(usage, folder, "u.session IN (%s)" % marks, tuple(how))
    for r in out["sessions"]:
        r["how"] = how[r["session"]]
    home = next((p for p in linear.load(folder)["projects"] if p["id"] == issue["project"]), None)
    return dict(out, issue=issue, project=home)


def session_report(usage, db, folder, id, now):
    out = details(usage, folder, "u.session=?", (id,))
    if not out["sessions"]:
        raise ValueError("unknown session")
    out["session"] = out.pop("sessions")[0]
    del out["projects"]
    folders = usage.execute("SELECT folder FROM usage WHERE session=? GROUP BY 1 ORDER BY sum(output) DESC LIMIT 1", (id,)).fetchone()
    out["session"]["path"] = folders[0]
    out["messages"] = [r[0] for r in usage.execute("SELECT ts FROM messages WHERE session=? ORDER BY ts", (id,))]
    stamps = [r[0] for r in usage.execute("SELECT ts FROM usage WHERE session=? AND background=0 ORDER BY ts", (id,))]
    out["session"]["agent_seconds"] = sum(b - a for a, b in zip(stamps, stamps[1:]) if b - a <= worktime.AGENT_PAUSE)
    return out


def calendar(usage, db, health, folder, first, last, now):
    """One small record per day, for the calendar and the trends."""
    out = {}
    row = lambda day: out.setdefault(day, dict(day=day, total=0, output=0, sessions=0, seconds=0, agent=0, issues=0, completed=0, calls=0, service=None, top=None, health={}))
    for r in query(usage, ["day"], first.isoformat(), last.isoformat()):
        row(r["day"]).update({k: r[k] for k in ("total", "input", "output", "cache_read", "cache_write", "sessions")})
    for day, (n, service) in calls.per_day(usage, worktime.period(first, last)).items():
        row(day).update(calls=n, service=service)
    best = {}
    for r in worktime.summary(usage, db, folder, first, last, now)["rows"]:
        o = row(r["day"])
        o["seconds"] += r["seconds"]
        o["agent"] += r["agent"]
        if r["linear_id"] and r["seconds"] > best.get(r["day"], 0):
            best[r["day"]], o["top"] = r["seconds"], r["linear_id"]
    for r in garmin.days(health, first.isoformat(), last.isoformat()):
        row(r["day"])["health"] = {k: v for k, v in r.items() if k != "day" and v is not None}
    for i in linear.load(folder)["issues"]:
        day = i["type"] == "completed" and local_day(i["completed"])
        if day and first.isoformat() <= day <= last.isoformat():
            row(day)["completed"] += 1
    return [out[d] for d in sorted(out)]


def report(db, by, days):
    start = (date.today() - timedelta(days=days - 1)).isoformat() if days else None
    rows = query(db, by, start)
    nums = ["total", "input", "output", "cache_read", "cache_write", "background", "requests"]
    table = [by + nums] + [[str(r[g]) for g in by] + ["{:,}".format(r[n]) for n in nums] for r in rows]
    table.append(["TOTAL"] + [""] * (len(by) - 1) + ["{:,}".format(sum(r[n] for r in rows)) for n in nums])
    widths = [max(len(r[i]) for r in table) for i in range(len(table[0]))]
    for r in table:
        print("  ".join(c.ljust(w) if i < len(by) else c.rjust(w)
                        for i, (c, w) in enumerate(zip(r, widths))).rstrip())


def body(folder):
    """What you measured by hand with a tape or scale, oldest first. Kept in body.json beside health.db."""
    file = Path(folder) / "body.json"
    return sorted(json.loads(file.read_text()), key=lambda r: r["day"]) if file.exists() else []


# ---------- server ----------

def make_server(args):
    state = {"last_scan": None, "error": None, "warnings": [], "busy": False}
    mac = {"on": args.activity_every > 0, "error": None}
    changing = threading.Lock()
    watch = {"key_saved": None, "error": None, "busy": False}
    tasks = {"key_saved": None, "error": None, "busy": False}
    wake = {name: threading.Event() for name in ("scan", "garmin", "linear")}

    class Handler(BaseHTTPRequestHandler):
        def local(self):
            # Refuse other host names, so a website can't reach this through DNS tricks.
            return self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")

        def do_POST(self):
            """Changes to your time. A page of another website must never be able to make one."""
            origin, size = self.headers.get("Origin"), self.headers.get("Content-Length", "")
            if (not self.local() or origin not in (None, "http://" + self.headers["Host"])
                    or self.headers.get("Content-Type", "").split(";")[0] != "application/json"):
                self.close_connection = True
                return self.reply(403, {"error": "local use only"})
            if self.path not in ("/api/time/switch", "/api/time/assign", "/api/session", "/api/issue", "/api/sync") or not size.isdigit() or int(size) > 10000:
                self.close_connection = True
                return self.reply(404, {"error": "try /api/time/switch, /api/time/assign, /api/session, /api/issue or /api/sync"})
            body = self.rfile.read(int(size))
            if self.path == "/api/sync":
                for name, info, on in (("scan", state, True), ("garmin", watch, args.garmin_every > 0), ("linear", tasks, args.linear_every > 0)):
                    if on:  # also without a key, since you may just have saved one
                        info["busy"] = True
                        wake[name].set()
                return self.reply(200, {})
            with changing:
                if self.path == "/api/issue":
                    return self.answer_time(lambda usage, db, now: linear.link(usage, args.linear, json.loads(body)) or {})
                if self.path == "/api/session":
                    return self.answer_time(lambda usage, db, now: assign_session(usage, args.linear, json.loads(body)) or {})
                self.answer_time(lambda usage, db, now: worktime.change(
                    usage, db, args.linear, self.path, json.loads(body), now) or worktime.state(db, args.linear, now))

        def answer_time(self, work):
            usage, db = connect(args.db), worktime.connect(args.time_db)
            try:
                self.reply(200, work(usage, db, time.time()))
            except ValueError as e:
                self.reply(400, {"error": str(e)})
            finally:
                usage.close()
                db.close()

        def do_GET(self):
            if not self.local():
                return self.reply(403, {"error": "local use only"})
            url = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(url.query).items()}
            if url.path == "/":
                return self.send(200, (HERE / "dashboard.html").read_bytes(), "text/html; charset=utf-8", {
                    # The page can load nothing from, and send nothing to, anywhere but this server.
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                               "connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})
            if url.path.startswith("/art/"):  # the page's pictures, only the files in that folder
                art = {p.name: p for p in (HERE / "art").iterdir()} if (HERE / "art").is_dir() else {}
                file = art.get(url.path[5:])
                if not file or file.suffix not in ART:
                    return self.reply(404, {"error": "no such picture"})
                data, more = file.read_bytes(), {"Cache-Control": "max-age=86400", "Accept-Ranges": "bytes"}
                part = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")  # browsers ask for music in parts
                if part and int(part[1]) < len(data):
                    first, last = int(part[1]), min(int(part[2] or len(data) - 1), len(data) - 1)
                    if first <= last:
                        return self.send(206, data[first:last + 1], ART[file.suffix], dict(more, **{"Content-Range": "bytes %d-%d/%d" % (first, last, len(data))}))
                return self.send(200, data, ART[file.suffix], more)
            if url.path == "/api/health":
                saved = linear.load(args.linear)
                return self.reply(200, dict(state, scan_every_seconds=args.every, garmin=dict(watch, every_minutes=args.garmin_every), linear=dict(
                    tasks, every_minutes=args.linear_every, synced=saved["synced"], live=saved["live"])))
            if url.path == "/api/linear":
                return self.reply(200, linear.load(args.linear))
            if url.path in ("/api/day", "/api/project", "/api/issue", "/api/session", "/api/calendar", "/api/calls", "/api/attention"):
                return self.details(url.path, q)
            if url.path in ("/api/garmin", "/api/garmin/day"):
                return self.garmin(url.path, q)
            if url.path in ("/api/time", "/api/time/day"):
                today = date.today()
                day = lambda name, default: date.fromisoformat(q[name]) if name in q else default
                if url.path.endswith("/day"):
                    return self.answer_time(lambda usage, db, now: {"day": day("date", today).isoformat(), "blocks": worktime.blocks(
                        usage, db, args.linear, day("date", today), now)})
                return self.answer_time(lambda usage, db, now: dict(
                    worktime.summary(usage, db, args.linear, day("from", today - timedelta(days=6)), day("to", today), now),
                    mac=mac, **worktime.state(db, args.linear, now)))
            if url.path not in ("/api/usage", "/api/sessions"):
                return self.reply(404, {"error": "try /, /api/day?date=2026-12-31, /api/calendar, /api/linear, /api/project?id=, /api/issue?id=, "
                                                 "/api/session?id=, /api/calls, /api/attention, /api/usage?by=project,day, /api/sessions, /api/time, /api/garmin or /api/health"})
            db = connect(args.db)
            try:
                rows = (sessions(db, q.get("from"), q.get("to")) if url.path == "/api/sessions" else
                        query(db, q.get("by", "project").split(","), q.get("from"), q.get("to")))
                self.reply(200, {"last_scan": state["last_scan"], "rows": rows})
            except ValueError as e:
                self.reply(400, {"error": str(e)})
            finally:
                db.close()

        def details(self, path, q):
            health = garmin.connect(args.health_db)
            folder, id = args.linear, q.get("id", "")
            try:
                today = date.today()
                day = lambda name, default: date.fromisoformat(q[name]) if name in q else default
                first, last = day("from", today - timedelta(days=29)), day("to", today)
                self.answer_time({
                    "/api/day": lambda usage, db, now: day_report(usage, db, health, folder, day("date", today), now),
                    "/api/calendar": lambda usage, db, now: {"days": calendar(usage, db, health, folder, first, last, now)},
                    "/api/attention": lambda usage, db, now: attention.report(linear.load(folder), effort(usage, db, folder, today, now), today),
                    "/api/calls": lambda usage, db, now: calls.overview(usage, worktime.period(first, last)),
                    "/api/project": lambda usage, db, now: project_report(usage, db, folder, id, first, last, now),
                    "/api/issue": lambda usage, db, now: issue_report(usage, folder, id),
                    "/api/session": lambda usage, db, now: session_report(usage, db, folder, id, now)}[path])
            except ValueError as e:
                self.reply(400, {"error": str(e)})
            finally:
                health.close()

        def garmin(self, path, q):
            db = garmin.connect(args.health_db)
            try:
                for d in ("from", "to", "date"):
                    if d in q:
                        q[d] = date.fromisoformat(q[d]).isoformat()
                if path.endswith("/day"):
                    return self.reply(200, garmin.series(db, q.get("date", date.today().isoformat())))
                span = q.get("from"), q.get("to")
                self.reply(200, {"days": garmin.days(db, *span), "activities": garmin.activities(db, *span),
                                 "body": body(Path(args.health_db).parent),
                                 "sync": dict(watch, every_minutes=args.garmin_every, datasets=garmin.status(db))})
            except ValueError as e:
                self.reply(400, {"error": str(e)})
            finally:
                db.close()

        def reply(self, code, body):
            self.send(code, json.dumps(body).encode(), "application/json")

        def send(self, code, data, kind, headers=None):
            self.send_response(code)
            for name, value in dict({"Content-Type": kind, "Content-Length": str(len(data)), "Cache-Control": "no-store",
                                     "X-Content-Type-Options": "nosniff"}, **(headers or {})).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    def loop():
        while True:
            try:
                db = connect(args.db)
                try:
                    state["warnings"] = scan(db, args)
                finally:
                    db.close()
                state["last_scan"] = datetime.now().astimezone().isoformat(timespec="seconds")
                state["error"] = None
            except Exception as e:  # keep serving, and show the problem in /api/health
                before, state["error"] = state["error"], "%s: %s" % (type(e).__name__, e)
                if state["error"] != before:  # not every 30 s, so the log stays small
                    print(datetime.now().strftime("%F %T"), "scan failed:", state["error"], file=sys.stderr, flush=True)
            state["busy"] = False
            wake["scan"].wait(args.every)
            wake["scan"].clear()

    def linear_loop():
        while True:
            try:
                key = garmin.load_key(args.linear_keychain)
                tasks["key_saved"] = key is not None
                if key:
                    linear.sync(args.linear, key, time.time(), args.linear_url)
                tasks["error"] = None
            except Exception as e:
                before, tasks["error"] = tasks["error"], str(e) if isinstance(e, linear.LinearError) else "%s: %s" % (type(e).__name__, e)
                if tasks["error"] != before:
                    print(datetime.now().strftime("%F %T"), "Linear sync failed:", tasks["error"], file=sys.stderr, flush=True)
            tasks["busy"] = False
            # Without a key, look for one every minute. That only asks this Mac's Keychain.
            wake["linear"].wait(args.linear_every * 60 if tasks["key_saved"] else min(60, args.linear_every * 60))
            wake["linear"].clear()

    def garmin_loop():
        client, last, asked = None, None, False
        while True:
            try:
                key = garmin.load_key(args.garmin_keychain)
                watch["key_saved"] = key is not None
                if not key:
                    client = last = None
                elif not client or client.key != key:
                    client, last = garmin.Client(key, args.garmin_url), None  # a new key syncs at once
                if client and (last is None or asked and time.time() - last >= 60 or time.time() - last >= args.garmin_every * 60):
                    last = time.time()
                    db = garmin.connect(args.health_db)
                    try:
                        garmin.sync(db, client)
                    finally:
                        db.close()
                watch["error"] = None
            except Exception as e:  # each dataset's own errors are in /api/garmin under sync
                before, watch["error"] = watch["error"], "%s: %s" % (type(e).__name__, e)
                if watch["error"] != before:
                    print(datetime.now().strftime("%F %T"), "Garmin sync failed:", watch["error"], file=sys.stderr, flush=True)
            watch["busy"] = False
            asked = wake["garmin"].wait(min(60, args.garmin_every * 60))
            wake["garmin"].clear()

    def mac_loop():
        running = False
        while True:
            try:
                db = worktime.connect(args.time_db)
                try:
                    while True:
                        worktime.record(db, time.time(), *worktime.look(), args.activity_every, running)
                        running, mac["error"] = True, None
                        time.sleep(args.activity_every)
                finally:
                    db.close()
            except Exception as e:
                before, mac["error"] = mac["error"], "%s: %s" % (type(e).__name__, e)
                if mac["error"] != before:
                    print(datetime.now().strftime("%F %T"), "Mac activity failed:", mac["error"], file=sys.stderr, flush=True)
                time.sleep(args.activity_every)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    threading.Thread(target=loop, daemon=True).start()
    if args.garmin_every > 0:
        threading.Thread(target=garmin_loop, daemon=True).start()
    if args.linear_every > 0:
        threading.Thread(target=linear_loop, daemon=True).start()
    if args.activity_every > 0:
        threading.Thread(target=mac_loop, daemon=True).start()
    return server


# ---------- start at login ----------

LABEL = "local.personal-tracker"
AGENT = HOME / "Library" / "LaunchAgents" / (LABEL + ".plist")
LOG = HOME / "Library" / "Logs" / "personal-tracker.log"


def agent():
    """What macOS should run: serve, started at login and again if it ever stops."""
    return {"Label": LABEL, "ProgramArguments": ["/usr/bin/python3", str(HERE / "tracker.py"), "serve"],
            "WorkingDirectory": str(HERE), "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30,
            "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG), "Umask": 0o077}


def launchctl(*args):
    return subprocess.run(["/bin/launchctl"] + list(args), capture_output=True, text=True)


def login_off():
    """Stop the background tracker, and wait until it is gone."""
    target = "gui/%d/%s" % (os.getuid(), LABEL)
    launchctl("bootout", target)
    for _ in range(50):
        if launchctl("print", target).returncode:
            break
        time.sleep(0.2)
    if AGENT.exists():
        AGENT.unlink()


def login_on(port):
    login_off()  # also makes it safe to run again, such as after moving this folder
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            sys.exit("Port %d is in use, probably by a tracker in a Terminal tab. Stop that one first." % port)
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    AGENT.write_bytes(plistlib.dumps(agent()))
    r = launchctl("bootstrap", "gui/%d" % os.getuid(), str(AGENT))
    if r.returncode:
        AGENT.unlink()
        sys.exit("macOS did not accept it: " + r.stderr.strip())


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["scan", "report", "time", "serve", "login-on", "login-off"])
    p.add_argument("--by", default="project", help="any mix of: " + ", ".join(GROUPS))
    p.add_argument("--days", type=int, help="only the last N days, today included")
    p.add_argument("--port", type=int, default=4777)
    p.add_argument("--every", type=float, default=10, help="seconds between scans in serve")
    p.add_argument("--garmin-every", type=float, default=15, help="minutes between Garmin syncs in serve; 0 is off")
    p.add_argument("--linear-every", type=float, default=5, help="minutes between Linear syncs in serve; 0 is off")
    p.add_argument("--activity-every", type=float, default=10, help="seconds between looks at the app in front in serve; 0 is off")
    p.add_argument("--time-db", default=str(DATA / "time.db"))
    p.add_argument("--db", default=str(DATA / "usage.db"))
    p.add_argument("--health-db", default=str(DATA / "health.db"))
    p.add_argument("--config", default=str(DATA / "projects.json"))
    p.add_argument("--claude", default=str(HOME / ".claude" / "projects"))
    p.add_argument("--linear", default=str(HOME / ".claude" / "linear-project"))
    p.add_argument("--opencode", default=str(HOME / ".local/share/opencode/opencode.db"))
    p.add_argument("--omp", default=str(HOME / ".omp/agent/sessions"))
    p.add_argument("--codex", default=str(HOME / ".codex"))
    p.add_argument("--t3", default=str(HOME / ".t3/userdata/statev2.sqlite"))
    p.set_defaults(garmin_url=garmin.BASE_URL, garmin_keychain=garmin.KEYCHAIN, linear_url=linear.URL, linear_keychain=linear.KEYCHAIN)  # changed only by the tests
    return p


def main():
    args = parser().parse_args()
    if args.command == "serve":
        server = make_server(args)
        print("Dashboard: http://127.0.0.1:%d/" % args.port, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    if args.command == "login-on":
        login_on(args.port)
        print("Running, and it will start at every login. Dashboard: http://127.0.0.1:%d/\nLog: %s" % (args.port, LOG))
        return
    if args.command == "login-off":
        login_off()
        print("Stopped. It no longer starts at login.")
        return
    db = connect(args.db)
    for w in scan(db, args):
        print("Warning:", w, file=sys.stderr)
    if args.command == "time":
        worktime.report(db, worktime.connect(args.time_db), args.linear, args.days)
    if args.command == "report":
        try:
            report(db, args.by.split(","), args.days)
        except ValueError as e:
            sys.exit(str(e))


if __name__ == "__main__":
    main()
