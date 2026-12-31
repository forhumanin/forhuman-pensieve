"""Count the calls your agents make to connectors, such as Linear, Gmail or Firecrawl, and to the web.

Every agent logs its tool calls with their time and session. Only the connector's name, the tool's name and the
time are kept here, never what was sent or what came back.
"""
import json
import re
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (  -- one row per call, however often it was logged
  id TEXT PRIMARY KEY, ts REAL NOT NULL, session TEXT NOT NULL,
  server TEXT NOT NULL, tool TEXT NOT NULL,
  born REAL NOT NULL                -- age of the log it was in: a fork repeats calls in a newer log
);
CREATE INDEX IF NOT EXISTS calls_ts ON calls(ts);
CREATE TABLE IF NOT EXISTS connectors (id TEXT PRIMARY KEY, name TEXT);  -- claude.ai connectors are logged by id
"""
NAMED = re.compile(rb"## ([0-9a-f]{8}-[0-9a-f-]{27})\\+nThis connector is named \\+\"([^\"\\]{1,60})\\+\"")
WEB = {"WebSearch": "Web search", "WebFetch": "Web pages"}  # built into the agents, but they go out to the internet
SPELLED = {"websearch": "WebSearch", "webfetch": "WebFetch"}  # OMP writes web_search, OpenCode websearch
KNOWN = ("Linear", "Firecrawl", "Gmail", "Google Calendar", "Google Drive", "Slack", "Notion", "GitHub")  # as servers are usually named
# Tools of the Claude app and this Mac. They are not services, so they are only counted as "local".
LOCAL = re.compile(r"ccd_\w+|terminal|visualize|easel|mcp-registry|t3-code|scheduled-tasks|computer-use|claude-code-remote"
                   r"|Claude_Browser|claude-in-chrome|Claude_Preview|Claude_Code_\w+")


def split(tool):
    """(service, action) of a tool that goes out of this Mac, or None. Agents write mcp__linear__get_issue or mcp__linear_get_issue."""
    parts = tool.split("__", 2)
    if parts[0] == "mcp" and len(parts) == 2 and "_" in parts[1]:
        parts = ["mcp"] + parts[1].split("_", 1)
    if parts[0] == "mcp" and len(parts) == 3:
        return tuple(parts[1:])
    web = SPELLED.get(tool.lower().replace("_", ""))
    if web:
        return web, web
    for name in KNOWN:  # OpenCode writes linear_get_issue, which only a known service tells apart from its own tools
        start = name.lower().replace(" ", "_") + "_"
        if tool.lower().startswith(start):
            return name, tool[len(start):]
    return None


def remember(db, id, ts, session, tool, born):
    found = split(tool)
    if found:
        db.execute("""INSERT INTO calls VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            session=excluded.session, born=excluded.born WHERE excluded.born<born""", (id, ts, session) + found + (born,))


def scan_line(db, line, born):
    """Remember the calls in one Claude Code log line, and the names of connectors."""
    if b"This connector is named" in line and b'"tool_result"' not in line:
        for id, name in NAMED.findall(line):
            db.execute("INSERT OR REPLACE INTO connectors VALUES (?,?)", (id.decode(), name.decode()))
    if b'"tool_use"' not in line or b'"mcp__' not in line and b'"Web' not in line:
        return
    d = json.loads(line)
    if d.get("type") != "assistant":
        return
    for b in (d.get("message") or {}).get("content") or []:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            ts = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
            remember(db, b["id"], ts, d["sessionId"], b["name"], born)


def service(server, known):
    """The name to show, or None for a tool of the Claude app or this Mac."""
    if LOCAL.fullmatch(server):
        return None
    if server in known or server in WEB:
        return known.get(server) or WEB[server]
    if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27}", server):
        return "Unnamed connector " + server[:4]
    flat = lambda name: re.sub(r"[^a-z]", "", name.lower())
    for name in KNOWN:  # the same service, whichever agent called it
        if flat(name) == flat(server.replace("claude_ai_", "")):
            return name
    return re.sub(r"^claude_ai_", "", server).replace("_", " ").replace("claude-artifacts", "Claude artifacts")


def rows(db, span):
    known = dict(db.execute("SELECT id, name FROM connectors").fetchall())
    names = {s: service(s, known) for (s,) in db.execute("SELECT DISTINCT server FROM calls")}
    for r in db.execute("""SELECT c.server, c.tool, c.session, date(c.ts,'unixepoch','localtime') AS day, count(*) AS n,
            l.id AS project, l.name AS project_name FROM calls c LEFT JOIN linear l USING(session)
            WHERE c.ts>=? AND c.ts<? GROUP BY 1,2,3,4""", span):
        yield names[r["server"]], r


def report(db, only, span):
    """Calls per service and tool, and per session. only: these sessions, or None for all."""
    services, sessions, local = {}, {}, 0
    for name, r in rows(db, span):
        if only is not None and r["session"] not in only:
            continue
        if not name:
            local += r["n"]
            continue
        s = services.setdefault(name, dict(name=name, total=0, tools={}))
        s["total"] += r["n"]
        s["tools"][r["tool"]] = s["tools"].get(r["tool"], 0) + r["n"]
        sessions[r["session"]] = sessions.get(r["session"], 0) + r["n"]
    order = lambda d: sorted(d.items(), key=lambda x: (-x[1], x[0]))
    out = sorted(services.values(), key=lambda s: (-s["total"], s["name"]))
    for s in out:
        s["tools"] = [dict(tool=t, total=n) for t, n in order(s["tools"])]
    return dict(total=sum(s["total"] for s in out), local=local, services=out, sessions=sessions)


def per_day(db, span):
    """{day: (calls, the service called most)}"""
    days = {}
    for name, r in rows(db, span):
        if name:
            d = days.setdefault(r["day"], {})
            d[name] = d.get(name, 0) + r["n"]
    return {day: (sum(d.values()), max(sorted(d), key=d.get)) for day, d in days.items()}


def overview(db, span):
    """Everything for the Connectors page."""
    projects, days = {}, {}
    for name, r in rows(db, span):
        if name:
            p = projects.setdefault(r["project"], dict(id=r["project"], name=r["project_name"] or "Not assigned", total=0))
            p["total"] += r["n"]
            days.setdefault(name, {})
            days[name][r["day"]] = days[name].get(r["day"], 0) + r["n"]
    out = report(db, None, span)
    for s in out["services"]:
        s["days"] = days[s["name"]]
    titles = dict(db.execute("SELECT session, title FROM titles").fetchall())
    top = sorted(out.pop("sessions").items(), key=lambda x: -x[1])[:12]
    first = min(per_day(db, (0, 9e12)), default=None)
    return dict(out, projects=sorted(projects.values(), key=lambda p: -p["total"]), since=first,
                sessions=[dict(session=s, title=titles.get(s), total=n) for s, n in top])
