"""Your time per Linear project. tracker.py runs this; see "Time" in README.md for the rules.

Each moment goes to one project at most: first what you set by hand, then the time around your
messages to Claude, and what is left of your activity on this Mac stays "Not assigned".
Stores times, app names and project names only: no window titles, websites, keys or message text.
"""
import ctypes
import json
import os
import re
import sqlite3
import subprocess
import time
from bisect import bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path

BREAK = 10 * 60      # a longer gap between two messages is a break
LEAD_IN = 2 * 60     # counted before a message that follows a break, when Mac activity can't tell
READING = 30 * 60    # an agent in front counts for a message at most this far away
AWAY = 3 * 60        # no key or mouse for this long means away, from the last key or mouse on
AGENT_PAUSE = 5 * 60  # Claude's own work: a longer gap between two requests is a pause
SWITCH_MAX = 4 * 3600  # the "working on" switch stops by itself after this
CLAUDE_APPS = {"com.anthropic.claudefordesktop", "com.t3tools.t3code"}
AGENT_APPS = {"com.t3tools.t3code", "com.openai.codex", "ai.opencode.desktop",  # where the other agents run: their own apps, and terminals
              "com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "dev.warp.Warp-Stable", "net.kovidgoyal.kitty",
              "org.alacritty", "com.github.wez.wezterm"}
