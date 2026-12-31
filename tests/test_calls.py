"""Run with: python3 -m unittest test_calls"""
import sys
import json
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import calls
import linear
import tracker
import worktime
from test_linear import DAY, Base, at, stamp

LINEAR, NEW = "aaaaaaaa-2222-3333-4444-555555555555", "11111111-2222-3333-4444-555555555555"


class Calls(Base):
    def call(self, id, name, session="s1", ts=None, **more):
        return json.dumps(dict(type="assistant", uuid="u" + id, sessionId=session, timestamp=stamp(ts or at(10)), cwd="/w", message=dict(
            id="m" + id, model="claude-opus-5", usage=dict(input_tokens=1, output_tokens=1),
            content=[dict(type="tool_use", id=id, name=name, input=dict(secret="private words"))]), **more)) + "\n"

    def names(self, id, name, **more):
        return json.dumps(dict(type="attachment", text='# MCP\n## %s\nThis connector is named "%s", whatever' % (id, name), **more)) + "\n"

    def scan(self, *lines, file="a.jsonl"):
        with open(self.logs / file, "a") as f:
            f.write("".join(lines))
        db = tracker.connect(self.args.db)
        self.addCleanup(db.close)
        self.assertEqual(tracker.scan(db, self.args), [])
        return db

    def all(self, db):
        return calls.report(db, None, (0, 9e12))

    def test_counts_connectors_and_web_but_not_local_tools(self):
        db = self.scan(self.names(LINEAR, "Linear"), self.call("a", "mcp__%s__ListIssues" % LINEAR), self.call("b", "mcp__claude_ai_Linear__list_issues"),
                       self.call("c", "WebSearch"), self.call("d", "mcp__ccd_turn__wrap_up"), self.call("e", "mcp__Claude_Browser__computer"),
                       self.call("f", "Bash"), self.call("g", "mcp__%s__x" % NEW))
        out = self.all(db)
        self.assertEqual({s["name"]: s["total"] for s in out["services"]}, {"Linear": 2, "Web search": 1, "Unnamed connector 1111": 1})
        self.assertEqual((out["total"], out["local"], out["sessions"]), (4, 2, {"s1": 4}))

    def test_a_fork_counts_once_for_the_first_session(self):
        import os, time
        db = self.scan(self.call("a", "WebFetch"), file="b.jsonl")
        time.sleep(.05)
        db = self.scan(self.call("a", "WebFetch", session="fork"), file="a.jsonl")
        self.assertEqual(self.all(db)["sessions"], {"s1": 1})

    def test_name_in_a_tool_result_is_ignored(self):
        db = self.scan(self.names(NEW, "Real"), self.names(NEW, "Fake", message=dict(content=[dict(type="tool_result")])), self.call("a", "mcp__%s__x" % NEW))
        self.assertEqual(self.all(db)["services"][0]["name"], "Real")

    def test_nothing_sent_is_kept(self):
        db = self.scan(self.call("a", "WebSearch"))
        self.assertNotIn("private words", "".join(db.iterdump()))

    def test_older_database_reads_past_logs_again(self):
        db = self.scan(self.call("a", "WebSearch"))
        before = [tuple(r) for r in db.execute("SELECT * FROM usage")]
        db.executescript("DROP TABLE calls")
        db = self.scan()
        self.assertEqual(self.all(db)["total"], 1)
        self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM usage")], before)

    def test_days_projects_and_sessions(self):
        (self.folder / "sessions.jsonl").write_text(json.dumps(dict(session="s1", id="p1", key="P-T-1", name="One")) + "\n")
        db = self.scan(self.call("a", "WebSearch"), self.call("b", "WebSearch"), self.call("c", "WebFetch", ts=at(23, 59)),
                       self.call("d", "WebFetch", session="s2", ts=at(24 - 24) + 86400))
        self.assertEqual(calls.per_day(db, (0, 9e12)), {"2026-12-30": (3, "Web search"), "2026-12-31": (1, "Web pages")})
        o = calls.overview(db, worktime.period(DAY, DAY))
        self.assertEqual((o["total"], o["projects"], o["since"]), (3, [dict(id="p1", name="One", total=3)], "2026-12-30"))
        self.assertEqual(o["services"][0]["days"], {"2026-12-30": 2})
        project = tracker.details(db, self.folder, "l.id=?", ("p1",))
        self.assertEqual((project["calls"]["total"], project["sessions"][0]["calls"]), (3, 3))
        one = tracker.details(db, self.folder, span=worktime.period(DAY, DAY))
        self.assertEqual(one["calls"]["total"], 3)


if __name__ == "__main__":
    unittest.main()
