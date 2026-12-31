# Theory of change

Why Pensieve exists, what has to be true for it to work, and how we will know if it doesn't.

## In one paragraph

AI agents now do much of a founder's work, so a founder really spends three things: hours, tokens and energy. Pensieve records all three by itself and ties them to the goals already kept in Linear. Once a week, that record should answer one question: **which goal gives the most back for what I put in, and what should I stop?** Then you double down.

## The problem

- Work is spread over many agents, sessions and projects, and each tool shows only its own usage.
- Agent bills are per account, not per goal. "How much did I use?" is easy to answer. "What did it get me?" is not.
- Busy feels like progress. It is easy to give the most hours and tokens to the second to tenth most important thing.

## What we believe

Each belief has the evidence we know of, and what would change our mind.

### 1. Agents become the way work gets done

Every other tool is one call away from an agent, so the agent's log is the best single record of the work.

- **Evidence:** on OpenRouter, a service that passes requests to many AI models, the input read per token written went from 11.5 to 45.7 during 2026. For traffic that looks like agents it was 94, and for people about 8. [1]
- **We would change our mind if** most of the work moved to tools that leave no log we can read.

### 2. Token use keeps growing, and much of it moves to cheaper models

Cheap inference and open models, many of them from China, will take a growing share from the American frontier models.

- **Evidence for:** open-weight models went from 31% to 78% of OpenRouter's tokens between December 2025 and November 2026, and Chinese labs made 83% of those open-weight tokens. [1] The price of a given level of performance has fallen about 13 times a year since 2023. [2]
- **Evidence against:** closed models still took nearly three quarters of the money spent there. [1] So far the volume has moved much more than the spending. OpenRouter is also only one part of the market.
- **What it means for us:** never depend on one agent, model or provider.

### 3. Tokens are a better currency than money, if you use an exchange rate

Prices fall and subscriptions hide them, so money says little about effort. Tokens show how much machine work a goal received.

But one token is not always worth the same. Re-reading saved context is far cheaper than writing new text, and a token from a small model isn't one from a large model. So:

- always show the kind of token (new input, output, saved context) and the model beside the total
- never compare two goals by raw totals alone
- show the money too once we have a price list, as a second view

### 4. Spending more tokens is good only where they give something back

"Tokenmaxxing" means using as many tokens as you can. As a target on its own, it fails. Meta closed its internal leaderboard and Amazon retired its dashboard. [3] Google's DORA research team calls the raw count "purely a measure of input" that is easy to game. [4]

Our version: **maximise what comes back, then spend as many tokens as you can on the goals that give the most back.**

### 5. The scarce things are attention and energy

Tokens can be bought. Hours and sleep can't. A week of record token use on poor sleep is not a win, so health sits next to the other two.

## How the change happens

```mermaid
flowchart LR
  A["Agent logs, Mac activity,<br/>watch, Linear"] --> B["One record of hours,<br/>tokens and energy"]
  B --> C["Tied to a goal<br/>and its result"]
  C --> D["Weekly decision:<br/>double down, keep or stop"]
  D --> E["More goes to<br/>what works"]
  E --> F["The main goal<br/>moves faster"]
```

| Step | What must be true | Today |
|---|---|---|
| Record | It happens by itself and the numbers can be trusted | Working |
| Tie to a goal | Nearly every session has a Linear project | Working: agents ask at the start |
| Tie to a result | Each goal has a result we can count | **Missing** |
| Decide | Someone looks every week and stops something | **Missing** |
| Shift | The next week's hours and tokens really change | Can be seen in the calendar |

The first half is built. The second half is where the value is.

## What "gives the most back" means

There is no honest single score, so we start simple:

1. **A result per goal, set by you.** One line and one number in Linear, such as "10 paying users" or "application accepted".
2. **Progress on it each week:** moved, didn't move, or finished.
3. **What it took:** hours, output tokens and total tokens for that goal in the same week.

Finished issues are a helpful second signal, never the target, because small issues are easy to make. Research and long bets give nothing back for weeks, so a goal can be marked as a bet with an end date.

## Principles

We borrow from people who have thought about this longer.

| Principle | From | In Pensieve |
|---|---|---|
| Subtraction | [HF0](https://www.hf0.com/thesis), a residency that gives founders 12 weeks with distractions removed | One question per session, everything else automatic. Each feature must help you stop something. |
| One goal, a daily scoreboard | [The 4 Disciplines of Execution](https://www.franklincovey.com/the-4-disciplines/discipline-3-scoreboard/) | Today fits on one page |
| Pair every measure with one that checks it | Andy Grove | Tokens with results, hours with sleep |
| Your data stays with you | [Local-first software](https://www.inkandswitch.com/essay/local-first/) | Everything stays on your computer |
| Honest gaps | Our own | A minute counts once, and missing data is shown as missing |

HF0 is an inspiration. It has no connection to this project.

## Why not just use a token counter?

Good ones exist. [ccusage](https://github.com/ccusage/ccusage) and [tokscale](https://github.com/junhoyeo/tokscale) read many more agents than we do, and they are the better choice if you only want usage. Pensieve adds the goal, your own time and your energy, and next the result. We should learn from their work on reading logs, and reuse it where the licence allows.

## How we will know it works

After 12 weeks of use:

- at least 95% of tokens belong to a goal
- every active goal has a result, checked weekly
- at least one goal was stopped or paused because of what the record showed
- the most important goal gets a larger share of hours than in week 1
- keeping the record takes less than a minute a day

If nobody stops or moves anything because of Pensieve in 12 weeks, the theory is wrong, however good the charts look.

## What could go wrong

- **Chasing the number.** People feed whatever is counted. So there are no leaderboards, no scores for people, and results come first.
- **Wrong numbers.** Agents change their log formats without notice. Each one is read separately, and a problem is shown, never hidden.
- **Gaps.** Cloud sessions, chat apps and other computers aren't counted yet. The site has to say so.
- **Privacy.** Agent logs hold private conversations. We read them on your own computer and keep counts, times and titles, never what was said.

## What comes next

1. **Results:** one result per goal, and a weekly page that asks what to stop.
2. **One main goal** at the top of Today, with its share of your hours.
3. **More agents,** each in its own file, so anyone can add one.
4. **An exchange rate:** a price list per model, so cheap and expensive tokens can be compared.
5. **More than one computer,** without a cloud account.

Nothing else until the first two work. That is subtraction applied to ourselves.

## Sources

1. OpenRouter, [State of AI 2026](https://openrouter.ai/state-of-ai/2026), December 2025 to November 2026. Covers OpenRouter's own traffic only.
2. Epoch AI, [The plunging price of thought](https://epoch.ai/publications/the-plunging-price-of-thought), September 2026. The fall slows to about 4.7 times a year two years after a model level first appears.
3. LeadDev, [The tokenmaxxing hype didn't last long](https://leaddev.com/reporting/the-tokenmaxxing-hype-didnt-last-long), August 2026.
4. DORA, [Finding balance in the era of tokenmaxxing](https://dora.dev/insights/finding-balance-in-the-era-of-tokenmaxxing/), June 2026.
