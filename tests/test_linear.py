"""Run with: python3 -m unittest test_linear"""
import sys
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import garmin
import linear
import tracker
import worktime

DAY = date(2026, 12, 30)


def at(hour, minute=0):
    return datetime(2026, 12, 30, hour, minute).timestamp()


def stamp(ts):
    return datetime.utcfromtimestamp(ts).isoformat() + "Z"


def issue(id, key, project="p1", type="started", **more):
    return dict(dict(id=id, key=key, old=[], title="Title " + key, url="", status="", type=type, priority="", due=None,
                     created="2026-12-01T00:00:00Z", updated="2026-12-01T00:00:00Z", completed=None, project=project, parent=None), **more)


def project(id, key, name):
    return dict(id=id, key=key, name=name, about="", color="#123456", url="", status="Backlog", type="backlog", priority="",
                health=None, progress=0, start=None, target=None, lead=None)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.logs, self.folder = self.dir / "logs", self.dir / "linear"
        self.logs.mkdir()
        self.folder.mkdir()
        linear.save(self.folder, dict(linear.EMPTY, projects=[project("p1", "P-T-1", "One"), project("p2", "P-T-2", "Two")], issues=[
            issue("i1", "T-1"), issue("i2", "T-2"), issue("i3", "T-3", "p2", old=["OLD-3"]),
            issue("i4", "T-4", type="completed", completed=stamp(at(9)), due="2026-12-30")]))
        self.args = tracker.parser().parse_args(["scan", "--linear", str(self.folder), "--claude", str(self.logs), "--home", str(self.dir)] + [
            x for k in ("db", "time-db", "health-db", "config", "opencode", "omp", "codex", "t3") for x in ("--" + k, str(self.dir / k))])
        self.count = 0

    def line(self, **d):
        self.count += 1
        return json.dumps(dict(dict(uuid="u%d" % self.count, sessionId="s1", timestamp=stamp(at(10, self.count)), cwd="/w"), **d)) + "\n"

    def said(self, *blocks, **d):
        content = [dict(type="text", text=b) if isinstance(b, str) else b for b in blocks]
        return self.line(type="assistant", message=dict(id="m%d" % self.count, model="model-a", content=content, usage=dict(
            input_tokens=10, output_tokens=20, cache_read_input_tokens=300, cache_creation_input_tokens=70)), **d)

    def call(self, tool, input, id):
        return dict(type="tool_use", id=id, name="mcp__abc__" + tool, input=input)

    def typed(self, text, **d):
        return self.line(type="user", promptSource="typed", message=dict(role="user", content=text), **d)

    def write(self, name, *lines):
        with open(self.logs / name, "a") as f:
            f.writelines(lines)

    def scan(self):
        db = tracker.connect(self.args.db)
        self.addCleanup(db.close)
        self.assertEqual(tracker.scan(db, self.args), [])
        return db

    def found(self, db=None):
        return {(s, i): v["kinds"] for (s, i), v in linear.links(db or self.scan(), self.folder).items()}


