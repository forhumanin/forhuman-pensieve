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

You need a Mac with Python 3 (`xcode-select --install` adds it). There is nothing else to install.

**Let your agent do it.** Paste this into Claude Code, Codex, OpenCode, OMP or any other agent that can run commands:

> Set up Pensieve for me from https://github.com/forhumanin/forhuman-pensieve. Follow docs/setup.md, and ask me before you change my settings.

**Or do it yourself:**

```bash
git clone https://github.com/forhumanin/forhuman-pensieve.git
cd forhuman-pensieve/pensieve
python3 setup.py on           # connect the agents on this Mac
python3 linear.py key         # paste a read-only Linear key
python3 tracker.py login-on   # keep it running
```

Open http://127.0.0.1:4777. Your existing logs are counted straight away. [Setting up](docs/setup.md) explains each step, the watch and how to undo it. The [manual](docs/manual.md) covers everything else.

## Which agents work

| Agent | Tokens, hours, issues | Asks for the project |
|---|---|---|
| Claude Code | Yes | Yes |
| Codex | Yes, so far tested with made-up logs only | Yes |
| OpenCode | Yes | Yes |
| OMP | Yes | Yes |
| T3 Code | Through the agents it runs | Through them |
| Yours | [One file adds it](docs/architecture.md#adding-an-agent) | [Two commands](hooks/README.md#another-agent) |

## Your data

- It is kept in `~/Library/Application Support/Pensieve/`, never in this folder. Your keys are in the macOS Keychain.
- Only counts, times, titles, folders and names are stored, never what was said in a conversation.
- The only requests that leave your Mac fetch your own Linear and Garmin data.

## Take part

Ideas, bug reports and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the [architecture](docs/architecture.md). Never post your real logs or databases, because they hold private information.

The code is under the [MIT licence](LICENSE). Pictures, logos and music have [their own terms](pensieve/art/README.md).
