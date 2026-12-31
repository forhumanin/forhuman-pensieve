"""Run with: python3 -m unittest discover tests"""
import sys
import json
import plistlib
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import tracker as t


def snapshot(out, session="s", start=1, extra=None):
    """A running total for N logged requests of line(), plus whatever extra adds."""
    use = dict(inputTokens=1, outputTokens=out, cacheReadInputTokens=100, cacheCreationInputTokens=10)
    return json.dumps(dict(type="cost-state", sessionId=session, startTime=start,
                           modelUsage=dict({"m": use}, **(extra or {})))) + "\n"


def line(mid, out, ts="2026-12-29T10:00:00.000Z", cwd="/w/app", zero=False, model="m", session="s"):
    u = dict(input_tokens=1, output_tokens=out, cache_read_input_tokens=100, cache_creation_input_tokens=10)
    if zero:
        u = dict.fromkeys(u, 0)
    return json.dumps(dict(type="assistant", timestamp=ts, cwd=cwd, sessionId=session, isSidechain=False,
                           message=dict(id=mid, model=model, usage=u))) + "\n"


class Tracker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()
        self.args = t.parser().parse_args([
            "scan", "--db", str(self.root / "u.db"), "--config", str(self.root / "p.json"),
            "--claude", str(self.logs), "--opencode", str(self.root / "none.db"), "--codex", str(self.root), "--omp", str(self.root / "omp"), "--t3", str(self.root / "t3.db"),
            "--linear", str(self.root / "linear"), "--home", str(self.root)])
        self.db = t.connect(self.args.db)
        self.addCleanup(self.db.close)

    def test_login_item(self):
        """Uses a pretend launchctl and folder, so the real login item is never touched."""
        calls, plist = [], self.root / "agents" / "x.plist"

        def launchctl(*args):
            calls.append(args[0])
            return mock.Mock(returncode=1 if args[0] == "print" else self.refuse if args[0] == "bootstrap" else 0, stderr="no")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        with mock.patch.object(t, "launchctl", launchctl), mock.patch.object(t, "AGENT", plist):
            self.refuse = 0
            t.login_on(free)
            saved = plistlib.loads(plist.read_bytes())
            self.assertEqual(saved["ProgramArguments"][1:], [str(t.HERE / "tracker.py"), "serve"])
            self.assertTrue(saved["RunAtLoad"] and saved["KeepAlive"])
            self.assertEqual(calls, ["bootout", "print", "bootstrap"])
            t.login_off()
            self.assertFalse(plist.exists())
            self.refuse = 1
            with self.assertRaises(SystemExit):
                t.login_on(free)
            self.assertFalse(plist.exists())
            with socket.socket() as busy:
                busy.bind(("127.0.0.1", 0))
                busy.listen()
                with self.assertRaises(SystemExit):
                    t.login_on(busy.getsockname()[1])
            self.assertFalse(plist.exists())

    def total(self, field="output"):
        return sum(r[field] for r in t.query(self.db, ["project"]))

    def test_repeated_lines_count_once(self):
        (self.logs / "a.jsonl").write_text(line("1", 5) * 4 + line("2", 7))
        t.scan(self.db, self.args)
        t.scan(self.db, self.args)
        self.assertEqual((self.total(), self.total("requests"), self.total("total")), (12, 2, 234))

    def test_zeroed_copy_never_wins_in_either_order(self):
        for first, second in (("a", "b"), ("b", "a")):
            with self.subTest(first=first):
                self.db.executescript("DELETE FROM usage; DELETE FROM files;")
                for f in self.logs.iterdir():
                    f.unlink()
                (self.logs / (first + ".jsonl")).write_text(line("1", 5, cwd="/w/real"))
                t.scan(self.db, self.args)
                (self.logs / (second + ".jsonl")).write_text(line("1", 5, cwd="/w/copy", zero=True))
                t.scan(self.db, self.args)
                rows = t.query(self.db, ["folder"])
                self.assertEqual([(r["folder"], r["output"]) for r in rows], [("/w/real", 5)])

    def test_half_written_line_is_read_later(self):
        f, text = self.logs / "a.jsonl", line("1", 5)
        f.write_text(text[:60])
        self.assertEqual(t.scan(self.db, self.args), [])
        self.assertEqual(self.total(), 0)
        f.write_text(text)
        t.scan(self.db, self.args)
        self.assertEqual(self.total(), 5)

    def test_history_survives_deleted_logs(self):
        f = self.logs / "a.jsonl"
        f.write_text(line("1", 5))
        t.scan(self.db, self.args)
        f.unlink()
        t.scan(self.db, self.args)
        self.assertEqual(self.total(), 5)

    def test_broken_line_is_reported_and_skipped(self):
        (self.logs / "a.jsonl").write_text('{"type":"assistant", broken\n' + line("1", 5))
        self.assertEqual(t.scan(self.db, self.args), ["1 log lines could not be read"])
        self.assertEqual(self.total(), 5)

    def rows(self, by="session"):
        return {r[by]: (r["input"], r["output"], r["cache_read"], r["cache_write"]) for r in t.query(self.db, [by])}

    def test_omp_replies_side_calls_forks_and_subagents(self):
        def entry(kind, id, n, stamp="2026-12-30T20:44:52.500Z"):
            use = dict(usage=dict(input=n, output=2, cacheRead=3, cacheWrite=4, totalTokens=n + 9), model="m")
            body = dict(message=dict(use, role="assistant")) if kind == "message" else use
            return json.dumps(dict(body, type=kind, id=id, timestamp=stamp)) + "\n"
        head = json.dumps(dict(type="session", id="x", cwd="/w/app")) + "\n"
        d = self.root / "omp" / "-w-app"
        (d / "2026-12-30T20-44-52-527Z_main").mkdir(parents=True)
        main = head + entry("message", "a", 10) + entry("model_usage", "b", 100)
        (d / "2026-12-30T20-44-52-527Z_main.jsonl").write_text(main)
        (d / "2026-12-30T20-44-52-527Z_main" / "Helper.jsonl").write_text(head + entry("message", "c", 1000))
        (d / "2026-12-30T21-00-00-000Z_fork.jsonl").write_text(main + entry("message", "d", 7, "2026-12-30T21:00:01Z"))
        for _ in range(2):
            self.assertEqual(t.scan(self.db, self.args), [])
            self.assertEqual(self.rows(), {"main": (1110, 6, 9, 12), "fork": (7, 2, 3, 4)})
        self.assertEqual(list(self.rows("folder")), ["/w/app"])
        self.assertEqual([r[0] for r in self.db.execute("SELECT session FROM usage WHERE subagent=1")], ["main"])

    def codex(self, name, *lines):
        d = self.root / "sessions" / "2026"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text("".join(json.dumps(dict(type=k, timestamp="2026-12-30T20:40:34.600Z", payload=p)) + "\n" for k, p in lines))

    def test_codex_requests_forks_and_subagents(self):
        use = lambda n: dict(input_tokens=n, cached_input_tokens=5, cache_write_input_tokens=1, output_tokens=2,
                             reasoning_output_tokens=1, total_tokens=n + 2)
        record = lambda rid, n, thread="main", session="main", so_far=0: ("token_usage_record", dict(
            thread_id=thread, session_id=session, turn_id="t", response_id=rid, model="m", usage=use(n), thread_token_usage=use(so_far + n)))
        count = ("event_msg", dict(type="token_count", info=dict(total_token_usage=use(10))))
        meta = ("session_meta", dict(id="main", cwd="/w/app"))
        self.codex("a.jsonl", meta, record("r1", 10), count, count)
        self.codex("b.jsonl", ("session_meta", dict(id="fork", cwd="/w/app")), count, record("r2", 20, "fork", "fork", 10), count)
        self.codex("c.jsonl", meta, record("r3", 30, "helper"))
        for _ in range(2):
            self.assertEqual(t.scan(self.db, self.args), [])
            self.assertEqual(self.rows(), {"main": (28, 4, 10, 2), "fork": (14, 2, 5, 1)})
        (self.root / "archived_sessions").mkdir()
        (self.root / "sessions/2026/a.jsonl").rename(self.root / "archived_sessions/a.jsonl")
        t.scan(self.db, self.args)
        self.assertEqual(self.rows()["main"], (28, 4, 10, 2))

    def found(self):
        """What was remembered about messages, issues and calls, whichever agent it came from."""
        get = lambda sql: sorted(tuple(r) for r in self.db.execute(sql))
        return (get("SELECT session, count(*) FROM messages GROUP BY 1"), get("SELECT session, issue, kind FROM links"),
                get("SELECT session, server, tool FROM calls"))

    def expect(self, session, server):
        for _ in range(2):  # a second look changes nothing
            self.assertEqual(t.scan(self.db, self.args), [])
            self.assertEqual(self.found(), ([(session, 1)], sorted([(session, "T-1", "named"), (session, "T-2", "claude"), (session, "T-3", "updated"),
                                                                    (session, "T-9", "created")]),
                                            sorted([(session, server, "save_issue"), (session, server, "save_issue"), (session, "WebSearch", "WebSearch")])))
        kept = "\n".join(self.db.iterdump())
        self.assertNotIn("secret", kept)

    def test_omp_messages_issues_and_calls(self):
        def entry(id, role, content, **more):
            return json.dumps(dict(type="message", id=id, timestamp="2026-12-30T20:44:%s.500Z" % id, message=dict(role=role, content=content, **more))) + "\n"
        text = lambda s: [dict(type="text", text=s)]
        call = lambda ref, name, **given: dict(type="toolCall", id=ref, name=name, arguments=given)
        head = json.dumps(dict(type="session", id="x", cwd="/w/app")) + "\n"
        log = (head + entry("10", "user", text("secret T-1"), attribution="user") + entry("11", "user", text("secret T-7"), attribution="agent")
               + entry("12", "assistant", text("Linear issue: T-2") + [call("a", "mcp__linear_save_issue", id="T-3"), call("b", "mcp__linear_save_issue", title="secret"),
                                                                       call("c", "web_search", query="secret"), call("d", "bash", command="secret")])
               + entry("13", "toolResult", text('{"id": "T-9", "title": "secret"}'), toolCallId="b"))
        d = self.root / "omp" / "-w-app"
        (d / "2026-12-30T20-44-52-527Z_main").mkdir(parents=True)
        (d / "2026-12-30T20-44-52-527Z_main.jsonl").write_text(log)
        (d / "2026-12-30T20-44-52-527Z_main" / "Helper.jsonl").write_text(head + entry("20", "user", text("secret task"), attribution="user"))
        (d / "2026-12-30T21-00-00-000Z_fork.jsonl").write_text(log)
        self.expect("main", "linear")

    def test_codex_messages_issues_and_calls(self):
        def log(name, **meta):
            call = lambda ref, name, **given: ("response_item", dict(type="function_call", call_id=ref, namespace="mcp__linear__", name=name, arguments=json.dumps(given)))
            self.codex(name, ("session_meta", dict(dict(id="main", cwd="/w/app", source="cli"), **meta)), ("event_msg", dict(type="user_message", message="secret T-1")),
                       ("event_msg", dict(type="agent_message", message="Linear issue: T-2")), call("a", "save_issue", id="T-3"), call("b", "save_issue", title="secret"),
                       ("event_msg", dict(type="mcp_tool_call_end", call_id="a", invocation=dict(server="linear", tool="save_issue", arguments=dict(id="T-3")))),
                       ("response_item", dict(type="function_call", call_id="d", name="shell", arguments='{"command": "secret"}')),
                       ("response_item", dict(type="web_search_call", id="w", action=dict(query="secret"))),
                       ("response_item", dict(type="function_call_output", call_id="b", output='[{"text": "{\\"id\\":\\"T-9\\"}"}]')))
        log("a.jsonl")
        log("b.jsonl", id="fork", forked_from_id="main")  # starts with a copy of the conversation
        self.codex("c.jsonl", ("session_meta", dict(id="run", cwd="/w/app", source="exec")), ("event_msg", dict(type="user_message", message="a script")))
        self.codex("d.jsonl", ("session_meta", dict(id="helper", cwd="/w/app", source=dict(subagent="review"))), ("event_msg", dict(type="user_message", message="a task")))
        self.expect("main", "linear")

    def test_opencode_messages_issues_and_calls(self):
        db = self.opencode()
        db.execute("DELETE FROM session_message")
        tool = lambda ref, name, text="", **given: dict(type="tool", id=ref, name=name, state=dict(status="completed", input=given, content=[dict(type="text", text=text)]))
        db.execute("INSERT INTO session_v2 VALUES ('ses_c','ses_a',NULL,'/w/app','{}',1797954925102,0,0,0,0,0)")
        for id, session, kind, seq, data in (
                ("msg_1", "ses_a", "user", 1, dict(text="secret T-1")), ("msg_9_1", "ses_b", "user", 1, dict(text="secret T-1")), ("msg_3", "ses_c", "user", 1, dict(text="a task")),
                ("msg_2", "ses_a", "assistant", 2, dict(content=[dict(type="text", text="Linear issue: T-2"), tool("a", "linear_save_issue", id="T-3"),
                                                                tool("b", "linear_save_issue", '{"id":"T-9"}', title="secret"), tool("c", "websearch", query="secret"),
                                                                tool("d", "shell", command="secret")]))):
            db.execute("INSERT INTO session_message VALUES (?,?,?,?,1797954825102,?)", (id, session, kind, seq, json.dumps(data)))
        db.commit()
        self.expect("ses_a", "Linear")

    def test_claude_lines_without_a_time_are_no_problem(self):
        (self.logs / "a.jsonl").write_text(json.dumps(dict(type="note", about="assistant", text="an issue and a comment")) + "\n")
        self.assertEqual(t.scan(self.db, self.args), [])

    def test_an_older_database_reads_every_log_again_once(self):
        (self.logs / "a.jsonl").write_text(line("1", 5))
        t.scan(self.db, self.args)
        self.db.execute("PRAGMA user_version=0")
        self.db.commit()
        for left in (0, 1):
            db = t.connect(self.args.db)
            self.assertEqual(db.execute("SELECT count(*) FROM files").fetchone()[0], left)
            t.scan(db, self.args)
            self.assertEqual(self.total(), 5)
            db.close()

    def test_old_codex_log_is_reported(self):
        self.codex("a.jsonl", ("event_msg", dict(type="token_count", info=dict(total_token_usage={}))))
        for _ in range(2):
            self.assertIn("older Codex", t.scan(self.db, self.args)[0])

    def opencode(self):
        self.args.opencode = str(self.root / "oc.db")
        db = sqlite3.connect(self.args.opencode)
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE session_v2 (id, parent_id, fork_session_id, directory, model, time_created, tokens_input,
            tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write);
            CREATE TABLE session_message (id, session_id, type, seq, time_created, data);
            INSERT INTO session_v2 VALUES ('ses_a',NULL,NULL,'/w/app','{"id":"m"}',1797954825102,150,20,5,30,0),
                                          ('ses_b',NULL,'ses_a','/w/app','{"id":"m"}',1797954925102,7,1,0,2,0)""")
        for m in (("msg_1", "ses_a", 7, 100), ("msg_9_7", "ses_b", 7, 100), ("msg_2", "ses_b", 17, 7)):
            tokens = dict(input=m[3], output=1, reasoning=0, cache=dict(read=2, write=0))
            db.execute("INSERT INTO session_message VALUES (?,?,'assistant',?,1797954825102,?)", m[:3] + (json.dumps(dict(tokens=tokens)),))
        db.commit()
        return db

    def test_opencode_fork_does_not_count_copied_messages(self):
        self.opencode()
        for _ in range(2):
            self.assertEqual(t.scan(self.db, self.args), [])
            self.assertEqual(self.rows(), {"ses_a": (150, 25, 30, 0), "ses_b": (7, 1, 2, 0)})

    def test_one_unreadable_agent_does_not_stop_the_others(self):
        self.opencode().executescript("DROP TABLE session_v2")
        (self.logs / "a.jsonl").write_text(line("1", 5))
        self.assertIn("OpenCode could not be read", t.scan(self.db, self.args)[0])
        self.assertEqual(self.total(), 5)

    def test_t3_code_sessions_are_named_not_added(self):
        db = sqlite3.connect(self.args.t3)
        db.execute("CREATE TABLE orchestration_v2_projection_provider_threads (payload_json)")
        db.executemany("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?)",
                       [('{"nativeThreadRef":{"nativeId":"a"}}',), ('{"nativeThreadRef":null}',)])
        db.commit()
        db.close()
        (self.logs / "x.jsonl").write_text(line("1", 5, session="a") + line("2", 7, session="b"))
        self.assertEqual(t.scan(self.db, self.args), [])
        self.assertEqual({k: v[1] for k, v in self.rows("tool").items()}, {"Claude Code in T3 Code": 5, "Claude Code": 7})

    def test_assign_session(self):
        d = self.root / "linear"
        d.mkdir()
        (d / "projects.json").write_text(json.dumps([dict(id="u1", key="P-1", name="One", status="Open")]))
        (self.logs / "x.jsonl").write_text(line("1", 5, session="a") + line("2", 7, session="b"))
        t.scan(self.db, self.args)
        self.assertEqual([(r["session"], r["linear"]) for r in t.sessions(self.db)], [("b", None), ("a", None)])
        t.assign_session(self.db, d, dict(session="b", project="u1"))
        self.assertEqual([(r["session"], r["linear"], r["folder"]) for r in t.sessions(self.db)], [("a", None, "/w/app"), ("b", "One", "/w/app")])
        t.assign_session(self.db, d, dict(session="b", project="none"))
        t.scan(self.db, self.args)
        self.assertEqual(t.sessions(self.db)[1]["linear"], "No project")
        for bad in (None, [], {}, dict(session="b"), dict(session="b", project="nope"), dict(session="zz", project="u1"),
                    dict(session=["b"], project="u1"), dict(session="b", project=["u1"])):
            with self.assertRaises(ValueError):
                t.assign_session(self.db, d, bad)
        self.assertEqual(len((d / "sessions.jsonl").read_text().splitlines()), 2)

    def test_unlogged_calls_are_added_once_and_marked(self):
        haiku = dict(inputTokens=30, outputTokens=3, cacheReadInputTokens=0, cacheCreationInputTokens=0)
        f = self.logs / "a.jsonl"
        f.write_text(line("1", 5) + snapshot(9, extra={"h": haiku}))
        for _ in range(2):
            t.scan(self.db, self.args)
            self.assertEqual((self.total(), self.total("background"), self.total("requests")), (12, 37, 1))
        # Requests logged after the snapshot must not eat into the unlogged part.
        with f.open("a") as out:
            out.write(line("2", 50, ts="2026-12-29T11:00:00.000Z"))
        t.scan(self.db, self.args)
        self.assertEqual((self.total(), self.total("background")), (62, 37))

    def test_total_that_arrives_alone_in_a_later_scan(self):
        f = self.logs / "a.jsonl"
        f.write_text(line("1", 5))
        t.scan(self.db, self.args)
        with f.open("a") as out:
            out.write(snapshot(25))
        t.scan(self.db, self.args)
        self.assertEqual((self.total(), self.total("background")), (25, 20))

    def test_unlogged_calls_are_shared_by_day_and_folder_without_loss(self):
        rows = "".join(line(str(i), 5, ts="2026-12-%dT10:00:00.000Z" % (20 + i), cwd="/w/%d" % i) for i in range(3))
        many = dict(inputTokens=100, outputTokens=0, cacheReadInputTokens=0, cacheCreationInputTokens=0)
        (self.logs / "a.jsonl").write_text(rows + snapshot(5, extra={"h": many}))
        t.scan(self.db, self.args)
        self.assertEqual([r["background"] for r in t.query(self.db, ["day", "folder"])], [33, 33, 34])

    def test_fork_does_not_count_its_parents_total_again(self):
        parent = line("1", 5) + snapshot(25)
        (self.logs / "a.jsonl").write_text(parent + line("2", 5, ts="2026-12-29T11:00:00.000Z"))
        (self.logs / "b.jsonl").write_text(line("1", 5, zero=True, session="fork") + snapshot(25, session="fork"))
        t.scan(self.db, self.args)
        self.assertEqual((self.total(), self.total("background")), (30, 20))

    def test_project_rules(self):
        h = str(t.HOME)
        cfg = {"containers": ["~/Work"], "projects": {"Big": ["~/Work/a", "~/b"], "Part": ["~/Work/a/part"]}}
        cases = {
            h + "/Work/a/x": "Big", h + "/b": "Big", h + "/Work/a/part/y": "Part",
            h + "/Work/ab": "ab", h + "/Work/c/deep/er": "c", h + "/Work": "Work", h: "Home folder",
            h + "/solo/src": "solo", h + "/x/scratch-workspaces/1/2": "Scratch (no project)",
        }
        for folder, name in cases.items():
            self.assertEqual(t.resolve(folder, None, cfg)[1], name, folder)
        self.assertEqual(t.resolve(h + "/Work/c/repo/src", h + "/Work/c/repo", cfg)[1], "repo")
        self.assertEqual(t.resolve(h + "/r/.claude/worktrees/w/src", h + "/r/.claude/worktrees/w", cfg)[1], "r")

    def test_configured_folder_joins_the_default_project_of_that_name(self):
        h, cfg = str(t.HOME), {"projects": {"app": ["~/app/vendor"]}}
        vendored = t.resolve(h + "/app/vendor/lib", h + "/app/vendor/lib", cfg)
        self.assertEqual(vendored, t.resolve(h + "/app/src", None, cfg))

    def test_tokens_by_linear_project(self):
        d = self.root / "linear"
        d.mkdir()
        row = lambda s, i, n: json.dumps(dict(session=s, id=i, key="P-1", name=n)) + "\n"
        (d / "sessions.jsonl").write_text(row("a", None, "") + row("a", "u0", "Wrong") + row("a", "u1", "Old name")
                                          + row("b", None, "") + row("c", "none", "No project"))
        (d / "projects.json").write_text(json.dumps([dict(id="u1", key="P-1", name="New name")]))
        (self.logs / "x.jsonl").write_text("".join(line(s, n, session=s) for s, n in (("a", 5), ("b", 7), ("c", 9))))
        t.scan(self.db, self.args)
        rows = t.query(self.db, ["linear"])
        self.assertEqual({(r["linear"], r["linear_id"], r["output"]) for r in rows},
                         {("New name", "u1", 5), ("Not assigned", None, 7), ("No project", "none", 9)})
        self.assertEqual(self.total(), 21)

    def test_bad_question_is_refused(self):
        for by, start in ((["nope"], None), (["project"], "yesterday")):
            with self.assertRaises(ValueError):
                t.query(self.db, by, start)


if __name__ == "__main__":
    unittest.main()