class Links(Base):
    def test_linear_calls(self):
        self.write("s1.jsonl",
                   self.said(self.call("UpdateIssue", {"issue": {"id": "i1"}}, "t1")),
                   self.said(self.call("PostComment", {"target": {"type": "Issue", "id": "i1"}, "body": "x"}, "t2")),
                   self.said(self.call("PostComment", {"target": {"type": "Project", "id": "i2"}, "body": "x"}, "t3")),
                   self.said(self.call("BulkUpdateIssue", {"issues": [{"id": "i2"}, {"id": "T-3"}]}, "t4")),
                   self.said(self.call("ListIssues", {"issue": {"id": "i4"}}, "t5")))
        self.assertEqual(self.found(), {("s1", "i1"): ["updated", "commented"], ("s1", "i2"): ["updated"], ("s1", "i3"): ["updated"]})

    def test_created_issue_gets_its_number_even_in_a_later_scan(self):
        self.write("s1.jsonl", self.said(self.call("CreateIssue", {"title": "New"}, "t1")))
        self.assertEqual(self.found(), {})
        self.write("s1.jsonl", self.line(type="user", message=dict(role="user", content=[dict(
            type="tool_result", tool_use_id="t1", content=json.dumps({"issue": {"id": "i2", "identifier": "T-2"}}))])))
        self.assertEqual(self.found(), {("s1", "i2"): ["created"]})

    def test_what_you_type_and_what_claude_says(self):
        self.write("s1.jsonl", self.typed("work on T-1 with GPT-6, P-T-2 and OLD-3"), self.typed("T-1 T-2 T-3 T-4 A-5 A-6"),
                   self.said("Sure.\nLinear issue: T-4\nGo."), self.said("I read about T-2 in passing."))
        self.assertEqual(self.found(), {("s1", "i1"): ["named"], ("s1", "i3"): ["named"], ("s1", "i4"): ["claude"]})

    def test_a_fork_does_not_take_over_its_parents_links(self):
        first = self.said(self.call("UpdateIssue", {"issue": {"id": "i1"}}, "t1"))
        self.write("s1.jsonl", first)
        os.utime(self.logs / "s1.jsonl")
        time.sleep(0.05)
        self.write("s2.jsonl", first.replace('"s1"', '"s2"'))
        self.assertEqual(self.found(), {("s1", "i1"): ["updated"]})

    def test_set_by_hand(self):
        self.write("s1.jsonl", self.said(self.call("UpdateIssue", {"issue": {"id": "i1"}}, "t1")))
        db = self.scan()
        linear.link(db, self.folder, dict(session="s1", issue="T-2", on=True))
        linear.link(db, self.folder, dict(session="s1", issue="i1", on=False))
        self.assertEqual(self.found(db), {("s1", "i2"): ["hand"]})
        self.assertEqual(self.found(), {("s1", "i2"): ["hand"]})  # still so after a scan
        linear.link(db, self.folder, dict(session="s1", issue="i1", on=True))
        self.assertEqual(set(self.found(db)["s1", "i1"]), {"hand", "updated"})
        for bad in (dict(session="s1", issue="nope", on=True), dict(session="nope", issue="i1", on=True), dict(session="s1", issue="i1", on=1), [], {}):
            with self.assertRaises(ValueError):
                linear.link(db, self.folder, bad)


