# Manual

Tokens and time per Linear project, issue and day, from the coding agent logs and your activity on this Mac, plus Garmin health data. Needs a Mac and its built-in Python 3. Run the commands below in the `pensieve` folder. Nothing is sent from this Mac except the requests that fetch your own Garmin and Linear data. Session and issue titles are stored; what was said in a conversation is not.

## Use

    python3 setup.py                                # which agents are here and connected
    python3 tracker.py report --by linear           # by Linear project
    python3 tracker.py report --days 7              # by folder project
    python3 tracker.py report --by day,project
    python3 tracker.py time --days 7                # your hours by Linear project
    python3 tracker.py serve                        # rescans every 10 s, serves the dashboard

`--by` takes any mix of linear, project, day, model, tool, machine, folder and session.

The site's data is also there as JSON, at `http://127.0.0.1:4777`:

- `/api/day?date=2026-12-31`: everything about one day
- `/api/calendar?from=2026-12-01&to=2026-12-31`: one short record per day
- `/api/project?id=PROJECT_ID&from=2026-12-01`, `/api/issue?id=ENG-42`, `/api/session?id=SESSION_ID`
- `/api/attention`: every open project with its progress, milestones and what needs attention
- `/api/calls?from=2026-12-01`: calls to connectors and the web, per service, action, day and project
- `/api/usage?by=day,project&from=2026-12-29&to=2026-12-30`: tokens, by any mix
- `/api/health`: last scan, sync states, errors and anything not counted

## Dashboard

Open http://127.0.0.1:4777/. It works only on this Mac.

    python3 tracker.py login-on     # run in the background now, at every login, and again if it stops
    python3 tracker.py login-off    # stop, and no longer start at login

Run `login-on` again if you move the code folder. After changing the code, run it again too, so the new version is used. Problems are written to `~/Library/Logs/personal-tracker.log`. To run it in a Terminal instead, use `login-off`, then `serve`.

- **Today** and **Calendar**: select a date for its report: your time, tokens, hour by hour, projects, issues, sessions, sleep and energy, and what was completed or due in Linear.
- **Projects**: every Linear project. Select one for its time, tokens, issues with their sessions, and all sessions. The search box finds projects and issues.
- **Connectors**: how often the agents called outside services such as Linear, Gmail or Firecrawl. The calendar, projects and sessions show the same calls.
- **Guide**: the user manual, 6 short chapters. The `?` next to a word opens a short explanation. Its texts are in `dashboard.html`, under `TERMS` and `CHAPTERS`.
- **An issue** lists the sessions that worked on it. **A session** has its details, its issues and the command to reopen it.
- The open page refreshes every 15 seconds. Tokens and time are counted every 10 seconds, Linear is checked every 5 minutes and Garmin every 15. "Sync now" does all of it at once. "Updated ..." next to it shows when each was last checked, and any problem.
- "Your usual day" is the middle value of the 30 days before, leaving out empty days. It appears once there are 5 such days.
- On a day's page each project gets its own colour, because many share one in Linear. Elsewhere projects have their Linear colour.
- Days without watch data are left empty, never shown as 0.
- **Hour by hour** has one row per project: a thick bar for your time and a thin one for its agents, thicker when several run at once. The sentence above it sets the agents' hours against the clock.
- **Issues worked on** folds away issues that a session only updated along with more than 5 others. The limit is `BULK` in `tracker.py`.
- **Needs attention** is on Today, on Projects and on the project's own page. See below.
- A project's **Result** is its finished issues in Linear. It knows nothing about money or customers.
- The page is `dashboard.html`. It loads nothing from the internet and can only talk to this server. Its pictures and music are in `pensieve/art`, and the guide's "Data and problems" chapter credits them.
- Music starts softly with your first click, unless you stopped it before. The note at the top has the volume and lets you choose your own song, which stays in the browser.

## What needs attention

Worked out from Linear each time the page opens. Nothing is saved, and projects that are finished, cancelled or paused are left out.

| Shown as | When |
|---|---|
| Late | The project, a milestone or an open issue is past its date |
| Soon | The project or a milestone is due within 7 days, Linear says "at risk" or "off track", or nobody worked on a started project for more than 7 days |
| Without a plan | No issues, no milestone, no issues in the next milestone, no date on it, or everything is finished |

- Late comes before soon. Within each, the project with the most reasons comes first. Projects without a plan are sorted by your time in the last 7 days.
- To clear a reason, change it in Linear. It disappears after the next sync.
- The two limits are `SOON` and `QUIET` in `attention.py`.

## Time

Each moment counts for one project at most, so the total is never more than the time that passed. The first of these that fits wins:

