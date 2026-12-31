"""Codex: ~/.codex/sessions and archived_sessions"""
import json
from datetime import datetime
from pathlib import Path

from agents.common import UNREADABLE, UPSERT, age, agent_said, agent_used, moment, new_lines, tool_answered, you_sent

NAME = "Codex"
LOGS = ".codex"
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


def scan(db, home, machine):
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
                    keep["stamp"] = "uncounted"  # used tokens without a record, see warnings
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


def warnings(db):
    """Older Codex versions logged only running totals, which aren't counted. Say so."""
    n = db.execute("SELECT count(*) FROM files WHERE stamp='uncounted'").fetchone()[0]
    return ["%d Codex sessions are from an older Codex version, and are not counted" % n] if n else []
