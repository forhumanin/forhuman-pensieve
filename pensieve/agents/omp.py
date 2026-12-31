"""OMP: ~/.omp/agent/sessions/<folder>/<time>_<session>.jsonl"""
import json
from datetime import datetime
from pathlib import Path

import linear
from agents.common import UNREADABLE, UPSERT, age, agent_said, agent_used, moment, new_lines, tool_answered, you_sent

NAME = "OMP"
LOGS = ".omp/agent/sessions"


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


def scan(db, root, machine):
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