1. **Set by hand.** The "Working on" switch on Today, or a change under "See or correct your time" on a day. The switch stops by itself after 4 hours, in case you forget it. It counts even when you are away from the Mac.
2. **Around your messages to a coding agent:** Claude Code, OMP, OpenCode or Codex. The time between two messages goes to the project of the second one. A gap of more than 10 minutes is a break. During a break, only time with that agent in front counts, for the nearest message up to 30 minutes away.
3. **Other activity on this Mac.** It is counted as "Not assigned". Give it to a project under "See or correct your time".

- Away: no key or mouse for 3 minutes, the screen locked, or the Mac asleep. Away time starts at the last key or mouse, and only the switch counts it. Watching or listening without touching the Mac therefore needs the switch.
- Before Mac activity was recorded, only messages are known. Short gaps then count in full, and a message after a break counts as 2 minutes.
- A message sent from another device while this Mac is idle still counts.
- The agent is in front when the Claude app or T3 Code is, for Claude Code. For the others it is T3 Code, their own app or a terminal. The lists are `CLAUDE_APPS` and `AGENT_APPS` in `worktime.py`.
- "Agents worked" is how long the agents were busy, with pauses over 5 minutes left out. It is separate from your time, and sessions that run together each count.
- Recorded every 10 seconds: the name of the app in front, and how long since the last key or mouse. Never window titles, websites or what you type. It needs no macOS permission. `--activity-every 0` turns it off.
- "Back to automatic" removes what you set by hand and goes back to rules 2 and 3.
- The limits are at the top of `worktime.py`. Changing them recounts the past too, except the 3 minutes for being away.
- `http://127.0.0.1:4777/api/time?from=2026-12-22` has seconds per day and project; `/api/time/day?date=2026-12-31` has one day's blocks.
- Not covered: other computers and calendar meetings.

## Linear projects

Every new Claude Code session on this Mac asks which Linear project it is for. The answer is saved by session ID with the project's Linear ID, and all of that session's tokens count there, past ones included.

- The hook and its data are in `~/.claude/linear-project/`. `python3 setup.py on` connects the agents on this Mac, and `python3 setup.py off` stops the question again. See [setup.md](setup.md) and [hooks/README.md](../hooks/README.md).
- OMP and OpenCode ask when you send a session's first message, in a list you can type to search. OMP waits for your answer; OpenCode keeps working meanwhile. Esc skips the question.
- Codex has no question list, so a Mac window asks, for up to 2 minutes. Codex runs it only after you choose "Trust all and continue" once, when it says "Hooks need review".
- One-off runs (`omp -p`, `opencode run`, `codex exec`) and sub-agents don't ask.
- The questions are in `~/.omp/agent/extensions/linear-project.ts`, `~/.config/opencode/plugins/linear-project/` and `~/.codex/hooks.json`. Delete one to stop that agent asking.
- To change an answer, or fill in a skipped one, use the list next to the session on any page. "Use ..." suggests the project that most of its issues are in.
- Or in a Terminal: `python3 ~/.claude/linear-project/hook.py set SESSION_ID P-ENG-12`. Session IDs are in `report --by session`.
- "Not assigned" means a session was never answered, or began before the hook. "No project" means you picked that.
- The list of projects comes from Linear, so a project you add or rename there shows up in the next question. That needs a Linear key; without one, the saved copy is used, and Claude adds a project you name that isn't in it.

## Linear issues and their sessions

A session is linked to an issue when, in that session:

1. The agent created, updated or commented on the issue in Linear.
2. You typed the issue's number. A message with more than 5 numbers is taken as a list and skipped.
3. The agent wrote "Linear issue: ENG-42". New Claude Code and Codex sessions are asked to do that when your request clearly fits an open issue of the project you chose.
4. You linked it yourself, on the session's page. You can also remove any link there.

- A session that worked on several issues counts whole for each of them, because the logs don't say which tokens were for which. So issues can't be added up; projects can.
- This works the same for Claude Code, OMP, OpenCode and Codex.
- Older sessions are linked by rules 1 and 2 only.

### Keeping Linear up to date

    python3 linear.py key --clipboard   # copy the key on Linear's page, then run this
    python3 linear.py key               # or paste it in private
    python3 linear.py sync              # fetch now
    python3 linear.py key --remove      # delete the key from this Mac

Make the key at https://linear.app/settings/account/security, with "Read" as its only permission. It is kept in the macOS Keychain, like Garmin's, and Linear is only ever read. Without a key, the site uses the last saved copy, if there is one.

- Fetched: names, descriptions, states, dates and progress of projects; titles, states and dates of issues. Not fetched: issue descriptions and comments.
- Changes are fetched every 5 minutes, and everything once a day, which also drops deleted issues. `--linear-every MINUTES` changes that; 0 turns it off.
- The codes like P-ENG-12 aren't in Linear's API, so projects made later show no code.

## Folder projects

A folder's project is the first of these that fits:

