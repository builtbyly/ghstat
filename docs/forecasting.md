# Forecasting With ghstat

This guide is for engineers who want to use `ghstat forecast` to answer "when will this be done?" without first learning statistics. It explains what the command computes, how to read its table, and which choices change the answer.

## The Question It Answers

You have some number of pull requests still to merge, say 46. You want a date you can commit to, or the chance of meeting a date someone already gave you. `ghstat forecast` answers from one thing only: how many pull requests your team merged in each past week.

```bash
ghstat forecast 46                      # when will the next 46 PRs merge?
ghstat forecast --by 2027-03-12         # how many PRs merge by that date?
ghstat forecast 46 --by 2027-03-12      # what is the chance that 46 merge by that date?
```

## How It Works

The method is called a Monte Carlo simulation. The name sounds harder than the idea: replay the past weeks in a random order many times and count how long each replay takes.

Take a small example. In the last four full weeks the team merged 2, 0, 5 and 3 pull requests. Six are left.

1. Build one possible future by drawing past weeks at random, with replacement. Say the draws are 5, 0 and 2. After three weeks, 7 have merged, which covers the 6. This future finishes in **3 weeks**.
2. Build another future. The draws are 0, 2, 0 and 3, which makes 5 after four weeks, and then 2, which makes 7. This future finishes in **5 weeks**.
3. Repeat 10,000 times, then sort the 10,000 results from fastest to slowest.

The sorted list is the forecast. If 85% of the futures finish within 5 weeks, the table shows `chance% 85`, `weeks 5`. Each draw is a real week from your history, so the futures include the slow weeks, the holiday weeks and the good weeks in the proportion you actually had them.

ghstat uses only full weeks, Monday to Sunday, so the current week does not count as a slow one. Weeks with no merges count as zero; weeks before your synced data starts do not count at all.

## Why Not Divide by the Average?

Dividing the work by the average rate is the natural first estimate: at 5.4 pull requests a week, 46 take 8.5 weeks. That date is roughly the 50% answer, and you would miss it about half the time.

Think of a commute that takes 30 minutes on average. If you leave 30 minutes before every meeting, you are late about every other day, because the slow days run past the average. To be on time most days, you leave earlier: say 40 minutes before. A forecast works the same way. The 50% row is the average date, and the 85% row is the "leave 40 minutes early" date, the one to commit to.

The spread between 50% and 95% tells you how predictable the team is: a narrow spread means steady weeks, a wide one means some weeks merge much more than others.

## Reading the Output

```
Forecast: when the PRs are merged (from 2027-01-04)

 prs   chance%   weeks   done_by
 ──────────────────────────────────
  46        50       9   2027-03-07
  46        85      11   2027-03-21
  46        95      12   2027-03-28

history: 16 weeks from 2026-09-07, 0-14 a week, mean 5.4
```

The line above the table gives the answer in a sentence. For dates, it names the 50% and the 85% date: `46 PRs: 50% by 2027-03-07, 85% by 2027-03-21`. With counts and a deadline, it gives a verdict:

| Verdict | Chance of all the PRs by the deadline |
|---|---|
| On track | 85% or more |
| At risk | 50% to 84% |
| Off track | under 50% |

The verdict is in bold, never in color, because the words already say it. With `--format csv`, the answer goes to stderr, so the CSV on stdout stays parseable.

