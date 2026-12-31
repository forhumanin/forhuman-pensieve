"""Run with: python3 -m unittest discover tests"""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import agents
import tracker
from agents.common import UPSERT


class Agents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def scan(self):
        args = tracker.parser().parse_args(["scan", "--home", str(self.home), "--linear", str(self.home / "l"), "--config", str(self.home / "p.json")])
        db = tracker.connect(str(self.home / "u.db"))
        self.addCleanup(db.close)
        return db, tracker.scan(db, args)

    def test_every_agent_file_has_what_is_needed(self):
        self.assertEqual({"claude", "codex", "omp", "opencode", "t3"} - set(agents.every()), set())
        for name, one in agents.every().items():
            self.assertTrue(one.NAME and one.__doc__, name)
            self.assertFalse(Path(one.LOGS).is_absolute(), name)
            self.assertTrue(callable(one.scan), name)

    def test_a_computer_without_any_agent(self):
        db, warnings = self.scan()
        self.assertEqual((warnings, db.execute("SELECT count(*) FROM usage").fetchone()[0]), ([], 0))

    def test_a_new_agent_is_used_and_a_broken_one_does_not_stop_it(self):
        def scan(db, logs, machine):
            self.assertEqual(logs, str(self.home / ".new/logs"))
            db.execute(UPSERT, dict(id="new:1", tool="New", machine=machine, session="s", model="m", ts=1.0, folder="/w", subagent=0,
                                    input=1, output=2, cache_read=3, cache_write=4, origin="a"))

        def broken(db, logs, machine):
            raise KeyError("tokens")

        two = {"broken": types.SimpleNamespace(NAME="Broken", LOGS=".broken", scan=broken),
               "new": types.SimpleNamespace(NAME="New", LOGS=".new/logs", scan=scan, warnings=lambda db: ["New: a warning"])}
        with mock.patch.object(agents, "every", lambda: two):
            db, warnings = self.scan()
        self.assertEqual([r[0] for r in db.execute("SELECT id FROM usage")], ["new:1"])
        self.assertEqual(warnings, ["Broken could not be read: KeyError: 'tokens'", "New: a warning"])


if __name__ == "__main__":
    unittest.main()
