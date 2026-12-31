# Taking part

1. **Say what you want to change.** Open an issue first, unless the change is small.
2. **Work on a branch.** Team members use a branch in this repo; everyone else uses a fork.
3. **Keep it small.** One change per pull request, so it can be read in a few minutes.
4. **Run the tests** from the top folder: `python3 -m unittest discover tests`
5. **Open a pull request.** Say what changed, why, and how you checked it. For the site, add a picture made with invented data.
6. **Wait for the review.** The maintainer approves every change before it reaches `main`.

## A change fits if

- it helps someone see what a goal takes or gives back, or helps them stop something
- it follows the rules in the [architecture](docs/architecture.md)
- it has a test, if it changes a number

## Never add

- real logs, databases, health data, Linear records or keys, not even in tests or pictures
- anything that sends data off the computer
- leaderboards, or scores that compare people

If a key or private data does slip in, treat the key as stolen and replace it first. Deleting the commit isn't enough.

## Working with an AI agent

That's welcome. [AGENTS.md](AGENTS.md) tells it the rules. You are responsible for what you send, so read it first.