Under the table, ghstat says what the forecast rests on. A deadline counts whole weeks only: `--by` 17 days after the start gives 2 weeks, and ghstat notes that the last 3 days are left out. A forecast of a count also says that it assumes the work does not grow, which is the most common reason a forecast turns out late (see [What It Cannot Know](#what-it-cannot-know)).

Read each row of the table as a sentence: "There is an 85% chance that 46 pull requests are merged by 2027-03-21." `weeks` counts 7-day blocks from the start date, and `done_by` is the last day of the last block.

The `history` line says what the forecast rests on: how many full weeks, the slowest and busiest week, and the mean. Check it before you trust the table. In this example, one week merged 14 pull requests while the mean is 5.4, so that week shows up in about 1 of every 16 draws and pulls the fast futures in. Run `ghstat throughput` over the same period to find such a week and decide whether it can happen again.

The three modes produce different tables:

| Command | Each row says |
|---|---|
| `forecast 46` | at this chance, the 46 merge by this date |
| `forecast --by DATE` | at this chance, at least this many merge by the date |
| `forecast 46 --by DATE` | the chance that all 46 merge by the date |

The confidence levels come from `[stats] percentiles` in the config, 50, 85 and 95 by default.

## Choosing the Chance to Commit To

85% is a common level for a commitment: you miss it about one time in seven. Use 50% only for "what is the most likely date" and never as a promise. Use 95% when a miss is expensive, such as a date another team plans around.

## Choices That Change the Answer

**Count the remaining work in pull requests.** The forecast counts merged pull requests, so the number you give must also be pull requests. If the work is a list of tickets, `ghstat tickets` measures how many merged pull requests a ticket took. It reads the ticket key from each pull request's title or branch name, and it needs a `[tickets]` table in the config that says what a key looks like (see [Tickets](design.md#tickets)).

```
PRs per ticket (merged PRs, since 2026-09-07)
Per ticket: 3.1 PRs on average, 5.0 to be safe (p85)
No ticket: 12 of 130 merged PRs (9.2%)

 tickets   prs   mean   p50   p85   p95   no ticket   no ticket%
 ───────────────────────────────────────────────────────────────
      38   118    3.1   2.0   5.0   8.0          12          9.2
```

Multiply the remaining tickets by `mean`: 46 tickets × 3.1 PRs per ticket ≈ 143 PRs. The total for many tickets is a sum, and the few large tickets carry much of it, so the typical ticket (`p50`) undercounts: 46 × 2.0 = 92. For a safer count, or for a list of only a few tickets, where one large ticket changes the total, use `p85`: 46 × 5.0 = 230.

The ratio leans low in two ways, so check both before you trust it:

- A ticket that began before the period, or is still in progress, counts only the pull requests merged inside the period. Use a period several times longer than a ticket takes.
- Pull requests that name no ticket are outside the ratio, and the team will keep merging them beside the tickets. Divide by the share that does name a ticket: at 9.2% with no ticket, 143 / (1 − 0.092) ≈ 157 PRs.

Run `ghstat tickets` with the same `--scope` and `--area` as the forecast, so both describe the same people and the same kind of work.

**Match the history to the work.** The history comes from the same scope and area as the forecast. A forecast for gateway work should use `--area gateway` and the scope of the people who will do it, such as `--scope team`. Otherwise the rate includes work that does not compete for the same people. If the team is about to change focus, the history describes the old focus. For example, a team that spent a third of its time on the gateway merged about 2 gateway pull requests a week; if it now works only on the gateway, forecast without `--area` as well, which uses the team's whole pace, and treat the two results as the range. Then check after a few weeks with `ghstat throughput --area gateway` which one the team is following.

**Pick the history window.** `--since` and `--until` select the past weeks the forecast draws from. `--start` and `--by` set the future it simulates. An `--until` after today is an error, because those weeks have not happened yet; a deadline goes in `--by`. Use 8 to 10 full weeks or more; with fewer, ghstat warns that the forecast is rough. Leave out periods that no longer describe the team, such as weeks before someone joined or left.

```
  ─────── past ────────── today ────────── future ──────▶
  --since ······· --until   │   --start ·········· --by
  the weeks it learns from  │   the weeks it plays out
```

**Start after a known break.** `--start 2027-01-11` begins the future after the holidays, so the holiday weeks do not count against the deadline. The history still ends today.

## What It Cannot Know

The forecast assumes the coming weeks look like the past ones: the same people, the same kind of work, the same size of pull requests. It does not know about the following, so adjust or re-run when they change:

- Work that grows. If 46 becomes 60 next week, forecast again with 60.
- Pull requests split or combined differently from before.
- Vacations, on-call duty or other projects that the history did not have.
- Dependencies on other teams that stall the work.

Re-run the forecast every week or two with the current count. The dates should settle as the work progresses; a date that keeps moving out means the work is growing or the pace has dropped.

## See Also

- `ghstat help forecast`: the short version in the terminal.
- `ghstat forecast --help`: all options.
- `ghstat throughput`: the weekly merges the forecast draws from.
- `ghstat tickets`: pull requests per ticket, to turn a list of tickets into a number of pull requests.
