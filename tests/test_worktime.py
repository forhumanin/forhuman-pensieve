"""Run with: python3 -m unittest discover tests. Uses throwaway databases and never looks at the real Mac."""
import sys
import http.client
import json
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import tracker as t
import worktime as w

CLAUDE = "com.anthropic.claudefordesktop"
T0 = datetime(2026, 12, 29, 10, 0).timestamp()
MIN = 60


def entry(uid, ts, session="a", text="hello", **more):
    d = dict(type="user", uuid=uid, sessionId=session, entrypoint="claude-desktop", promptSource="sdk", origin={"kind": "human"},
             timestamp=datetime.utcfromtimestamp(ts).isoformat() + "Z", message={"role": "user", "content": text})
    d.update(more)
    return d


class Time(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logs, self.linear = self.root / "logs", self.root / "linear"
        self.logs.mkdir()
        self.linear.mkdir()
        (self.linear / "projects.json").write_text(json.dumps([
            dict(id="ua", key="P-1", name="Alpha", status="Open"), dict(id="ub", key="P-2", name="Beta", status="Open"),
            dict(id="uc", key="P-3", name="Closed", status="Completed")]))
        (self.linear / "sessions.jsonl").write_text("".join(
            json.dumps(dict(session=s, id=i, key="", name=n)) + "\n" for s, i, n in (("a", "ua", "Alpha"), ("b", "ub", "Beta"))))
        self.args = t.parser().parse_args([
            "serve", "--db", str(self.root / "u.db"), "--time-db", str(self.root / "t.db"), "--config", str(self.root / "p.json"),
            "--claude", str(self.logs), "--opencode", str(self.root / "none.db"), "--codex", str(self.root), "--omp", str(self.root / "omp"), "--t3", str(self.root / "t3.db"), "--linear", str(self.linear), "--home", str(self.root),
            "--health-db", str(self.root / "h.db"), "--port", "0", "--garmin-every", "0", "--activity-every", "0"])
        self.usage, self.db = t.connect(self.args.db), w.connect(self.args.time_db)
        self.addCleanup(self.usage.close)
        self.addCleanup(self.db.close)

    def send(self, *messages):
        (self.logs / "a.jsonl").write_text("".join(json.dumps(entry(str(i), ts, s)) + "\n" for i, (ts, s) in enumerate(messages)))
        t.scan(self.usage, self.args)

    def seen(self, *rows):
        with self.db:
            for a, b, app in rows:
                self.db.execute("INSERT INTO activity VALUES (?,?,?,?)", (T0 + a * MIN, T0 + b * MIN, app, app and app.split(".")[-1]))

    def line(self, now=T0 + 600 * MIN):
        """The day as (from, to, project, source) in minutes after T0."""
        spans = w.timeline(self.usage, self.db, T0 - 600 * MIN, T0 + 600 * MIN, now)
        for x, y in zip(spans, spans[1:]):
            self.assertLessEqual(x[1], y[0], "overlap")
        return [(round((a - T0) / MIN, 2), round((b - T0) / MIN, 2), p, s) for a, b, p, s, _ in spans]

    def test_work_that_overlaps(self):
        # Alpha has two agents from 10 to 20; Beta runs 15 to 40; nothing from 40 to 50; Alpha again to 60.
        got = w.together([(0, 20, "ua"), (10, 20, "ua"), (15, 40, "ub"), (50, 60, "ua"), (70, 70, "ub")])
        self.assertEqual((got["agent"], got["clock"], got["shared"]), (20 + 10 + 25 + 10, 50, 5))
        self.assertEqual((got["most_agents"], got["most_projects"], got["busiest"]), (3, 2, 15))
        self.assertEqual(got["lanes"], {"ua": [[0, 10, 1], [10, 20, 2], [50, 60, 1]], "ub": [[15, 40, 1]]})
        for lanes in got["lanes"].values():
            for x, y in zip(lanes, lanes[1:]):
                self.assertLessEqual(x[1], y[0], "overlap")

    def test_one_agent_after_another_is_not_parallel(self):
        got = w.together([(0, 10, "ua"), (10, 20, "ub")])
        self.assertEqual((got["agent"], got["clock"], got["shared"], got["most_agents"], got["most_projects"]), (20, 20, 0, 1, 1))
        self.assertEqual(w.together([])["clock"], 0)

    def test_two_projects_all_day_fit_in_one_day(self):
        day = 86400
        got = w.together([(0, 20 * 3600, "ua"), (4 * 3600, day, "ub")])
        self.assertEqual((got["agent"] / 3600, got["clock"] / 3600, got["shared"] / 3600), (40, 24, 16))

    def test_agents_side_by_side_on_one_day(self):
        with self.usage:
            for i, (m, s) in enumerate([(m, "a") for m in range(0, 31, 3)] + [(m, "b") for m in range(15, 46, 3)] + [(m, "x") for m in range(0, 4, 3)]):
                self.usage.execute("INSERT INTO usage (id, tool, machine, session, model, ts, folder, input, output, cache_read, cache_write, origin)"
                                   " VALUES (?,'Claude Code','m',?,'m',?,'/f',1,2,3,4,'')", ("x%d" % i, s, T0 + m * MIN))
        self.send()  # reads which session belongs to which project
        day = datetime.fromtimestamp(T0).date()
        got = w.side_by_side(self.usage, self.db, self.linear, day)
        self.assertEqual([(l["linear"], round(l["seconds"] / MIN)) for l in got["lanes"]], [("Alpha", 30), ("Beta", 30), ("Not assigned", 3)])
        self.assertEqual((round(got["agent"] / MIN), round(got["clock"] / MIN), round(got["shared"] / MIN)), (63, 45, 18))
        self.assertAlmostEqual(got["agent"], sum(r["agent"] for r in w.summary(self.usage, self.db, self.linear, day, day, T0 + 600 * MIN)["rows"]))
        self.assertEqual(w.side_by_side(self.usage, self.db, self.linear, day + timedelta(days=1))["lanes"], [])

    def test_which_entries_are_your_messages(self):
        yes = [entry("1", T0), entry("2", T0, text="<system-reminder>x</system-reminder>\nhi"), entry("3", T0, origin=None),
               entry("4", T0, text=[{"type": "text", "text": "hi"}]), entry("5", T0, text=[{"type": "image"}])]
        no = [entry("1", T0, text="Tool loaded."), entry("1", T0, text="<system-reminder>x</system-reminder>"), entry("1", T0, isMeta=True),
              entry("1", T0, isSidechain=True), entry("1", T0, origin={"kind": "task-notification"}), entry("1", T0, isCompactSummary=True),
              entry("1", T0, origin=None, promptSource=None), entry("1", T0, origin=None, entrypoint="sdk-cli"),
              entry("1", T0, text=[{"type": "tool_result", "content": "x"}]), dict(type="assistant")]
        self.assertEqual([w.message(d) is not None for d in yes + no], [True] * len(yes) + [False] * len(no))
        self.assertEqual(w.message(entry("1", T0, sentAtMs=(T0 - 30) * 1000))[1], T0 - 30)  # it waited in the queue

    def test_a_forked_message_counts_once_for_the_original(self):
        for first in ("a", "z"):  # whichever name is read first
            with self.subTest(first=first):
                (self.logs / (first + ".jsonl")).write_text(json.dumps(entry("m" + first, T0, "a")) + "\n")
                t.time.sleep(0.02)
                (self.logs / "k.jsonl").write_text(json.dumps(entry("m" + first, T0, "b")) + "\n")
                t.scan(self.usage, self.args)
                self.assertEqual([tuple(r) for r in self.usage.execute("SELECT session FROM messages WHERE id=?", ("m" + first,))], [("a",)])
                (self.logs / "k.jsonl").unlink()

    def test_no_message_text_is_stored(self):
        (self.logs / "a.jsonl").write_text(json.dumps(entry("1", T0, text="VERY-SECRET")) + "\n")
        t.scan(self.usage, self.args)
        self.assertEqual(self.usage.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        self.assertFalse(any("SECRET" in line for line in self.usage.iterdump()))

    def test_upgrade_finds_old_messages_and_keeps_token_counts(self):
        self.send((T0, "a"))
        self.usage.executescript("DROP TABLE messages; INSERT INTO usage VALUES ('x','T','m','gone','m',1,'/w',0,1,2,3,4,'',0);")
        db = t.connect(self.args.db)
        self.addCleanup(db.close)
        t.scan(db, self.args)
        self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT output FROM usage WHERE id='x'").fetchone()[0], 2)

    def test_messages_only(self):
        self.send((T0, "a"), (T0 + 8 * MIN, "b"), (T0 + 60 * MIN, "a"))
        self.assertEqual(self.line(), [(-2, 0, "ua", "claude"), (0, 8, "ub", "claude"), (58, 60, "ua", "claude")])

    def test_activity_makes_claude_time_exact(self):
        self.seen((-1, 0, CLAUDE), (0, 2, "x.Mail"), (2, 7, ""), (7, 9, CLAUDE), (9, 20, "x.Chrome"), (20, 25, CLAUDE), (25, 40, "x.Chrome"),
                  (40, 100, CLAUDE))
        self.send((T0, "a"), (T0 + 8 * MIN, "b"))
        self.assertEqual(self.line(), [
            (-1, 0, "ua", "claude"), (0, 2, "ub", "claude"), (7, 8, "ub", "claude"),  # 2-7 away
            (8, 9, "ub", "claude"), (9, 20, None, "mac"), (20, 25, "ub", "claude"), (25, 40, None, "mac"),
            (40, 100, None, "mac")])  # more than 30 minutes after the last message

    def test_after_a_break_time_goes_to_the_nearest_message(self):
        self.seen((0, 40, CLAUDE))
        self.send((T0, "a"), (T0 + 40 * MIN, "b"))
        self.assertEqual(self.line(), [(0, 20, "ua", "claude"), (20, 40, "ub", "claude")])

    def test_message_from_another_device_while_away(self):
        self.seen((0, 1, CLAUDE), (1, 60, ""))
        self.send((T0 + 1, "a"), (T0 + 6 * MIN, "a"), (T0 + 30 * MIN, "b"))
        self.assertEqual(self.line()[1:], [(0.02, 6, "ua", "claude"), (28, 30, "ub", "claude")])

    def test_switch_wins_and_ends(self):
        self.seen((0, 60, "x.Zoom"))
        self.send((T0 + 20 * MIN, "a"), (T0 + 25 * MIN, "a"))
        beta = w.projects(self.linear)[1]
        w.switch(self.db, T0 + 10 * MIN, beta)
        self.assertEqual(self.line(T0 + 15 * MIN)[1], (10, 15, "ub", "hand"))
        w.switch(self.db, T0 + 22 * MIN, None)
        self.assertEqual(self.line(), [(0, 10, None, "mac"), (10, 22, "ub", "hand"), (22, 25, "ua", "claude"), (25, 60, None, "mac")])

    def test_forgotten_switch_stops_by_itself(self):
        w.switch(self.db, T0, w.NONE)
        self.assertIsNotNone(w.current(self.db, T0 + w.SWITCH_MAX - 1))
        self.assertIsNone(w.current(self.db, T0 + 9 * 3600))
        self.assertEqual(self.line(), [(0, 240, "none", "hand")])
        self.assertEqual(w.state(self.db, self.linear, T0 + 9 * 3600)["stopped"]["name"], "No project")

    def test_changing_the_switch(self):
        a, b = w.projects(self.linear)[:2]
        w.switch(self.db, T0, a)
        w.switch(self.db, T0 + 5 * MIN, b)
        w.switch(self.db, T0 + 5 * MIN, a)  # changed at once: nothing left of b
        w.switch(self.db, T0 + 9 * MIN, None)
        w.switch(self.db, T0 + 9 * MIN, None)
        self.assertEqual(self.line(), [(0, 5, "ua", "hand"), (5, 9, "ua", "hand")])

    def test_corrections_replace_each_other(self):
        do = lambda a, b, project, now=600, **more: w.change(self.usage, self.db, self.linear, "/api/time/assign", dict(
            start=T0 + a * MIN, end=T0 + b * MIN, project=project, **more), T0 + now * MIN)
        do(0, 60, "ua")
        do(20, 30, "ub")
        do(50, 55, None)
        self.assertEqual(self.line(), [(0, 20, "ua", "hand"), (20, 30, "ub", "hand"), (30, 50, "ua", "hand"), (55, 60, "ua", "hand")])
        w.switch(self.db, T0 + 100 * MIN, w.NONE)
        do(90, 110, "ub", now=120)  # reaches into the running switch, which keeps running
        self.assertEqual(self.line(T0 + 130 * MIN)[-2:], [(90, 110, "ub", "hand"), (110, 130, "none", "hand")])
        self.assertIsNotNone(w.current(self.db, T0 + 130 * MIN))

    def test_giving_a_block_away_leaves_the_away_time_out(self):
        self.seen((0, 10, "x.Mail"), (10, 13, ""), (13, 20, "x.Chrome"))
        w.change(self.usage, self.db, self.linear, "/api/time/assign", dict(start=T0, end=T0 + 20 * MIN, project="ua", counted=True), T0 + 60 * MIN)
        self.assertEqual(self.line(), [(0, 10, "ua", "hand"), (13, 20, "ua", "hand")])
        blocks = w.blocks(self.usage, self.db, self.linear, date(2026, 12, 29), T0 + 60 * MIN)
        self.assertEqual([(b["linear"], b["seconds"]) for b in blocks], [("Alpha", 17 * MIN)])

    def test_bad_changes_are_refused(self):
        ok = dict(start=T0, end=T0 + 60, project="ua")
        for bad in (dict(ok, project="nope"), dict(ok, project="uc"), dict(ok, end=T0), dict(ok, end=T0 + 9e5), dict(ok, start="x"),
                    dict(ok, end=None), dict(ok, start=float("nan")), dict(ok, project=["ua"]), [], None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                w.change(self.usage, self.db, self.linear, "/api/time/assign", bad, T0 + 3600)
        self.assertEqual(self.line(), [])

    def looks(self, *rows):
        """rows: (second, app, idle seconds). A look every 10 seconds, starting fresh."""
        for i, (s, app, idle) in enumerate(rows):
            w.record(self.db, T0 + s, app, app, idle, 10, running=i > 0)
        return [(r["start"] - T0, r["end"] - T0, r["app"]) for r in self.db.execute("SELECT * FROM activity ORDER BY start")]

    def test_recording_apps(self):
        rows = [(s, "A" if s < 50 else "B", 1) for s in range(0, 101, 10)]
        self.assertEqual(self.looks(*rows), [(0, 40, "A"), (40, 100, "B")])

    def test_away_starts_at_the_last_key_or_mouse(self):
        rows = [(s, "A" if s < 60 else "B", 0 if s <= 40 else s - 40) for s in range(0, 301, 10)] + [(310, "B", 2)]
        self.assertEqual(self.looks(*rows), [(0, 40, "A"), (40, 300, ""), (300, 310, "B")])

    def test_sleep_and_lock_are_away(self):
        self.assertEqual(self.looks((0, "A", 0), (10, "A", 0), (900, "A", 0), (910, "A", 0), (920, "com.apple.loginwindow", 0), (930, "A", 0)),
                         [(0, 10, "A"), (10, 900, ""), (900, 910, "A"), (910, 920, ""), (920, 930, "A")])

    def test_time_when_the_tracker_was_off_is_unknown_not_away(self):
        self.looks((0, "A", 0), (10, "A", 0))
        self.assertEqual(self.looks((500, "A", 0), (510, "A", 0)), [(0, 10, "A"), (500, 510, "A")])

    def test_days_are_cut_at_midnight(self):
        late = datetime(2026, 12, 29, 23, 50).timestamp()
        w.assign(self.db, [(late, late + 1800)], w.projects(self.linear)[0])
        rows = w.summary(self.usage, self.db, self.linear, date(2026, 12, 29), date(2026, 12, 30), late + 3600)["rows"]
        self.assertEqual([(r["day"], r["seconds"]) for r in rows], [("2026-12-29", 600), ("2026-12-30", 1200)])

    def test_claude_working_time(self):
        def reply(i, ts, session):
            return json.dumps(dict(type="assistant", timestamp=datetime.utcfromtimestamp(ts).isoformat() + "Z", cwd="/w", sessionId=session,
                                   message=dict(id=str(i), model="m", usage=dict(input_tokens=1, output_tokens=1)))) + "\n"
        times = [(0, "a"), (4, "a"), (8, "a"), (20, "a"), (22, "a"), (1, "b"), (3, "b")]
        (self.logs / "x.jsonl").write_text("".join(reply(i, T0 + m * MIN, s) for i, (m, s) in enumerate(times)))
        t.scan(self.usage, self.args)
        rows = w.summary(self.usage, self.db, self.linear, date(2026, 12, 29), date(2026, 12, 29), T0 + 3600)["rows"]
        self.assertEqual({r["linear"]: (r["agent"] / MIN, r["seconds"]) for r in rows}, {"Alpha": (10, 0), "Beta": (2, 0)})

    def test_server(self):
        server = t.make_server(self.args)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        good = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % port}

        def ask(path, body=None, headers=good):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET" if body is None else "POST", path, body if body is None else json.dumps(body), headers)
            r = c.getresponse()
            out = r.status, json.loads(r.read())
            c.close()
            return out
        self.assertEqual(ask("/api/time/switch", {"project": "ua"})[1]["switch"]["name"], "Alpha")
        for bad in (dict(good, Origin="http://evil.example"), dict(good, Origin="null"), {"Content-Type": "text/plain"}, {},
                    dict(good, Host="evil.example")):
            with self.subTest(bad=bad):
                self.assertEqual(ask("/api/time/switch", {"project": None}, bad)[0], 403)
        self.assertEqual(ask("/api/time/switch", {"project": "nope"})[0], 400)
        self.assertEqual(ask("/api/usage", {})[0], 404)
        self.assertEqual(ask("/api/time/switch", {"project": "x" * 20000})[0], 404)
        status, now = ask("/api/time?from=" + (date.today() - timedelta(days=1)).isoformat())
        self.assertEqual((status, now["switch"]["id"], [p["name"] for p in now["projects"]]), (200, "ua", ["Alpha", "Beta", "No project"]))
        self.assertEqual(ask("/api/time/day?date=nope")[0], 400)
        self.assertIsNone(ask("/api/time/switch", {"project": None})[1]["switch"])


if __name__ == "__main__":
    unittest.main()
