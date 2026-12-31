#!/usr/bin/env python3
"""Your Linear projects and issues, and which sessions worked on which issue. Only ever reads from Linear.

  python3 linear.py key               save a Linear API key in the macOS Keychain (hidden, paste it)
  python3 linear.py key --clipboard   the same, taken from the clipboard
  python3 linear.py key --remove      delete it from this Mac
  python3 linear.py sync              fetch projects and issues now

Make the key at https://linear.app/settings/account/security, with "Read" as its only permission.
Project names, issue titles, states and dates are saved in ~/.claude/linear-project/linear.json, on this Mac only.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import garmin

URL = "https://api.linear.app/graphql"
KEYCHAIN = "personal-tracker-linear"
KEY_PAGE = "https://linear.app/settings/account/security"
FOLDER = Path.home() / ".claude" / "linear-project"
OVERLAP = 600  # seconds: changes this long before the last sync are fetched again
FULL = 86400   # seconds: how often everything is fetched again, which also drops deleted issues
DONE = ("completed", "canceled", "duplicate")

PROJECTS = """query($after:String){projects(first:100,after:$after,includeArchived:true){pageInfo{hasNextPage endCursor}
 nodes{id name description color url priorityLabel health progress startDate targetDate trashed status{name type} lead{name}}}}"""
ISSUES = """query($after:String,$filter:IssueFilter){issues(first:200,after:$after,filter:$filter,includeArchived:true){
 pageInfo{hasNextPage endCursor} nodes{id identifier previousIdentifiers title url priorityLabel dueDate createdAt updatedAt completedAt
 trashed state{name type} project{id} parent{id} projectMilestone{id}}}}"""
MILESTONES = """query($after:String){projectMilestones(first:250,after:$after){pageInfo{hasNextPage endCursor}
 nodes{id name targetDate sortOrder status project{id}}}}"""


class LinearError(Exception):
    pass


# ---------- fetching ----------

def ask(key, query, variables, url=URL):
    if not re.fullmatch(r"[\w.-]+", key or ""):
        raise LinearError("That has characters a Linear key can't have. Copy only the key itself.")
    body = json.dumps({"query": query, "variables": variables})
    quoted = body.replace("\\", "\\\\").replace('"', '\\"')
    # Through stdin, so the key is never in the process list.
    config = 'url = "%s"\nheader = "Authorization: %s"\nheader = "Content-Type: application/json"\ndata-raw = "%s"\n' % (url, key, quoted)
    r = subprocess.run(["/usr/bin/curl", "-q", "-sS", "--max-time", "60", "-w", "\n%{http_code}", "-K", "-"],
                       input=config.encode(), capture_output=True)
    if r.returncode:
        raise LinearError("Can't reach Linear: " + r.stderr.decode("utf-8", "replace").strip()[:200])
    text, _, code = r.stdout.decode("utf-8", "replace").rpartition("\n")
    try:
        answer = json.loads(text)
    except ValueError:
        answer = {}
    if code == "401" or "AUTHENTICATION_ERROR" in text:
        raise LinearError("Linear did not accept the key. Make a new one at " + KEY_PAGE)
    if code != "200" or answer.get("errors") or not answer.get("data"):
        said = (answer.get("errors") or [{}])[0].get("message", "")
        raise LinearError("Linear answered %s. %s" % (code, said[:200]))
    return answer["data"]


def pages(key, query, name, url, **variables):
    after = None
    while True:
        page = ask(key, query, dict(variables, after=after), url)[name]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return
        after = page["pageInfo"]["endCursor"]


def project(p, old):
    return dict(id=p["id"], key=(old or {}).get("key", ""),  # Linear's API leaves out codes like P-ENG-12
                name=p["name"], about=p["description"] or "", color=p["color"], url=p["url"], status=p["status"]["name"],
                type=p["status"]["type"], priority=p["priorityLabel"], health=p["health"], progress=p["progress"],
                start=p["startDate"], target=p["targetDate"], lead=(p["lead"] or {}).get("name"))


def issue(i):
    return dict(id=i["id"], key=i["identifier"], old=i.get("previousIdentifiers") or [], title=i["title"], url=i["url"],
                status=i["state"]["name"], type=i["state"]["type"], priority=i["priorityLabel"], due=i["dueDate"],
                created=i["createdAt"], updated=i["updatedAt"], completed=i["completedAt"],
                project=(i["project"] or {}).get("id"), parent=(i["parent"] or {}).get("id"),
                milestone=(i.get("projectMilestone") or {}).get("id"))


def milestone(m):
    return dict(id=m["id"], name=m["name"], target=m["targetDate"], order=m["sortOrder"], status=m["status"], project=(m["project"] or {}).get("id"))


def sync(folder, key, now, url=URL):
    """Fetch what changed since the last sync, and once a day everything."""
    old = load(folder)
    full = not old["full"] or now - old["full"] >= FULL or "milestones" not in old  # an older copy has no milestones
    known = {p["id"]: p for p in old["projects"]}
    projects = [project(p, known.get(p["id"])) for p in pages(key, PROJECTS, "projects", url) if not p["trashed"]]
    if not projects:
        raise LinearError("Linear returned no projects, so the saved list was kept.")
    milestones = [milestone(m) for m in pages(key, MILESTONES, "projectMilestones", url)]
    since = {} if full else {"updatedAt": {"gte": datetime.utcfromtimestamp(old["synced"] - OVERLAP).isoformat() + "Z"}}
    issues = {} if full else {i["id"]: i for i in old["issues"]}
    for i in pages(key, ISSUES, "issues", url, filter=since):
        issues.pop(i["id"], None) if i["trashed"] else issues.update({i["id"]: issue(i)})
    save(folder, dict(synced=now, full=now if full else old["full"], live=True, projects=projects,
                      milestones=milestones, issues=list(issues.values())))


# ---------- the saved copy ----------

EMPTY = {"synced": None, "full": None, "live": False, "projects": [], "milestones": [], "issues": []}
cache = {}


def load(folder):
    path = Path(folder) / "linear.json"
    try:
        st = path.stat()
    except FileNotFoundError:
        return EMPTY
    stamp = (st.st_mtime_ns, st.st_ino)
    if cache.get(str(path), (None,))[0] != stamp:
        cache[str(path)] = stamp, json.loads(path.read_text())
    return cache[str(path)][1]


def write(path, data):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    tmp.replace(path)


def save(folder, data):
    """Also renews the project list that new sessions choose from, so Linear stays the one place to change it."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    write(folder / "linear.json", data)
    order = {"started": 0, "planned": 1, "backlog": 2}
    listed = sorted(data["projects"], key=lambda p: order.get(p["type"], 3))
    write(folder / "projects.json", [dict(id=p["id"], key=p["key"], name=p["name"],
                                          status="Completed" if p["type"] in ("completed", "canceled") else p["status"]) for p in listed])


