# Rules for coding agents

**Asked to set up Pensieve for someone?** Follow `docs/setup.md`. The rules below are for changing the code.

Read `docs/architecture.md` before changing code. `docs/theory-of-change.md` says what the project is for.

- Run `python3 -m unittest discover tests` from the top folder after every change. It must work with macOS's `/usr/bin/python3` (3.9) and no packages.
- Never copy anything from `~/Library/Application Support/Pensieve`, `~/.claude`, `~/.codex`, `~/.omp` or `~/.local/share/opencode` into this repo. Tests use invented logs.
- Never store or print what was said in a conversation. Counts, times, titles, folders and names only.
- Never write to Linear or Garmin, or add a request to any other service.
- Keep the page working without the internet, and the server on 127.0.0.1.
- Keep moving code apart from changing what it does: two pull requests.
- Work on a branch. Never push to `main`.
