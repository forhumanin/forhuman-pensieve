#!/usr/bin/env python3
"""Connects the coding agents on this Mac, so each new session asks which Linear project it is for.

  python3 setup.py                look only: which agents are here, and which are connected
  python3 setup.py on             connect every agent found, or bring it up to date
  python3 setup.py on codex omp   connect only these
  python3 setup.py off            disconnect them again

Your other settings stay as they are. A file that is changed is first copied to the same name plus ".before-pensieve".
Tokens and time are counted without this. It needs no key and sends nothing.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
OURS = "linear-project/hook.py"  # how our entries are recognised in an agent's settings
SHARED = ".claude/linear-project/hook.py"  # the part every agent runs
# name: (what the agent is called, a folder it makes when it is used, our files, our entries in its settings)
AGENTS = {
    "claude": ("Claude Code", ".claude/projects", {}, ("claude-code/settings.json", ".claude/settings.json")),
    "codex": ("Codex", ".codex", {}, ("codex/hooks.json", ".codex/hooks.json")),
    "omp": ("OMP", ".omp", {"omp/linear-project.ts": ".omp/agent/extensions/linear-project.ts"}, None),
    "opencode": ("OpenCode", ".local/share/opencode", {
        "opencode/linear-project/" + f: ".config/opencode/plugins/linear-project/" + f for f in ("index.ts", "tui.ts")}, None),
}


class Problem(Exception):
    pass


def write(path, data):
    """Keep a copy of what was there, then replace the file in one step. A link to a file stays a link."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600
    if path.exists():
        mode = path.stat().st_mode & 0o777
        shutil.copy2(str(path), str(path) + ".before-pensieve")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.chmod(mode)
    tmp.replace(path)


def settings(path):
    """An agent's settings, and never a guess at settings that can't be read."""
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text() or "{}")
        for groups in d.get("hooks", {}).values():
            for g in groups:
                g.get("hooks", [])[:]
        return d
    except (OSError, ValueError, AttributeError, TypeError):
        raise Problem("%s could not be understood, so nothing was changed there" % path)


def without_ours(d):
    """The same settings with our entries taken out."""
    kept = {}
    for event, groups in d.get("hooks", {}).items():
        left = []
        for g in groups:
            hooks = [h for h in g.get("hooks", []) if OURS not in str(h.get("command", ""))]
            if hooks or not g.get("hooks"):
                left.append(dict(g, hooks=hooks) if "hooks" in g else g)
        if left or not groups:
            kept[event] = left
    out = {k: v for k, v in d.items() if k != "hooks"}
    if kept:
        out["hooks"] = kept
    return out


def with_ours(d, ours):
    out = without_ours(d)
    hooks = dict(out.get("hooks", {}))
    for event, groups in ours["hooks"].items():
        hooks[event] = hooks.get(event, []) + groups
    return dict(out, hooks=hooks)


def ours_in(d):
    return sorted((event, g.get("matcher", ""), h["command"]) for event, groups in d.get("hooks", {}).items()
                  for g in groups for h in g.get("hooks", []) if OURS in str(h.get("command", "")))


def state(home, name):
    """not here, off, old or on"""
    _, sign, files, entries = AGENTS[name]
    if not (home / sign).exists():
        return "not here"
    parts = [(home / to).read_bytes() == (HOOKS / f).read_bytes() if (home / to).exists() else None for f, to in files.items()]
    if entries:
        mine, wanted = ours_in(settings(home / entries[1])), ours_in(json.loads((HOOKS / entries[0]).read_text()))
        parts.append(mine == wanted if mine else None)
    if all(p is None for p in parts):
        return "off"
    shared = home / SHARED
    return "on" if all(parts) and shared.exists() and shared.read_bytes() == (HOOKS / "hook.py").read_bytes() else "old"


def on(home, name):
    _, _, files, entries = AGENTS[name]
    if entries:
        path = home / entries[1]
        before = settings(path)  # read first, so a problem stops this before anything is written
        after = with_ours(before, json.loads((HOOKS / entries[0]).read_text()))
    for f, to in dict(files, **{"hook.py": SHARED}).items():
        data = (HOOKS / f).read_bytes()
        if not (home / to).exists() or (home / to).read_bytes() != data:
            write(home / to, data)
    if entries and ours_in(before) != ours_in(after):
        write(path, (json.dumps(after, indent=2, ensure_ascii=False) + "\n").encode())


def off(home, name):
    _, _, files, entries = AGENTS[name]
    if entries and ours_in(settings(home / entries[1])):
        write(home / entries[1], (json.dumps(without_ours(settings(home / entries[1])), indent=2, ensure_ascii=False) + "\n").encode())
    for to in files.values():
        path = home / to
        if path.exists():
            path.replace(str(path) + ".before-pensieve")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["look", "on", "off"], default="look")
    p.add_argument("agents", nargs="*", metavar="agent", help="any of: " + ", ".join(AGENTS))
    p.add_argument("--home", default=str(Path.home()), help=argparse.SUPPRESS)  # changed only by the tests
    args = p.parse_args(argv)
    unknown = [a for a in args.agents if a not in AGENTS]
    if unknown:
        p.error("unknown agent: %s. Known are: %s" % (", ".join(unknown), ", ".join(AGENTS)))
    home, failed, states = Path(args.home), False, {}
    words = {"not here": "not found on this Mac", "off": "found, not connected", "old": "connected, but an older or changed version", "on": "connected"}
    for name in args.agents or AGENTS:
        try:
            if args.command != "look" and state(home, name) != "not here":
                (on if args.command == "on" else off)(home, name)
            states[name] = state(home, name)
            print("%-12s %s" % (AGENTS[name][0], words[states[name]]))
        except (Problem, OSError) as e:
            failed = True
            print("%-12s problem: %s" % (AGENTS[name][0], e))
    if args.command == "look" and {"off", "old"} & set(states.values()):
        print("\nConnect them with: python3 setup.py on")
    if args.command == "on" and "on" in states.values():
        print("\nStart a new session to try it.")
        if states.get("codex") == "on":
            print('Codex asks once whether to trust it: choose "Trust all and continue".')
        if not (home / ".claude/linear-project/projects.json").exists():
            print("No Linear projects are saved yet, so nothing is asked. Run: python3 linear.py key")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