# ---------- which session worked on which issue ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS links (  -- issue is Linear's id or number; empty until a new issue's number is known
  id TEXT, issue TEXT, session TEXT NOT NULL, ts REAL NOT NULL, kind TEXT NOT NULL, born REAL NOT NULL,
  PRIMARY KEY (id, issue)
);
CREATE TABLE IF NOT EXISTS titles (session TEXT PRIMARY KEY, title TEXT);
"""
NUMBER = re.compile(r"(?<![\w-])([A-Z][A-Z0-9]{0,6}-\d{1,5})(?![\w-])")
SAID = re.compile(r"^\W*Linear issue: *((?:[A-Z][A-Z0-9]*-\d+(?:, *)?)+)", re.M)
# Linear's own connectors name their tools differently: UpdateIssue, update_issue, linear_update_issue.
CALLS = {"createissue": "created", "saveissue": "updated", "updateissue": "updated", "bulkupdateissue": "updated",
         "postcomment": "commented", "createcomment": "commented", "savecomment": "commented"}
ACTION = re.compile(r"(?:^|linear)(%s)$" % "|".join(CALLS))
MANY = 5  # a message naming more issues than this is a list, not a task


def typed(text):
    """The issue numbers in a message you wrote."""
    named = sorted(set(NUMBER.findall(re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.S))))
    return [(n, "named") for n in named] if len(named) <= MANY else []


def said(text):
    """The issues an agent says it is working on."""
    return [(n, "claude") for group in SAID.findall(text) for n in NUMBER.findall(group)]


def touched(tool, given):
    """What a tool call did to issues, as [(id or number, kind)]. A new issue has no number yet, so it is empty."""
    action = ACTION.search(re.sub(r"[^a-z]", "", tool.split("__")[-1].lower()))
    if not action or not isinstance(given, dict):
        return []
    kind = CALLS[action.group(1)]
    ids = lambda *names: [given[n] for n in names if isinstance(given.get(n), str) and given[n]]
    inner = lambda x: [x["id"]] if isinstance(x, dict) and x.get("id") else []
    if kind == "commented":
        target = given.get("target")
        return [(i, kind) for i in (inner(target) if isinstance(target, dict) and target.get("type") == "Issue" else []) + ids("issueId", "issue_id")]
    if kind == "created" or action.group(1) == "saveissue" and not ids("id"):
        return [("", "created")]
    many = [i for x in given.get("issues") or [] for i in inner(x)]
    return [(i, kind) for i in many or inner(given.get("issue")) or ids("id", "issueId", "issue_id")]


def remember(db, id, ts, session, found, born):
    """Keep links for one message or tool call. born is the age of its log: a fork repeats them in a newer one."""
    for issue, kind in found:
        if kind == "created" and db.execute("SELECT 1 FROM links WHERE id=? AND born<=?", (id, born)).fetchone():
            continue
        db.execute("""INSERT INTO links VALUES (?,?,?,?,?,?) ON CONFLICT(id, issue) DO UPDATE SET
            session=excluded.session, born=excluded.born WHERE excluded.born<born""", (id, issue, session, ts, kind, born))


def answered(db, id, text):
    """A tool's answer. If it was a new issue, now its number is known."""
    if db.execute("SELECT 1 FROM links WHERE id=? AND issue=''", (id,)).fetchone():
        number = re.search(r'"(?:identifier|id)\\?": ?\\?"([A-Z][A-Z0-9]*-\d+)\\?"', text)
        if number:
            db.execute("UPDATE OR REPLACE links SET issue=? WHERE id=? AND issue=''", (number.group(1), id))