class Reports(Base):
    def setUp(self):
        super().setUp()
        self.write("s1.jsonl", json.dumps(dict(type="custom-title", customTitle="My title", sessionId="s1")) + "\n",
                   self.typed("start T-1"), self.said(self.call("UpdateIssue", {"issue": {"id": "i1"}}, "t1")), self.said("more"))
        self.write("s2.jsonl", self.said("other", sessionId="s2"), self.said(self.call("UpdateIssue", {"issue": {"id": "i3"}}, "t9"), sessionId="s2"))
        (self.folder / "sessions.jsonl").write_text(json.dumps(dict(session="s1", id="p1", key="P-T-1", name="One")) + "\n")
        self.usage, self.time, self.health = self.scan(), worktime.connect(self.args.time_db), garmin.connect(self.args.health_db)
        self.addCleanup(self.time.close)
        self.addCleanup(self.health.close)

    def test_day(self):
        d = tracker.day_report(self.usage, self.time, self.health, self.folder, DAY, at(23))
        self.assertEqual(d["tokens"]["total"], 1600)
        self.assertEqual([d["tokens"][k] for k in tracker.FIELDS], [40, 80, 1200, 280])
        self.assertEqual({p["name"]: p["total"] for p in d["projects"]}, {"One": 800, "Not assigned": 800})
        self.assertEqual([(h["hour"], h["total"]) for h in d["hours"]], [(10, 1600)])
        s = {x["session"]: x for x in d["sessions"]}
        self.assertEqual((s["s1"]["title"], s["s1"]["messages"], [i["key"] for i in s["s1"]["issues"]]), ("My title", 1, ["T-1"]))
        self.assertEqual(s["s2"]["suggest"], "p2")
        self.assertEqual({i["key"]: i["total"] for i in d["issues"]}, {"T-1": 800, "T-3": 800})
        self.assertEqual([i["key"] for i in d["completed"]], ["T-4"])
        self.assertEqual([i["key"] for i in d["due"]], ["T-4"])
        self.assertGreater(sum(r["seconds"] for r in d["time"]["rows"]), 0)
        empty = tracker.day_report(self.usage, self.time, self.health, self.folder, date(2026, 12, 1), at(23))
        self.assertEqual((empty["tokens"]["total"], empty["sessions"], empty["issues"]), (0, [], []))

    def test_issues_only_updated_in_a_big_clean_up_are_marked(self):
        def on(key, *sessions):
            return dict(key=key, sessions=[dict(session=s, kinds=k) for s, k in sessions])
        many = [on("M-%d" % n, ("tidy", ["updated"])) for n in range(tracker.BULK + 1)]
        few = [on("F-%d" % n, ("work", ["updated"])) for n in range(tracker.BULK)]
        both, said = on("B-1", ("tidy", ["updated"]), ("work2", ["updated"])), on("S-1", ("tidy", ["updated", "commented"]))
        self.assertEqual({i["key"] for i in tracker.mark_bulk(many + few + [both, said]) if i["bulk"]}, {i["key"] for i in many})

    def test_over_http(self):
        self.args.port, self.args.every, self.args.garmin_every, self.args.linear_every, self.args.activity_every = 0, 60, 0, 0, 0
        server = tracker.make_server(self.args)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % server.server_port

        def ask(path, body=None, **headers):
            data = None if body is None else json.dumps(body).encode()
            request = urllib.request.Request(base + path, data, dict({"Content-Type": "application/json", "Origin": base}, **headers))
            try:
                with urllib.request.urlopen(request) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        self.assertEqual(ask("/api/day?date=2026-12-30")[1]["tokens"]["total"], 1600)
        self.assertEqual(len(ask("/api/calendar?from=2026-12-30&to=2026-12-30")[1]["days"]), 1)
        self.assertEqual(ask("/api/project?id=p1&from=2026-12-30&to=2026-12-30")[1]["tokens"]["total"], 800)
        self.assertEqual(len(ask("/api/linear")[1]["issues"]), 4)
        for bad in ("/api/day?date=x", "/api/issue?id=x", "/api/project", "/api/session?id=x"):
            self.assertEqual(ask(bad)[0], 400)
        self.assertEqual(ask("/api/issue", dict(session="s2", issue="T-2", on=True))[0], 200)
        self.assertEqual([s["session"] for s in ask("/api/issue?id=T-2")[1]["sessions"]], ["s2"])
        self.assertEqual(ask("/api/issue", dict(session="s2", issue="T-2", on=True), Origin="http://evil.test")[0], 403)
        self.assertEqual(ask("/api/sync", {}, Origin="http://evil.test")[0], 403)
        self.write("s1.jsonl", self.said("later"))
        self.assertEqual(ask("/api/sync", {})[0], 200)
        for _ in range(50):
            if not ask("/api/health")[1]["busy"]:
                break
            time.sleep(0.05)
        self.assertEqual(ask("/api/session?id=s1")[1]["session"]["total"], 1200)

    def test_project_issue_session_and_calendar(self):
        p = tracker.project_report(self.usage, self.time, self.folder, "p1", DAY, DAY, at(23))
        self.assertEqual((p["tokens"]["total"], [s["session"] for s in p["sessions"]]), (800, ["s1"]))
        self.assertEqual({i["key"]: len(i["sessions"]) for i in p["issues"]}, {"T-1": 1, "T-2": 0, "T-4": 0})
        i = tracker.issue_report(self.usage, self.folder, "OLD-3")
        self.assertEqual((i["issue"]["key"], i["project"]["name"], [(s["session"], s["how"]["kinds"]) for s in i["sessions"]]),
                         ("T-3", "Two", [("s2", ["updated"])]))
        self.assertEqual(tracker.issue_report(self.usage, self.folder, "T-2")["sessions"], [])
        s = tracker.session_report(self.usage, self.time, self.folder, "s1", at(23))
        self.assertEqual((s["session"]["title"], s["session"]["path"], len(s["messages"])), ("My title", "/w", 1))
        c = tracker.calendar(self.usage, self.time, self.health, self.folder, DAY, DAY, at(23))
        self.assertEqual([(d["day"], d["total"], d["sessions"], d["completed"], d["top"]) for d in c], [("2026-12-30", 1600, 2, 1, "p1")])
        for f in (lambda: tracker.issue_report(self.usage, self.folder, "x"), lambda: tracker.session_report(self.usage, self.time, self.folder, "x", 0),
                  lambda: tracker.project_report(self.usage, self.time, self.folder, "x", DAY, DAY, 0)):
            self.assertRaises(ValueError, f)


