"""Claude Code: ~/.claude/projects/<folder>/<session>.jsonl"""
import json
import re
from datetime import datetime
from pathlib import Path

import calls
import linear
import worktime
from agents.common import FIELDS, UNREADABLE, UPSERT, age, new_lines

NAME = "Claude Code"
LOGS = ".claude/projects"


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


def scan(db, root, machine):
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
