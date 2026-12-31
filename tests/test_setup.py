"""Run with: python3 -m unittest discover tests"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import setup

MINE = {"model": "opus", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}],
                                   "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "say done"}]}]}}


class Setup(unittest.TestCase):
    """Always in a made-up home folder, so nobody's real settings are touched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.settings = self.home / ".claude/settings.json"

    def have(self, *names):
        for n in names:
            (self.home / setup.AGENTS[n][1]).mkdir(parents=True)

    def run_it(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = setup.main(list(args) + ["--home", str(self.home)])
        return code, out.getvalue()

    def states(self):
        return {n: setup.state(self.home, n) for n in setup.AGENTS}

    def files(self):
        return {str(p.relative_to(self.home)): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def test_look_changes_nothing(self):
        self.have("claude", "omp")
        code, said = self.run_it()
        self.assertEqual((code, self.files()), (0, {}))
        self.assertEqual(self.states(), {"claude": "off", "codex": "not here", "omp": "off", "opencode": "not here"})
        self.assertIn("setup.py on", said)

    def test_on_connects_only_the_agents_that_are_here(self):
        self.have("claude", "opencode")
        self.assertEqual(self.run_it("on")[0], 0)
        self.assertEqual(self.states(), {"claude": "on", "codex": "not here", "omp": "not here", "opencode": "on"})
        self.assertFalse((self.home / ".codex").exists() or (self.home / ".omp").exists())

    def test_on_for_all_and_again_changes_nothing_more(self):
        self.have(*setup.AGENTS)
        self.run_it("on")
        self.assertEqual(set(self.states().values()), {"on"})
        before = self.files()
        self.run_it("on")
        self.assertEqual(self.files(), before)

    def test_only_the_named_agent(self):
        self.have("claude", "codex")
        self.run_it("on", "codex")
        self.assertEqual((self.states()["claude"], self.states()["codex"]), ("off", "on"))

    def test_other_settings_stay(self):
        self.have("claude")
        self.settings.write_text(json.dumps(MINE))
        self.settings.chmod(0o640)
        self.run_it("on")
        d = json.loads(self.settings.read_text())
        self.assertEqual((d["model"], d["hooks"]["Stop"]), ("opus", MINE["hooks"]["Stop"]))
        self.assertEqual([g["hooks"][0]["command"] for g in d["hooks"]["SessionStart"]][0], "echo hi")
        self.assertEqual(len(d["hooks"]["SessionStart"]), 2)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o640)
        self.assertEqual(json.loads(Path(str(self.settings) + ".before-pensieve").read_text()), MINE)
        self.run_it("off")
        self.assertEqual(json.loads(self.settings.read_text()), MINE)
        self.assertEqual(self.states()["claude"], "off")

    def test_a_hook_beside_ours_in_one_entry_stays(self):
        self.have("claude")
        shared = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/linear-project/hook.py old"},
                                                        {"type": "command", "command": "echo hi"}]}]}}
        self.settings.write_text(json.dumps(shared))
        self.assertEqual(self.states()["claude"], "old")
        self.run_it("on")
        self.assertEqual(self.states()["claude"], "on")
        text = self.settings.read_text()
        self.assertEqual((text.count("echo hi"), text.count("hook.py old")), (1, 0))

    def test_settings_that_cannot_be_read_are_left_alone(self):
        self.have("claude", "omp")
        for broken in ('{"model": "opus",}', "[]", '{"hooks": []}'):
            self.settings.write_text(broken)
            code, said = self.run_it("on")
            self.assertEqual((code, self.settings.read_text()), (1, broken))
            self.assertIn("nothing was changed there", said)
            self.assertEqual(setup.state(self.home, "omp"), "on")  # the others still work

    def test_linked_settings_stay_a_link(self):
        self.have("claude")
        real = self.home / "dotfiles.json"
        real.write_text(json.dumps(MINE))
        self.settings.symlink_to(real)
        self.run_it("on")
        self.assertTrue(self.settings.is_symlink())
        self.assertIn(setup.OURS, real.read_text())

    def test_your_own_version_is_kept_as_a_copy(self):
        self.have("omp")
        ext = self.home / ".omp/agent/extensions/linear-project.ts"
        ext.parent.mkdir(parents=True)
        ext.write_text("// mine")
        self.assertEqual(self.states()["omp"], "old")
        self.run_it("on")
        self.assertEqual((self.states()["omp"], Path(str(ext) + ".before-pensieve").read_text()), ("on", "// mine"))
        self.run_it("off")
        self.assertFalse(ext.exists())

    def test_installed_hook_is_quiet_without_linear(self):
        self.have("claude")
        self.run_it("on")
        hook = self.home / setup.SHARED
        for args, given, wanted in ((["start"], '{"session_id": "s", "source": "startup", "cwd": "/w"}', ""), (["choices", "s", "/w"], "", "[]\n")):
            r = subprocess.run([sys.executable, str(hook)] + args, input=given, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, wanted, ""))
        self.assertFalse((hook.parent / "sessions.jsonl").exists())  # so it is asked once there are projects

    def test_unknown_agent(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_it("on", "nope")


if __name__ == "__main__":
    unittest.main()
