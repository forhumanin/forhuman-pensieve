"""Run with: python3 -m unittest discover tests"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LIST = [dict(id="u1", key="P-ENG-1", name="Alpha", status="Backlog"),
        dict(id="u2", key="P-ENG-2", name="Alpha two", status="Completed"),
        dict(id="u3", key="P-ENG-11", name="Beta (Flash)", status="Planned")]
Q = "Which Linear project is this session for?"


class Hook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        shutil.copy(Path(__file__).resolve().parents[1] / "hooks" / "hook.py", self.dir)
        (self.dir / "projects.json").write_text(json.dumps(LIST))

    def run_hook(self, *args, **data):
        r = subprocess.run([sys.executable, str(self.dir / "hook.py"), *args], input=json.dumps(data),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.startswith("{") else ""

    def start(self, session="s", source="startup", cwd="/w"):
        return self.run_hook("start", session_id=session, source=source, cwd=cwd)

    def answer(self, text, session="s", question=Q):
        return self.run_hook("answer", session_id=session, cwd="/w", tool_input={"questions": []},
                             tool_response={"questions": [], "answers": {question: text}})

    def saved(self, session="s"):
        lines = [json.loads(x) for x in (self.dir / "sessions.jsonl").read_text().splitlines()]
        return [x for x in lines if x["session"] == session][-1]["id"]

    def test_new_session_is_asked_and_open_projects_are_listed(self):
        text = self.start()
        self.assertIn("- Alpha (P-ENG-1)", text)
        self.assertNotIn("P-ENG-2)", text)
        self.assertIsNone(self.saved())

    def test_answers(self):
        for text, want in (("Alpha (P-ENG-1)", "u1"), ("Beta (Flash) (P-ENG-11)", "u3"), ("alpha", "u1"),
                           ("beta", "u3"), ("p-eng-11", "u3"), ("No project", "none")):
            self.assertEqual(self.answer(text), "")
            self.assertEqual(self.saved(), want, text)

    def test_unknown_or_unclear_answer_is_passed_back(self):
        self.start()
        for text in ("Gamma", "P-ENG-99", "alph"):
            self.assertIn("isn't recorded yet", self.answer(text))
        self.assertIn("Alpha (P-ENG-1); Alpha two (P-ENG-2)", self.answer("alph"))
        self.assertIn("add KEY UUID", self.answer("Gamma"))
        self.assertIsNone(self.saved())

    def test_skipped_and_unrelated_questions_save_nothing(self):
        self.start()
        self.answer("[User did not answer this question]")
        self.answer("Alpha", question="Which browser?")
        self.assertIsNone(self.saved())

    def test_asks_again_only_while_unanswered(self):
        self.assertEqual(self.start("old", "resume"), "")
        self.start()
        self.assertNotEqual(self.start(source="resume"), "")
        self.answer("Alpha (P-ENG-1)")
        for source in ("resume", "compact"):
            self.assertEqual(self.start(source=source), "")

    def test_suggests_the_folders_last_project(self):
        self.answer("Beta (Flash) (P-ENG-11)")
        self.assertIn("Last used in this folder: Beta (Flash) (P-ENG-11)", self.start("next"))
        self.assertNotIn("Last used", self.start("other", cwd="/elsewhere"))

    def test_open_issues_are_named_after_the_answer(self):
        issue = lambda key, type, project="u1": dict(key=key, title="Do " + key, type=type, project=project, updated="2026")
        (self.dir / "linear.json").write_text(json.dumps(dict(issues=[
            issue("T-1", "backlog"), issue("T-2", "started"), issue("T-3", "completed"), issue("T-4", "started", "u3")])))
        text = self.answer("Alpha")
        self.assertLess(text.index("- T-2 Do T-2"), text.index("- T-1 Do T-1"))
        self.assertNotIn("T-3", text)
        self.assertNotIn("T-4", text)
        self.assertEqual(self.saved(), "u1")
        self.assertEqual(self.answer("No project"), "")

    def test_project_without_a_key(self):
        (self.dir / "projects.json").write_text(json.dumps(LIST + [dict(id="u-9", key="", name="Fresh", status="Backlog")]))
        self.assertIn("u-9", self.choices())
        self.run_hook("set", "s", "u-9", "/w")
        self.assertEqual(self.saved(), "u-9")
        self.answer("Fresh", session="t")
        self.assertEqual(self.saved("t"), "u-9")

    def test_add_then_set(self):
        self.run_hook("add", "P-ENG-9", "u9", "Gamma")
        self.run_hook("set", "s", "Gamma")
        self.assertEqual(self.saved(), "u9")

    def choices(self, session="s", cwd="/w"):
        r = subprocess.run([sys.executable, str(self.dir / "hook.py"), "choices", session, cwd], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [c["key"] for c in json.loads(r.stdout)]

    def test_choices_put_this_folders_last_project_first(self):
        self.assertEqual(self.choices(), ["P-ENG-1", "P-ENG-11", "none"])  # completed projects are left out
        self.assertIsNone(self.saved())
        self.run_hook("set", "a", "P-ENG-11", "/w")
        self.run_hook("set", "b", "P-ENG-1", "/other")
        self.assertEqual(self.choices(), ["P-ENG-11", "P-ENG-1", "none"])
        self.assertEqual(self.choices(cwd="/other"), ["P-ENG-1", "P-ENG-11", "none"])
        self.assertEqual(self.choices(cwd="/new"), ["P-ENG-1", "P-ENG-11", "none"])
        self.run_hook("set", "s", "none", "/w")
        self.assertEqual(self.choices(), [])  # answered, so not asked again

    def codex(self, window, source="startup", kind="cli"):
        """window: a shell script standing in for the Mac window; its arguments are -e SCRIPT QUESTION CHOICE..."""
        (self.dir / "window").write_text("#!/bin/sh\n%s\n" % window)
        (self.dir / "window").chmod(0o755)
        (self.dir / "log").write_text(json.dumps(dict(type="session_meta", payload=dict(source=kind))) + "\n")
        with mock.patch.dict(os.environ, LINEAR_PROJECT_WINDOW=str(self.dir / "window")):
            self.assertEqual(self.run_hook("codex", session_id="s", cwd="/w", source=source,
                                           transcript_path=str(self.dir / "log")), "")

    def test_codex_asks_in_a_window(self):
        self.codex("exit 1")  # cancelled, or no window can be shown
        self.assertIsNone(self.saved())
        self.codex('echo "$5"', source="resume")
        self.assertEqual(self.saved(), "u3")
        self.codex('echo "$4"', source="resume")  # answered, so not asked again
        self.assertEqual(self.saved(), "u3")

    def test_codex_does_not_ask_in_scripted_runs_or_after_compacting(self):
        self.codex('echo "$4"', kind="exec")
        self.codex('echo "$4"', source="compact")
        self.assertFalse((self.dir / "sessions.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
