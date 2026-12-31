# The project question

These make each agent ask, once per session, which Linear project it is for. Do step 1 first, then the agents you use. Run the commands in this `hooks` folder.

## 1. For every agent

Save a Linear key first, so there is a list to choose from: `python3 ../pensieve/linear.py key`. Then:

```bash
mkdir -p ~/.claude/linear-project && cp hook.py ~/.claude/linear-project/
```

## 2. Per agent

- **Claude Code:** add the two entries in `claude-code/settings.json` to the `hooks` part of `~/.claude/settings.json`. Keep what is already there.
- **Codex:** copy `codex/hooks.json` to `~/.codex/hooks.json`, or add its entry if you have that file. Start Codex and choose "Trust all and continue" once.
- **OMP:** copy `omp/linear-project.ts` to `~/.omp/agent/extensions/`.
- **OpenCode:** copy the folder `opencode/linear-project` to `~/.config/opencode/plugins/`.

Start a new session to try it. To stop an agent asking, remove what you added for it.
