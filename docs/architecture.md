# Architecture

How Pensieve is built, and the rules that keep it easy to grow. For the reasons behind it, read the [theory of change](theory-of-change.md).

## How data flows

```mermaid
flowchart LR
  subgraph Sources
    L["Agent logs"]
    M["Mac activity"]
    G["Garmin"]
    N["Linear"]
  end
  L --> T["agents/"] --> U[("usage.db")]
  M --> W["worktime.py"] --> V[("time.db")]
  G --> H["garmin.py"] --> X[("health.db")]
  N --> I["linear.py"] --> J[("linear.json")]
  U & V & X & J --> API["JSON API<br/>on 127.0.0.1"] --> P["dashboard.html"]
```

| Part | What it does |
|---|---|
| `pensieve/agents/` | One file per coding agent, which reads that agent's own logs. `common.py` holds what they share. |
| `pensieve/tracker.py` | Runs those readers, answers questions, serves the site, starts at login |
| `pensieve/worktime.py` | Works out your hours from messages, Mac activity and what you set by hand |
| `pensieve/linear.py` | Copies projects, milestones and issues from Linear, and links sessions to issues |
| `pensieve/garmin.py` | Copies health data from your own Garmin account |
| `pensieve/calls.py` | Counts how often agents used outside services |
| `pensieve/attention.py` | Works out which projects need you today, and which have no plan |
| `pensieve/paths.py` | Says where your data is kept |
| `pensieve/dashboard.html` | The whole site |
| `pensieve/setup.py` | Connects the agents on a Mac to the project question, and undoes it |
| `hooks/` | What it puts in place: makes each agent ask which project a session is for |

## Which agents are read

| Agent | Tokens | Asks for a project | Your time, issues, connector calls |
|---|---|---|---|
| Claude Code | Yes, sub-agents too | Yes | Yes |
| OpenCode | Yes, sub-agents too | Yes | Yes |
| OMP | Yes, sub-agents too | Yes | Yes |
| Codex | Yes, newer versions | Yes, in a Mac window | Yes, not yet seen with a real log |
| T3 Code | Through the agents it runs | Through them | Through them |

Issues and connector calls of OpenCode, OMP and Codex follow the format in those programs, and are tested with made-up logs only. Check them against the first real ones.

Not read yet: cloud sessions, chat apps, other agents and other computers.

## Rules

1. **Linear decides what a goal is.** Never keep a second list of goals. Linear is only read, never changed.
2. **One request, one row.** Every row has an id from its log, so reading a log twice changes nothing. `usage` is the one table every agent fills.
3. **Agents don't know about each other.** Nothing outside an agent's own file may depend on it. If one agent's log breaks, the others are still counted and the site shows a warning.
4. **Keep the facts, work out the rest.** Store what happened. Totals, projects and hours are worked out when asked, so a better rule also corrects the past.
5. **Counts, never conversations.** Logs are read in full, but only counts, times, titles, folders and names are stored.
6. **Data lives outside the code.** See `paths.py`. Keys live in the macOS Keychain.
7. **Only this computer.** The server listens on 127.0.0.1 and the page loads nothing from the internet.
8. **Show gaps.** Missing is shown as missing, never as 0.
9. **No dependencies until one earns its place.** The built-in Python is enough today, so setting it up is one command.

## Adding an agent

Drop one file into `pensieve/agents/`. It is found by itself, so nothing else has to change. `omp.py` is a short one to start from. The file needs:

- `NAME`: what the agent is called
- `LOGS`: where its logs are, starting from the home folder
- `scan(db, logs, machine)`: reads what is new, and returns how many lines it could not read. It must do nothing if the logs aren't there.
- `warnings(db)`, only if needed: a list of things the person should know

For each model request, `scan` fills these fields:

| Field | Meaning |
|---|---|
| `id` | The agent's name and its own id for the request, such as `codex:resp_1` |
| `tool`, `machine`, `model` | Who did the work, and where |
| `session`, `subagent` | The main session. Sub-agents count with the session that started them. |
| `ts`, `folder` | When, in seconds since 1970, and in which folder |
| `input`, `output`, `cache_read`, `cache_write` | Four separate counts. `input` leaves out the cached part, and `output` includes reasoning. |
| `origin` | Which copy wins when a log holds the same request twice |

Then it tells the tracker what happened in the conversation, with four functions from `common.py` that are the same for every agent:

| Function | When to call it |
|---|---|
| `you_sent` | For a message a person typed, never for one from a sub-agent or a script. Gives your time, and the issues you named. |
| `agent_said` | For the agent's text. Finds "Linear issue: ENG-42". |
| `agent_used` | For each tool the agent used. Counts connector calls, and finds changed issues. |
| `tool_answered` | For a tool's answer. Finds the number of a new issue. |

They only look at the text. None of it is saved. If the agent runs in its own app, add that app to `AGENT_APPS` in `worktime.py`, so that reading its answers counts too. After a change that needs old logs again, raise `VERSION` in `tracker.py`.

Every new agent needs a test with a small made-up log: a normal request, a repeated one, a sub-agent, a damaged line and the four things above. Never use a real log, because it holds private conversations.

## Known debts, in the order to pay them

1. **`tracker.py` still does too much.** Move the server into its own file. No change in behaviour, and the tests must stay the same.
2. **Tests run only by hand.** Run them on every pull request.
3. **Only `usage.db` has a version number.** Add one to the others before the first change to a table that people already have.
4. **`dashboard.html` is one large file.** Split it when two people start to get in each other's way, not before.
5. **Mac only.** Activity, Keychain and start at login use macOS. Token counting should come to other systems first.