1. A path listed in your `projects.json`. The longest match wins.
2. Scratch sessions, grouped as "Scratch (no project)".
3. Its git repository.
4. The first folder under a "container" such as `~/Code`, or under the home folder.

Copy `projects.example.json` to `projects.json` in the data folder, and edit it to merge or rename projects. Past data follows the change.

## How tokens are counted

- Claude Code logs the same request several times. Each request is counted once.
- Claude Code also makes calls it doesn't log. `background` is that part: its own session total minus the logged requests. The amount is exact when the session total is written, but the split across days and folders is an estimate.
- A session with no total yet shows no background tokens until Claude Code writes one.
- If a forked session's parent kept running after the fork, the fork's background part can be slightly low.
- Days are in local time.
- Counted: Claude Code, OMP, OpenCode and Codex. Copied messages in a forked session count once, and sub-agents count with the session that started them.
- T3 Code runs these other agents, so its tokens are already in their logs. Its sessions are shown as "... in T3 Code" and never added again.
- OMP doesn't log the short test questions it sends to a model it hasn't used before, so those are missing.
- Codex's own window sent one extra request in testing that it didn't log, so its total can be slightly low.
- Codex is read from its per-request records. Older Codex versions didn't write them; such sessions are reported, not counted.
- If one agent's logs can't be read, `scan`, `/api/health` and the dashboard say so, and the others are still counted.

## Connector calls

- Every use of a connector (MCP) tool in the logs of Claude Code, OMP, OpenCode and Codex is one call, and so is every web search or web page an agent opens itself. A call can fetch several pages, so it isn't the service's own billing count.
- Tools of the Claude app and this Mac, such as its browser and terminal, are only counted as `local`. The list is `LOCAL` in `calls.py`.
- Only the service, the tool's name, the time and the session are stored, never what was sent or returned.
- A forked session repeats its parent's calls; they count once, for the parent.
- OpenCode doesn't mark which tools are connectors. Its calls count for the services in `KNOWN` in `calls.py`; add others there.
- Calls by OMP, OpenCode and Codex were tested with made-up logs only, because there were no real ones yet.

## Garmin health data

    python3 garmin.py key --clipboard   # copy the key on Garmin's page, then run this
    python3 garmin.py key       # or paste your key in private; it is checked, saved, and the first sync runs
    python3 garmin.py sync      # fetch what is new now
    python3 garmin.py status    # last sync and errors, without health values

Make the key at https://connect.garmin.com/app/settings/personalApiToken. It expires after the time you pick there. Garmin allows one key per account, so delete the old one there first, then make a new one and run `key` again.

- `serve` syncs every 15 minutes once a key is saved. Change it with `--garmin-every MINUTES`; 0 turns it off.
- `http://127.0.0.1:4777/api/garmin?from=2026-12-01&to=2026-12-31`: values per day, activities, and sync state
- `http://127.0.0.1:4777/api/garmin/day?date=2026-12-31`: heart rate and Body Battery through one day
- `watch_data_until` in a day shows how far the watch's data goes. Garmin only has what the watch has sent to the Garmin Connect app.
- Fetched: daily summary (steps, calories, stress, Body Battery, heart rate, breathing, SpO2), sleep, HRV, VO2 max, weight, fitness age, activities, and heart rate and Body Battery through the day. Not fetched: food, women's health and activity files.
- The first sync goes back 90 days, and 14 days for heart rate through the day. `sync --days 365` goes further back; it makes one request per day, so allow a few minutes.
- The key is kept in the macOS Keychain, not in a file. Programs you run on this Mac can still ask the Keychain for it. `garmin.py key --remove` deletes it here; revoke it on Garmin's page to cancel it everywhere.
- Garmin's 24-hour access token is kept in memory only. Requests go only to Garmin, through macOS's `curl`, because Garmin needs TLS 1.3 and macOS's Python doesn't have it.

## Files

Your data is in `~/Library/Application Support/Pensieve/`, outside the code, so git can't upload it. Set `PENSIEVE_DATA` to use another folder.

- `health.db`: Garmin's answers as received, including activity locations. Only your user account can read the file.
- `body.json`: body measurements you take by hand, in cm and kg, shown on Health. It can't be rebuilt from anywhere else, so keep it, and never upload it. Add it yourself: a list of records, each with a `day`.
- `usage.db`: the history. Keep it: it still has the counts after the agents delete old logs.
- `time.db`: app activity and what you set by hand. It can't be rebuilt from anywhere else, so keep it.
- `~/.claude/linear-project/`: `sessions.jsonl` has each session's project and `issues.jsonl` the links you set by hand; keep both. `linear.json` and `projects.json` are copies from Linear.
- `tests/`: run with `python3 -m unittest discover tests` from the top folder. They use a pretend Garmin and Linear, and never your keys.