LOCKED = {"com.apple.loginwindow", "com.apple.ScreenSaver.Engine"}
NONE = {"id": "none", "key": "", "name": "No project"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity (  -- which app was in front; app '' means away
  start REAL PRIMARY KEY, end REAL NOT NULL, app TEXT NOT NULL, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work (  -- set by hand; never overlaps; end is empty while the switch is on
  start REAL PRIMARY KEY, end REAL, id TEXT NOT NULL, key TEXT, name TEXT NOT NULL,
  auto INTEGER NOT NULL DEFAULT 0  -- 1: the switch stopped by itself
);
"""


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    os.chmod(path, 0o600)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


# ---------- your messages ----------

def message(d):
    """(id, time, session) if a Claude Code log entry is a message you sent, else None."""
    if d.get("type") != "user" or any(d.get(k) for k in (
            "isSidechain", "isMeta", "isCompactSummary", "isVisibleInTranscriptOnly")):
        return None
    origin, source = d.get("origin"), d.get("promptSource")
    if origin:
        if origin.get("kind") != "human":
            return None
    elif source in (None, "system") or str(d.get("entrypoint")).startswith("sdk"):
        return None  # older entries and other apps have no origin; "sdk" ones are scripts
    content = (d.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(b.get("type") == "tool_result" for b in content):
            return None
        if all(b.get("type") == "text" for b in content):
            content = "".join(b["text"] for b in content)
    if isinstance(content, str):  # reminders and "Tool loaded." are added by the app
        if re.sub(r"<system-reminder>.*?</system-reminder>", "", content, flags=re.S).strip() in ("", "Tool loaded."):
            return None
    ts = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
    sent = (d.get("sentAtMs") or 0) / 1000  # earlier than the log time if the message had to wait
    return d["uuid"], sent if ts - 86400 < sent < ts else ts, d["sessionId"]


# ---------- activity on this Mac ----------

def look():
    """(app id, app name, seconds since the last key or mouse). Needs no macOS permission."""
    run = lambda *a: subprocess.run(["/usr/bin/lsappinfo"] + list(a), capture_output=True, text=True, timeout=10).stdout
    front = run("front").strip()
    found = dict(re.findall(r'"(\w+)"="([^"]*)"', run("info", "-only", "bundleid", "-only", "name", front))) if front else {}
    idle = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics").CGEventSourceSecondsSinceLastEventType
    idle.restype, idle.argtypes = ctypes.c_double, [ctypes.c_int32, ctypes.c_uint32]
    name = found.get("LSDisplayName", "")
    return found.get("CFBundleIdentifier") or name or "unknown", name or "Unknown app", idle(1, 0xFFFFFFFF)


def record(db, now, app, name, idle, every, running=True):
    """Add one look at the Mac. running: this program was already recording before this look."""
    last = db.execute("SELECT * FROM activity ORDER BY start DESC LIMIT 1").fetchone()
    if last and last["end"] > now:
        return  # the clock was set back; wait until it catches up
    joined = last is not None and now - last["end"] <= 3 * every
    with db:
        if last and not joined and running:  # no looks for a while: the Mac was asleep
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,'','')", (last["end"], now))
            last, joined = db.execute("SELECT * FROM activity ORDER BY start DESC LIMIT 1").fetchone(), True
        if app in LOCKED or idle >= AWAY:
            app = name = ""
            if joined and last["app"]:  # away since the last key or mouse, so take back what was counted after it
                since = min(last["end"], now - idle) if idle >= AWAY else last["end"]
                first = db.execute("SELECT max(end) FROM activity WHERE app='' AND end<=?", (last["end"],)).fetchone()[0]
                since = max(since, first or 0, db.execute("SELECT min(start) FROM activity").fetchone()[0])
                db.execute("DELETE FROM activity WHERE start>=?", (since,))
                db.execute("UPDATE activity SET end=? WHERE end>?", (since, since))
                db.execute("INSERT INTO activity VALUES (?,?,'','')", (since, now))
                return
        if joined and last["app"] == app:
            db.execute("UPDATE activity SET end=? WHERE start=?", (now, last["start"]))
        else:
            db.execute("INSERT OR REPLACE INTO activity VALUES (?,?,?,?)", (last["end"] if joined else now, now, app, name))


# ---------- set by hand ----------

def projects(folder):
    """Linear projects to choose from, as saved for the session question."""
    path = Path(folder) / "projects.json"
    known = json.loads(path.read_text()) if path.exists() else []
    return [{k: p[k] for k in ("id", "key", "name")} for p in known if p.get("status") != "Completed"] + [NONE]


def current(db, now):
    """The running switch, or None. Stops one that has run too long."""
    row = db.execute("SELECT * FROM work WHERE end IS NULL").fetchone()
    if row and now - row["start"] >= SWITCH_MAX:
        with db:
            db.execute("UPDATE work SET end=?, auto=1 WHERE start=?", (row["start"] + SWITCH_MAX, row["start"]))
        return None
    return row


def switch(db, now, project):
    """Start working on a project, or stop with None."""
    row = current(db, now)
    with db:
        if row:
            db.execute("DELETE FROM work WHERE start=? AND start>=?", (row["start"], now - 1))
            db.execute("UPDATE work SET end=? WHERE start=?", (now, row["start"]))
        if project:
            clear(db, now, 9e99)
            db.execute("INSERT INTO work VALUES (?,NULL,?,?,?,0)", (now, project["id"], project["key"], project["name"]))


def clear(db, start, end):
    """Take what was set by hand out of a stretch of time. The caller commits."""
    for r in db.execute("SELECT * FROM work WHERE start<? AND coalesce(end,9e99)>?", (end, start)).fetchall():
        db.execute("DELETE FROM work WHERE start=?", (r["start"],))
        if r["start"] < start:
            db.execute("INSERT INTO work VALUES (?,?,?,?,?,0)", (r["start"], start, r["id"], r["key"], r["name"]))
        if r["end"] is None or r["end"] > end:
            db.execute("INSERT INTO work VALUES (?,?,?,?,?,?)", (end, r["end"], r["id"], r["key"], r["name"], r["auto"]))


def assign(db, spans, project):
    """Give stretches of time to a project, or back to the automatic rules with None."""
    with db:
        for start, end in spans:
            clear(db, start, end)
            if project:
                db.execute("INSERT INTO work VALUES (?,?,?,?,?,0)", (start, end, project["id"], project["key"], project["name"]))


# ---------- working out the timeline ----------
# Spans are (start, end, anything...), sorted and never overlapping within one list.

def subtract(spans, holes):
    out, i = [], 0
    for s in spans:
        a, b = s[0], s[1]
        while i < len(holes) and holes[i][1] <= a:
            i += 1
        j = i
        while j < len(holes) and holes[j][0] < b:
            if holes[j][0] > a:
                out.append((a, holes[j][0]) + s[2:])
            a = max(a, holes[j][1])
            j += 1
        if a < b:
            out.append((a, b) + s[2:])
    return out


def intersect(spans, others):
    out, i = [], 0
    for s in spans:
        while i < len(others) and others[i][1] <= s[0]:
            i += 1
        j = i
        while j < len(others) and others[j][0] < s[1]:
            a, b = max(s[0], others[j][0]), min(s[1], others[j][1])
            if a < b:
                out.append((a, b) + s[2:])
            j += 1
    return out


def remember(db, id, ts, session, born):
    """Keep when you sent a message. A fork repeats messages in a newer log, so the oldest log wins."""
    db.execute("""INSERT INTO messages VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        session=excluded.session, born=excluded.born WHERE excluded.born<born""", (id, ts, session, born))


def around_messages(sent, seen, now, others=()):
    """Time with your agents. sent: (time, session), sorted. seen: activity as (start, end, app, name).
    others: the sessions that aren't Claude Code's, which run in a terminal or in their own app."""
    away = [s for s in seen if not s[2]]
    starts = [s[0] for s in seen]
    busy, elsewhere, lead, reading = [], [], [], []
    before = None
    for t, session in sent:
        i = bisect_right(starts, t) - 1
        block = seen[i] if i >= 0 and t <= seen[i][1] + 60 else None
        here = block is not None and bool(block[2] or t > block[1])  # sent from this Mac while it was watched
        if before and t - before[0] <= BREAK:
            (busy if here else elsewhere).append((before[0], t, session))
        else:
            if before:
                middle = (before[0] + t) / 2
                reading.append((before[0], min(middle, before[0] + READING), before[1]))
                reading.append((max(middle, t - READING), t, session))
            else:
                reading.append((t - READING, t, session))
            if not here:
                lead.append((t - LEAD_IN, t, session))
        before = (t, session)
    if before:
        reading.append((before[0], min(now, before[0] + READING), before[1]))
    # Away time comes out of short gaps, unless the message came from another device.
    spans = sorted(subtract(busy, away) + elsewhere + lead)
    front = lambda apps: [s for s in seen if s[2] in apps]
    looked = intersect([r for r in reading if r[2] not in others], front(CLAUDE_APPS)) + intersect([r for r in reading if r[2] in others], front(AGENT_APPS))
    return sorted(spans + subtract(sorted(looked), spans))


def timeline(usage, db, start, end, now):
    """Spans of (start, end, project id, source, app) for a period given in Unix time."""
    current(db, now)
    early = start - 86400
    who = {r["session"]: r["id"] for r in usage.execute("SELECT session, id FROM linear")}
    others = {s for (s,) in usage.execute("SELECT DISTINCT session FROM usage WHERE tool<>'Claude Code'")}
    sent = [tuple(r) for r in usage.execute("SELECT ts, session FROM messages WHERE ts BETWEEN ? AND ? ORDER BY ts, id",
                                            (early, end + 86400))]
    seen = [tuple(r) for r in db.execute("SELECT start, end, app, name FROM activity WHERE end>=? AND start<=? ORDER BY start",
                                         (early, end + 86400))]
    hand = [(r["start"], r["end"] or now, r["id"], "hand", "") for r in db.execute(
        "SELECT * FROM work WHERE coalesce(end,9e99)>? AND start<? ORDER BY start", (early, end))]
    claude = [(a, b, who.get(s), "claude", "") for a, b, s in around_messages(sent, seen, now, others)]
    claude = subtract(claude, hand)
    mac = [(a, b, None, "mac", name) for a, b, app, name in seen if app]
    mac = subtract(mac, sorted(hand + claude))
    return intersect(sorted(hand + claude + mac, key=lambda s: s[:2]), [(start, end)])


def agents(usage, start, end):
    """How long Claude itself worked, per session. Sessions can overlap, so this can pass 24 hours a day."""
    out, runs = [], {}
    for t, session, project in usage.execute("""SELECT u.ts, u.session, l.id FROM usage u LEFT JOIN linear l USING(session)
            WHERE background=0 AND ts>=? AND ts<? ORDER BY ts""", (start - 86400, end)):
        run = runs.get(session)
        if run and t - run[1] <= AGENT_PAUSE:
            run[1] = t
        else:
            runs[session] = run = [t, t, project]
            out.append(run)
    return [s for r in out for s in intersect([tuple(r)], [(start, end)])]


def together(runs):
    """What ran at the same time. runs: (start, end, project), one per agent, and they may overlap.

    clock: time with at least one agent at work. shared: time with two or more projects at work.
    agent: every agent's time added up. lanes: per project, spans of (start, end, how many of its agents).
    """
    marks = sorted([(b, 0, p) for a, b, p in runs if b > a] + [(a, 1, p) for a, b, p in runs if b > a], key=lambda m: m[:2])
    now, lanes = {}, {}
    out = dict(clock=0, shared=0, agent=0, most_agents=0, most_projects=0, busiest=None)
    best, last = (0, 0), None
    for t, starts, p in marks:
        if now and t > last:
            size, agents_now = t - last, sum(now.values())
            out["clock"] += size
            out["agent"] += size * agents_now
            out["shared"] += size if len(now) > 1 else 0
            if (len(now), agents_now) > best:
                best, out["busiest"] = (len(now), agents_now), last
            out["most_projects"], out["most_agents"] = max(out["most_projects"], len(now)), max(out["most_agents"], agents_now)
            for q, n in now.items():
                lane = lanes.setdefault(q, [])
                if lane and lane[-1][1] == last and lane[-1][2] == n:
                    lane[-1][1] = t
                else:
                    lane.append([last, t, n])
        now[p] = now.get(p, 0) + (1 if starts else -1)
        if not now[p]:
            del now[p]
        last = t
    return dict(out, lanes=lanes)


def side_by_side(usage, db, folder, day):
    """One day of agents, a lane per project, so you can see what ran at the same time."""
    called, out = names(usage, db, folder), together(agents(usage, *period(day, day)))
    lanes = [dict(linear_id=p, linear=called[p][1], seconds=sum((b - a) * n for a, b, n in spans), spans=spans) for p, spans in out["lanes"].items()]
    return dict(out, lanes=sorted(lanes, key=lambda l: (-l["seconds"], l["linear"])))


def midnight(day):
    return datetime.combine(day, datetime.min.time()).timestamp()


def by_day(spans):
    """Cut spans at local midnight, and put the day in front."""
    for s in spans:
        a = s[0]
        while a < s[1]:
            day = datetime.fromtimestamp(a).date()
            b = min(s[1], midnight(day + timedelta(days=1)))
            yield (day.isoformat(), a, b) + s[2:]
            a = b


def period(first, last):
    return midnight(first), midnight(last + timedelta(days=1))


def names(usage, db, folder):
    """Project id -> (key, name), newest names last so they win."""
    out = {None: (None, "Not assigned")}
    for rows in (db.execute("SELECT id, key, name FROM work"), usage.execute("SELECT DISTINCT id, key, name FROM linear"), projects(folder)):
        out.update({r["id"]: (r["key"], r["name"]) for r in rows})
    return out


def summary(usage, db, folder, first, last, now):
    """Seconds per day and project, for you and for Claude, and per app."""
    span, called = period(first, last), names(usage, db, folder)
    days, apps = {}, {}
    row = lambda day, project: days.setdefault((day, project), dict(
        day=day, linear_id=project, linear_key=called[project][0], linear=called[project][1],
        seconds=0, hand=0, claude=0, mac=0, agent=0))
    for day, a, b, project, source, app in by_day(timeline(usage, db, *span, now)):
        r = row(day, project)
        r["seconds"] += b - a
        r[source] += b - a
    for day, a, b, project in by_day(agents(usage, *span)):
        row(day, project)["agent"] += b - a
    seen = [tuple(r) for r in db.execute("SELECT start, end, name FROM activity WHERE app<>'' AND end>? AND start<? ORDER BY start", span)]
    for day, a, b, app in by_day(intersect(seen, [span])):
        apps[day, app] = apps.get((day, app), 0) + b - a
    return {"rows": [days[k] for k in sorted(days, key=lambda k: (k[0], -days[k]["seconds"]))],
            "apps": [dict(day=d, app=n, seconds=s) for (d, n), s in sorted(apps.items(), key=lambda x: (x[0][0], -x[1]))]}


def blocks(usage, db, folder, day, now):
    """One day as a short list: neighbours with the same project become one block."""
    called, out = names(usage, db, folder), []
    for a, b, project, source, app in timeline(usage, db, *period(day, day), now):
        if not (out and out[-1]["linear_id"] == project and a - out[-1]["end"] <= 300):
            out.append(dict(start=a, end=b, seconds=0, linear_id=project, linear=called[project][1], sources=[], apps={}))
        o = out[-1]
        o["end"], o["seconds"] = b, o["seconds"] + b - a
        if source not in o["sources"]:
            o["sources"].append(source)
        if app:
            o["apps"][app] = o["apps"].get(app, 0) + b - a
    for o in out:
        o["apps"] = sorted(o["apps"], key=o["apps"].get, reverse=True)[:3]
    return out


def state(db, folder, now):
    """The switch, the projects to choose from, and how far Mac activity goes."""
    run = current(db, now)
    last = db.execute("SELECT * FROM work ORDER BY start DESC LIMIT 1").fetchone()
    first, until = db.execute("SELECT min(start), max(end) FROM activity").fetchone()
    return {"switch": dict(run) if run else None, "stopped": dict(last) if last and last["auto"] and now - last["end"] < 43200 else None,
            "projects": projects(folder), "mac_since": first, "mac_until": until, "switch_max": SWITCH_MAX}


def change(usage, db, folder, path, body, now):
    """A change asked for by the dashboard. Raises ValueError if it makes no sense."""
    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    known = {p["id"]: p for p in projects(folder)}
    wanted = body.get("project")
    if wanted is not None and not (isinstance(wanted, str) and wanted in known):
        raise ValueError("unknown project")
    if path == "/api/time/switch":
        return switch(db, now, known.get(wanted))
    start, end = body.get("start"), body.get("end")
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (start, end)):
        raise ValueError("start and end must be Unix times")
    if not start < end <= now + 1 or end - start > 86400:
        raise ValueError("the end must be after the start, not in the future, and within 24 hours of it")
    spans = [(start, end)]
    if body.get("counted") and wanted is not None:  # only the parts of a block that count already
        spans = []
        for a, b, *_ in timeline(usage, db, start, end, now):
            if spans and a - spans[-1][1] < 1:
                spans[-1] = (spans[-1][0], b)
            else:
                spans.append((a, b))
    current(db, now)
    assign(db, spans, known.get(wanted))


def report(usage, db, folder, days):
    today = date.today()
    first = today - timedelta(days=(days or 90) - 1)
    total = {}
    for r in summary(usage, db, folder, first, today, time.time())["rows"]:
        t = total.setdefault(r["linear"], [0] * 5)
        for i, k in enumerate(("seconds", "hand", "claude", "mac", "agent")):
            t[i] += r[k] / 3600
    print("%-44s %8s %8s %8s %8s %14s" % ("project", "hours", "by hand", "claude", "mac", "claude working"))
    for name, t in sorted(total.items(), key=lambda x: -x[1][0]) + [("TOTAL", [sum(c) for c in zip(*total.values())] or [0] * 5)]:
        print("%-44s %8.1f %8.1f %8.1f %8.1f %14.1f" % ((name[:44],) + tuple(t)))
