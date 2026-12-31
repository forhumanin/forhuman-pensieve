# Pensieve

![A castle at night beside the words: See which goal your hours, AI tokens and energy go to](docs/cover.jpg)

**See which goal your hours, AI tokens and energy go to, so you can double down on what works.**

Pensieve reads the logs of the coding agents on your Mac and adds up tokens and time per [Linear](https://linear.app) project, issue and day. If you wear a Garmin watch, it puts sleep and stress next to them. Everything stays on your computer.

- **Tokens** from Claude Code, Codex, OpenCode and OMP, including sub-agents, by project, model and kind
- **Your hours** per project, worked out by themselves, with corrections by hand
- **Sessions tied to goals:** each new session asks once which Linear project it is for
- **What needs attention today:** late or soon-due projects, and those without issues or milestones
- **Health** from a Garmin watch, if you want it
- **A calendar** with a report for every day

It shows what you put in. Showing what came back is the next step. The [theory of change](docs/theory-of-change.md) explains why, and what comes next.

## Start

You need a Mac with Python 3 (`xcode-select --install` adds it).

```bash
git clone https://github.com/forhumanin/forhuman-pensieve.git
cd forhuman-pensieve/pensieve
python3 tracker.py serve
```

Open http://127.0.0.1:4777. Your existing agent logs are counted straight away. Then, in this order:

1. **Linear:** run `python3 linear.py key` and paste a read-only key.
2. **The project question:** follow [hooks/README.md](hooks/README.md).
3. **Garmin,** if you have one: run `python3 garmin.py key`.
4. **Always on:** stop `serve` with Ctrl+C, then run `python3 tracker.py login-on`.

The [manual](docs/manual.md) covers everything else.

## Your data

- It is kept in `~/Library/Application Support/Pensieve/`, never in this folder. Your keys are in the macOS Keychain.
- Only counts, times, titles, folders and names are stored, never what was said in a conversation.
- The only requests that leave your Mac fetch your own Linear and Garmin data.

## Take part

Ideas, bug reports and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the [architecture](docs/architecture.md). Never post your real logs or databases, because they hold private information.

The code is under the [MIT licence](LICENSE). Pictures, logos and music have [their own terms](pensieve/art/README.md).
