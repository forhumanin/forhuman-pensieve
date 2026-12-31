# The project question

These files make each agent ask, once per session, which Linear project it is for. `python3 ../pensieve/setup.py on` puts them in place, and `off` takes them away again.

| Agent | What is added | How it asks |
|---|---|---|
| Claude Code | The entries in `claude-code/settings.json`, to `~/.claude/settings.json` | In the chat |
| Codex | The entry in `codex/hooks.json`, to `~/.codex/hooks.json` | In a Mac window. Codex asks once whether to trust it. |
| OMP | `omp/linear-project.ts`, to `~/.omp/agent/extensions/` | In the terminal |
| OpenCode | `opencode/linear-project/`, to `~/.config/opencode/plugins/` | In the terminal |
| All of them | `hook.py`, to `~/.claude/linear-project/` | Keeps the list and the answers |

## Another agent

If it can run something when a session starts, two commands are enough:

```bash
/usr/bin/python3 ~/.claude/linear-project/hook.py choices SESSION_ID FOLDER
/usr/bin/python3 ~/.claude/linear-project/hook.py set SESSION_ID KEY FOLDER
```

The first prints the projects to offer as JSON, or `[]` when there is nothing to ask. The second saves the answer. `SESSION_ID` must be the same id that the agent writes in its logs. Then add the agent to `AGENTS` in `pensieve/setup.py`.