def plain(content):
    """The text in a message or a tool's answer, whichever way it is wrapped."""
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text") or "" for b in content or [] if isinstance(b, dict) and isinstance(b.get("text", ""), str))


def scan_line(db, line, sent, born):
    """Remember what one Claude Code log line says about issues, or the session's title."""
    if b'"custom-title"' in line[:80]:
        d = json.loads(line)
        db.execute("INSERT OR REPLACE INTO titles VALUES (?,?)", (d["sessionId"], d["customTitle"]))
    elif sent or b'"assistant"' in line and re.search(rb"issue|comment", line, re.I):
        d = json.loads(line)
        if not sent and d.get("type") != "assistant":
            return
        ts, body = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp(), (d.get("message") or {}).get("content")
        if sent:
            remember(db, d["uuid"], ts, d["sessionId"], typed(plain(body)), born)
        else:
            remember(db, d["uuid"], ts, d["sessionId"], said(plain(body)), born)
            for b in body if isinstance(body, list) else []:
                if b.get("type") == "tool_use" and (b.get("name") or "").startswith("mcp__"):
                    remember(db, b["id"], ts, d["sessionId"], touched(b["name"], b.get("input")), born)
    elif b'"tool_result"' in line and (b"identifier" in line or b'"id' in line):
        for b in (json.loads(line).get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                answered(db, b.get("tool_use_id"), plain(b.get("content")))


def load_hand(db, folder):
    """What you set on the site: one line per change, and the last one for a session and issue wins."""
    path = Path(folder) / "issues.jsonl"
    last = {}
    for line in path.read_text().splitlines() if path.exists() else []:
        r = json.loads(line)
        last[r["session"], r["issue"]] = r
    db.execute("DELETE FROM links WHERE kind IN ('hand','off')")
    db.executemany("INSERT OR REPLACE INTO links VALUES (?,?,?,?,?,0)", [
        ("hand:" + s, i, s, r["ts"], "hand" if r["on"] else "off") for (s, i), r in last.items()])


def link(db, folder, body):
    """Link a session to an issue, or take the link away."""
    session, wanted, on = (body.get(k) for k in ("session", "issue", "on")) if isinstance(body, dict) else (None,) * 3
    if not isinstance(wanted, str) or wanted not in index(folder) or not isinstance(on, bool):
        raise ValueError("unknown issue")
    if not isinstance(session, str) or not db.execute("SELECT 1 FROM usage WHERE session=?", (session,)).fetchone():
        raise ValueError("unknown session")
    fd = os.open(str(Path(folder) / "issues.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(dict(session=session, issue=index(folder)[wanted]["id"], on=on, ts=time.time())) + "\n")
    with db:
        load_hand(db, folder)


def index(folder):
    """Issue by id, number and earlier numbers."""
    out = {}
    for i in load(folder)["issues"]:
        out.update({k: i for k in i["old"]})
    for i in load(folder)["issues"]:
        out.update({i["id"]: i, i["key"]: i})
    return out


def links(db, folder, start=0, end=9e12):
    """{(session, issue id): {kinds, first, last}} between two Unix times. Numbers that aren't an issue, like GPT-6, drop out."""
    known, out, off = index(folder), {}, set()
    for r in db.execute("SELECT * FROM links WHERE issue<>'' ORDER BY ts"):
        i = known.get(r["issue"])
        if not i:
            continue
        k = r["session"], i["id"]
        if r["kind"] == "off":
            off.add(k)
        elif start <= r["ts"] < end:
            o = out.setdefault(k, dict(kinds=[], first=r["ts"], last=r["ts"]))
            o["last"] = r["ts"]
            if r["kind"] not in o["kinds"]:
                o["kinds"].append(r["kind"])
    return {k: v for k, v in out.items() if k not in off}


# ---------- commands ----------

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["key", "sync"])
    p.add_argument("--clipboard", action="store_true")
    p.add_argument("--remove", action="store_true")
    args = p.parse_args()
    try:
        if args.command == "key" and args.remove:
            print("Removed from this Mac. Also delete it at " + KEY_PAGE if garmin.remove_key(KEYCHAIN) else "No key was saved.")
            return
        if args.command == "key":
            key = garmin.clean(garmin.clipboard()) if args.clipboard else garmin.read_hidden("Paste your Linear key, then press Return: ")
            if not re.fullmatch(r"lin_api_\w{20,}", key):  # so nothing else you copied is ever sent
                sys.exit("%s isn't a Linear key: %s. A key starts with lin_api_. Nothing was sent or saved." % (
                    "What you copied" if args.clipboard else "That", "it is empty" if not key else "it has %d characters" % len(key)))
            who = ask(key, "{viewer{name}}", {})["viewer"]["name"]
            garmin.save_key(key, KEYCHAIN)
            print("Works, and saved in the Keychain. Linear knows you as %s." % who)
        key = garmin.load_key(KEYCHAIN)
        if not key:
            sys.exit("No Linear key is saved. Run: python3 linear.py key")
        sync(FOLDER, key, time.time())
        got = load(FOLDER)
        print("%d projects and %d issues." % (len(got["projects"]), len(got["issues"])))
    except (LinearError, garmin.GarminError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
