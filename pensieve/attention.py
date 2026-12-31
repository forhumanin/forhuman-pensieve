"""Which projects need you today, worked out from the issues, milestones and dates in Linear.

Nothing is saved. Each reason has a level:
  late   a date has passed
  soon   a date is close, Linear says the project is at risk, or a started project went quiet
  plan   something is missing that would let you see progress: issues, a milestone or a date
"""
from datetime import date, datetime

SOON = 7    # days before a date
QUIET = 7   # days without any work on a project that was started
LEVELS = ("late", "soon", "plan")
CLOSED = ("completed", "canceled", "duplicate")
SLEEPING = ("completed", "canceled", "paused")  # projects that need nothing


def days_until(day, today):
    return (date.fromisoformat(day[:10]) - today).days


def steps(milestones, issues):
    """A project's milestones in order, each with how many of its issues are done."""
    out = []
    for m in sorted(milestones, key=lambda m: (m["target"] or "9999", m["order"] or 0)):
        own = [i for i in issues if i.get("milestone") == m["id"]]
        done = sum(i["type"] == "completed" for i in own)
        out.append(dict(id=m["id"], name=m["name"], target=m["target"], issues=len(own), done=done,
                        finished=m["status"] == "done" or bool(own) and done == len(own)))
    return out


def reasons(project, issues, milestones, last, today):
    found = []
    add = lambda level, kind, **more: found.append(dict(level=level, kind=kind, **more))
    left = [i for i in issues if i["type"] not in CLOSED]
    ahead = [m for m in milestones if not m["finished"]]

    passed = [m for m in ahead if m["target"] and days_until(m["target"], today) < 0]
    late = sorted((i for i in left if i["due"] and days_until(i["due"], today) < 0), key=lambda i: i["due"])
    if project["target"]:
        n = days_until(project["target"], today)
        if n < 0:
            add("late", "deadline", days=-n)
        elif n <= SOON:
            add("soon", "deadline", days=n)
    if passed:
        add("late", "milestone", days=-days_until(passed[0]["target"], today), name=passed[0]["name"], count=len(passed))
    if late:
        add("late", "issues", days=-days_until(late[0]["due"], today), count=len(late), key=late[0]["key"])

    close = next((m for m in ahead if m["target"] and 0 <= days_until(m["target"], today) <= SOON), None)
    if close:
        add("soon", "milestone", days=days_until(close["target"], today), name=close["name"], count=1)
    if project["health"] in ("atRisk", "offTrack"):
        add("soon", "health", health=project["health"])
    if project["type"] == "started" and last and (today - date.fromtimestamp(last)).days > QUIET:
        add("soon", "quiet", days=(today - date.fromtimestamp(last)).days)

    if not issues:
        add("plan", "no issues")
    elif not left:
        add("plan", "all done")
    if not milestones:
        add("plan", "no milestone")
    elif not ahead and left:
        add("plan", "no next milestone")
    elif ahead and issues and not ahead[0]["issues"]:
        add("plan", "empty milestone", name=ahead[0]["name"])
    if milestones and not project["target"] and not any(m["target"] for m in ahead) and ahead:
        add("plan", "no date")
    return sorted(found, key=lambda r: LEVELS.index(r["level"]))


def rank(p):
    """Late before soon before unplanned. Then what has the most reasons and waits longest, or what you spend the most time on."""
    if p["level"] in ("late", "soon"):
        same = [r for r in p["reasons"] if r["level"] == p["level"]]
        waits = max(r.get("days", 0) for r in same) * (1 if p["level"] == "late" else -1)
        return LEVELS.index(p["level"]), -len(same), not p["started"], -waits, p["name"]
    return 8 if p["level"] else 9, -p["seconds"], -p["agent"], not p["started"], p["name"]


def report(data, effort, today):
    """Every open project with its progress and reasons, the most pressing first."""
    issues, milestones, out = {}, {}, []
    for i in data["issues"]:
        if i["type"] not in ("canceled", "duplicate"):
            issues.setdefault(i["project"], []).append(i)
    for m in data.get("milestones") or []:
        milestones.setdefault(m["project"], []).append(m)
    for p in data["projects"]:
        if p["type"] in SLEEPING:
            continue
        own, put = issues.get(p["id"], []), effort.get(p["id"]) or dict(seconds=0, agent=0, last=0)
        path = steps(milestones.get(p["id"], []), own)
        changed = [datetime.fromisoformat(i["updated"].replace("Z", "+00:00")).timestamp() for i in own if i["updated"]]
        last = max(changed + [put["last"] or 0])
        why = reasons(p, own, path, last, today)
        out.append(dict(id=p["id"], name=p["name"], url=p["url"], status=p["status"], started=p["type"] == "started", target=p["target"],
                        issues=len(own), done=sum(i["type"] == "completed" for i in own), milestones=path,
                        next=next((m for m in path if not m["finished"]), None), seconds=put["seconds"], agent=put["agent"], last=last or None,
                        reasons=why, level=why[0]["level"] if why else None))
    out.sort(key=rank)
    homeless = sum(i["type"] not in CLOSED for i in issues.get(None, []))
    return dict(day=today.isoformat(), projects=out, homeless=homeless, milestones=data.get("milestones") is not None)