class Fake(BaseHTTPRequestHandler):
    """Linear's API, two issues per page."""
    issues, asked, broken = [], [], False

    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        v, code = q["variables"], 200
        Fake.asked.append((self.headers["Authorization"], v))
        node = lambda i: dict(id=i, identifier="T-" + i, previousIdentifiers=[], title='Tricky "quotes" \\ and\nlines é', url="u", priorityLabel="High", dueDate=None,
                              createdAt="2026-12-01T00:00:00Z", updatedAt="2026-12-01T00:00:00Z", completedAt=None, trashed=i == "gone" or None,
                              state=dict(name="Todo", type="unstarted"), project=dict(id="p1"), parent=None, projectMilestone=dict(id="m1"))
        if self.headers["Authorization"] != "lin_good":
            code, out = 401, dict(errors=[dict(message="no")])
        elif "viewer" in q["query"]:
            out = dict(data=dict(viewer=dict(name="Me")))
        elif "projectMilestones(" in q["query"]:
            out = dict(data=dict(projectMilestones=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=[
                dict(id="m1", name="First", targetDate="2027-01-10", sortOrder=1.5, status="next", project=dict(id="p1"))])))
        elif "projects(" in q["query"]:
            out = dict(data=dict(projects=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=[] if Fake.broken else [dict(
                id=i, name=n, description=None, color="#fff", url="u", priorityLabel="", health=None, progress=0.5, startDate=None, targetDate=None,
                trashed=None, status=dict(name="Backlog", type="backlog"), lead=None) for i, n in (("p1", "Renamed"), ("p9", "Fresh"))])))
        else:
            a = int(v["after"] or 0)
            out = dict(data=dict(issues=dict(pageInfo=dict(hasNextPage=a + 2 < len(Fake.issues), endCursor=str(a + 2)), nodes=[node(i) for i in Fake.issues[a:a + 2]])))
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Sync(Base):
    def setUp(self):
        super().setUp()
        server = HTTPServer(("127.0.0.1", 0), Fake)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/" % server.server_port
        Fake.issues, Fake.asked, Fake.broken = ["1", "2", "3"], [], False

    def keys(self):
        return sorted(i["id"] for i in linear.load(self.folder)["issues"])

    def test_first_everything_then_only_changes(self):
        now = time.time()
        linear.sync(self.folder, "lin_good", now, self.url)
        self.assertEqual(self.keys(), ["1", "2", "3"])  # what was saved before is replaced
        self.assertEqual(linear.load(self.folder)["issues"][0]["title"], 'Tricky "quotes" \\ and\nlines é')
        listed = {p["id"]: p for p in json.loads((self.folder / "projects.json").read_text())}
        self.assertEqual((listed["p1"]["key"], listed["p1"]["name"], listed["p9"]["key"]), ("P-T-1", "Renamed", ""))
        self.assertEqual(linear.load(self.folder)["milestones"], [dict(id="m1", name="First", target="2027-01-10", order=1.5, status="next", project="p1")])
        self.assertEqual(linear.load(self.folder)["issues"][0]["milestone"], "m1")
        Fake.issues, Fake.asked = ["4", "gone", "2"], []
        linear.sync(self.folder, "lin_good", now + 60, self.url)
        self.assertEqual(self.keys(), ["1", "2", "3", "4"])
        self.assertIn("updatedAt", Fake.asked[-1][1]["filter"])
        Fake.issues = ["1"]
        linear.sync(self.folder, "lin_good", now + 90000, self.url)
        self.assertEqual(self.keys(), ["1"])  # once a day everything, so deleted issues go

    def test_a_copy_without_milestones_is_fetched_whole(self):
        now = time.time()
        linear.sync(self.folder, "lin_good", now, self.url)
        saved = {k: v for k, v in linear.load(self.folder).items() if k != "milestones"}
        linear.save(self.folder, saved)
        Fake.asked = []
        linear.sync(self.folder, "lin_good", now + 60, self.url)
        self.assertEqual(Fake.asked[-1][1]["filter"], {})
        self.assertEqual(len(linear.load(self.folder)["milestones"]), 1)

    def test_problems_keep_the_saved_copy(self):
        before = linear.load(self.folder)
        for key, broken, said in (("lin_bad", False, "did not accept"), ("lin_good", True, "no projects"), ('x"y', False, "characters")):
            Fake.broken = broken
            with self.assertRaisesRegex(linear.LinearError, said):
                linear.sync(self.folder, key, 1e9, self.url)
        with self.assertRaisesRegex(linear.LinearError, "Can't reach"):
            linear.sync(self.folder, "lin_good", 1e9, "http://127.0.0.1:9/")
        self.assertEqual(linear.load(self.folder), before)

    def test_only_a_key_is_sent(self):
        for copied, said in ((b"123456", "6 characters"), (b"", "empty"), (b"lin_api_short", "13 characters")):
            with mock.patch("sys.argv", ["linear.py", "key", "--clipboard"]), mock.patch("garmin.clipboard", return_value=copied), \
                    mock.patch("linear.ask") as ask, mock.patch("garmin.save_key") as save, self.assertRaisesRegex(SystemExit, said):
                linear.main()
            ask.assert_not_called()
            save.assert_not_called()

    def test_private_files(self):
        self.assertEqual(os.stat(self.folder / "linear.json").st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
