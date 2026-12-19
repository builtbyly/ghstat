# ghstat Design

**Status:** Version 1 implemented; this document is kept current with the code
**Date:** 2026-12-13, last updated 2026-12-14

This document records what ghstat measures and why each choice was made. For where the code lives, read [architecture.md](architecture.md); for the tests, [testing.md](testing.md); for how output looks, [cli-conventions.md](cli-conventions.md).

## Purpose

`ghstat` is a command-line tool that measures how pull requests move through review on GitHub. Its numbers serve three uses: finding where work waits, checking whether a process change helped, and grounding estimates in observed throughput.

The first user is one engineer looking at their own pull requests. The next is their team, and later possibly the product unit and other product units. Version 1 builds only what the first two need, and the configuration model (scopes, described below) leaves room for the larger audiences without code changes.

A graphical UI is out of scope for version 1. A later UI reads the same DuckDB database or the JSON output of the commands.

## Architecture

The tool works in two stages:

1. `ghstat sync` fetches pull request data from the GitHub GraphQL API and stores it in a local DuckDB database.
2. The analysis commands read only from that database. They run offline, return quickly, and use no GitHub rate limit.

### Stack

| Concern | Choice |
|---|---|
| Language and packaging | Python, managed with `uv`, installed with `uv tool install` |
| CLI framework | Typer |
| GitHub access | httpx against GraphQL |
| Storage | DuckDB |
| Terminal output | Rich |
| Tests | pytest |

### GitHub Authentication

`ghstat` reads the token of the existing GitHub CLI login once, through `gh auth token`, and sends the GraphQL requests from Python. The user creates no separate token. Sending requests from Python, instead of running `gh api graphql` for every request, keeps pagination, retries and rate-limit handling in one place and lets tests replace GitHub with recorded responses.

If `gh` is not installed or not logged in, `ghstat sync` stops and tells the user to run `gh auth login`.

### Storage

The database is a DuckDB file at `~/.local/share/ghstat/ghstat.duckdb`, and a command-line flag overrides the path. One database holds all scopes.

DuckDB is an embedded analytical database, and the analysis commands are analytical queries:

- `quantile_cont` computes the `p50`, `p85` and `p95` columns in SQL. SQLite, the alternative considered, has no percentile function.
- `date_trunc` and window functions compute weekly throughput and WIP over time in one query each.
- The JSON functions query the stored raw responses, so some new metrics need no schema change.
- Streamlit, notebooks, polars and DuckDB-WASM read DuckDB files, which serves the later UI.

Data volume did not decide the choice: a few thousand pull requests fit either database. Working-hours durations depend on the configuration, so Python computes them in both cases and passes them to the query.

DuckDB allows one writing process per file, and while `ghstat sync` writes, no other process can open the file. Analysis commands therefore open the database read-only and retry while a sync holds the lock. SQLite in WAL mode would let readers continue during a write. That matters only when a UI stays open during a sync, so it does not outweigh the analytical functions.

The database stores two forms of each pull request:

- normalized tables of pull requests, events, reviews, commits and changed files, which the analysis commands query
- the raw GraphQL response, so that a new event type or metric can be derived again without a full fetch from GitHub

The raw responses take a few MB per repository and year.

## Configuration

The configuration file is `~/.config/ghstat/config.toml`. TOML needs no extra dependency (`tomllib` is in the standard library), and the configuration is flat enough that YAML's nesting gives no advantage.

### Scopes

A scope is a named set of repositories, plus an optional team. Every command accepts `--scope NAME`, or `--repo owner/name` for an ad hoc run. `default_scope` names the scope that applies when neither flag is given.

A team is defined by GitHub logins (`members`), by a GitHub team slug (`github_team`), or by both. The slug keeps membership current, and the explicit list covers a team that does not match a GitHub team. A scope without a team covers the pull requests of all authors in its repositories.

Scopes are the extension point for larger audiences: a team or a product unit becomes another scope.

### Areas

An area is a named part of a repository, given by path globs, such as the gateway and the worker of one service. A pull request belongs to an area when one of its changed files matches, not counting the files that match `size.ignore_globs`, so a lock-file update does not place it anywhere. `--area NAME` keeps only the pull requests of that area, and `--group-by area` splits the rows. With `--group-by area`, a pull request that touches two areas counts in both, and one that touches none counts under `other`.

### Tickets

A ticket is the unit a team plans in, such as a Jira issue, and one ticket often takes several pull requests. `[tickets] pattern` is a regular expression that says what a ticket key looks like: `'[A-Z][A-Z0-9]+-[0-9]+'` finds Jira keys such as `ABC-123`. The ticket of a pull request is the first match in its title, or else the first match in its branch name. Keys are compared in upper case, so `abc-123` and `ABC-123` are one ticket. The pattern itself is case-sensitive: start it with `(?i)` to find `abc-123` in a branch name.

The pattern lives in the configuration so that this repository names no project. A pattern that names the projects, such as `'(?:ABC|XYZ)-[0-9]+'`, avoids false matches such as `UTF-8` or `SHA-256` in a title.

Without a `[tickets]` table the feature is off: `ghstat prs` has no `ticket` column, and `ghstat tickets` and `--group-by ticket` stop with an error that shows the key to add. The ticket is derived when a report runs and is not stored, so a changed pattern applies to the data already synced.

### Example

```toml
default_scope = "me"

[working_hours]
timezone = "Europe/Amsterdam"
days = ["mon", "tue", "wed", "thu", "fri"]
start = "09:00"
end = "18:00"
holidays = ["2026-12-25", "2026-12-26"]

[exclude]
logins = ["some-pipeline-bot"]   # added to the built-in bot list

[size]
ignore_globs = ["**/*.lock", "**/generated/**", "**/fixtures/**"]
thresholds = { xs = 10, s = 50, m = 250, l = 1000 }

[stats]
percentiles = [50, 85, 95]

[phases.open_to_merge]
from = "opened"
to = "merged"

[areas]
gateway = ["services/gateway/**"]
worker = ["services/worker/**"]

[tickets]
pattern = "[A-Z][A-Z0-9]+-[0-9]+"   # a Jira key, such as ABC-123

[scopes.me]
repos = ["acme/backend"]
members = ["alice"]

[scopes.team]
repos = [
  "acme/backend",
  "acme/frontend",
]
github_team = "acme/platform"
```

## Sync

`ghstat sync [--scope NAME] [--since VALUE]` fetches or updates the data of a scope.

`--since` accepts:

- a date, for example `2026-01-01`
- a relative period in days or weeks, for example `90d` or `6w`
- a preset: `3m`, `6m`, `12m` or `1y`

The first sync of a repository defaults to `12m`. Later syncs fetch only the pull requests that GitHub updated after the previous sync.

A sync first lists the pull requests updated in the window, with only their dates and state, and then fetches the full details of those that were active in the window: open, or created, merged or closed in it. A bulk action on a repository can mark thousands of old pull requests as updated, and none of them changes a number in the window. Details that are already stored with the same update time are not fetched again. Detail requests run four at a time, and a progress bar shows the count and the time remaining.

The sync stores the branch name of each pull request, which `[tickets]` searches for a ticket key. Pull requests synced by a version that did not store it have none, so a report that uses tickets searches only their titles and prints a warning with the command to run, `ghstat sync --since DATE`. If the configuration has a `[tickets]` table, that sync fetches the pull requests without a stored branch name again, even when nothing else about them changed.

## Data Model

### Events

The sync stores each pull request as a list of timestamped events:

| Event | Meaning |
|---|---|
| `first_commit` | Author date of the earliest commit in the pull request |
| `opened` | Pull request created |
| `ready_for_review` | Draft marked ready, or `opened` for a pull request that was never a draft |
| `converted_to_draft` | Ready pull request turned back into a draft |
| `review_requested` | Review requested from a person or team |
| `first_review` | First review submitted by someone other than the author |
| `changes_requested` | Review with the state "changes requested" |
| `approved` | Review with the state "approved" |
| `merged` | Pull request merged |
| `closed` | Pull request closed without a merge |

### Phases

A phase is the duration between two events. `ghstat` ships four preset phases:

| Phase | From | To |
|---|---|---|
| `coding` | `first_commit` | first `ready_for_review` |
| `pickup` | first `ready_for_review` | `first_review` |
| `review` | `first_review` | last `approved` before `merged` |
| `merge` | last `approved` before `merged` | `merged` |

Users define other phases ad hoc with `--from EVENT --to EVENT`, or as named phases in the configuration.

Time in draft counts as coding. If a pull request goes back to draft after it was ready, the time from `converted_to_draft` to the next `ready_for_review` is subtracted from `pickup` and `review` and added to `coding`. Reviewers are not charged for time in which the author took the pull request back.

### Review Rounds

The number of review rounds of a pull request is the number of submitted reviews that send work back to the author: a review counts when its state is "changes requested", when the author pushes after it (before the next review or the merge), or both. A review counts once, so a "changes requested" review followed by a fix push is one round. Reviews by the author and by bots do not count. The count shows how many times a pull request went back and forth between author and reviewers.

### Stacked Pull Requests

A pull request whose base branch is not the default branch of its repository is tagged as stacked. A stacked pull request waits on its parent, and that wait would look like a slow pickup. The `pickup` and `review` phases leave stacked pull requests out by default, and `--include-stacked` keeps them.

### Size

The size of a pull request is lines added plus lines deleted, without the files that match `size.ignore_globs`. Buckets:

| Bucket | Lines changed |
|---|---|
| XS | fewer than 10 |
| S | fewer than 50 |
| M | fewer than 250 |
| L | fewer than 1000 |
| XL | 1000 or more |

The thresholds are configurable.

### Exclusions

Pull requests authored by bots are excluded by default: accounts of type `Bot`, plus known automation accounts such as dependabot and renovate. `exclude.logins` adds more accounts.

## Time Measurement

`ghstat` stores raw UTC timestamps and computes durations at query time.

Durations count working hours by default: the days, hours and holidays in `[working_hours]`, in the configured time zone. A pull request opened on Friday at 17:00 and reviewed on Monday at 09:00 has a pickup of one working hour, against 64 hours of calendar time. `--calendar` switches every duration to calendar time.

Version 1 uses one time zone per configuration. Per-person time zones wait until a team spans several continents.

## Statistics

Every duration metric reports the same five columns:

| Column | Answers | Use |
|---|---|---|
| `n` | How many pull requests the row covers | Judging whether the row is trustworthy |
| `mean` | Total time divided by the count | Capacity planning; Little's law uses the mean |
| `p50` | Time of a typical pull request | Describing normal flow |
| `p85` | Time that 85% of pull requests stay within | Commitments to others |
| `p95` | Time of the slowest pull requests | Finding outliers |

A large gap between `mean` and `p50` means that a few pull requests take much longer than the rest.

In a color terminal, a row with an `n` below 5 is dimmed, and a note under the table says why. Plain text, CSV and JSON keep every row as it is, because `n` carries the same meaning there.

The percentiles are configurable under `[stats] percentiles`, with up to four values, and the columns take their names: `[50, 80, 95]` gives `p50`, `p80` and `p95`. The default, 50, 85 and 95, follows the flow-metrics convention, in which 85% is the usual level for a service level expectation. Other tools often use p75, p80 or p90, so numbers compare only between reports that use the same percentiles. With few pull requests in a row, the upper percentiles rest on the slowest one or two of them.

`--group-by week|repo|size|author|area|ticket` splits the rows of a command. With `--group-by ticket`, pull requests that name no ticket count under `none`.

## Commands

| Command | Output |
|---|---|
| `ghstat sync` | Fetches or updates the data of a scope |
| `ghstat cycle-time` | One row per phase (`coding`, `pickup`, `review`, `merge`, total) with the five statistics columns, plus review rounds |
| `ghstat throughput` | Pull requests merged per week, and open pull requests (WIP) over time |
| `ghstat reviewers` | Reviews per person, pickup time per reviewer, and the share of reviews done by the most active reviewers |
| `ghstat size` | Phase durations by size bucket |
| `ghstat forecast` | When N more pull requests merge, how many merge by a date, or the chance of both, from the weekly merges of the period |
| `ghstat prs` | Individual pull requests, for example `ghstat prs --slowest pickup --top 10`; with `[tickets]`, a `ticket` column |
| `ghstat tickets` | Merged pull requests per ticket: the number of tickets, the mean and the percentiles, and the share of merged pull requests that name no ticket |
| `ghstat config` | The resolved scopes, teams, areas, phases, working hours and ticket pattern |

`ghstat prs` is the drill-down: when an aggregate looks wrong, it lists the pull requests behind it.

### Forecast

`ghstat forecast` is a Monte Carlo simulation over weekly throughput. It takes the merges of each full week of the period, then builds 10,000 futures in which every week gets the count of a randomly picked past week. Three questions use it:

- `ghstat forecast 46 62`: by which date the next 46 pull requests merge, and the next 62, at each configured percentile as the confidence level.
- `ghstat forecast --by 2027-03-12`: how many pull requests merge by that date.
- `ghstat forecast 46 --by 2027-03-12`: the share of futures that merge 46 by that date.

`--start` sets the first day of the forecast, so a known break such as the holidays stays out. Only full weeks inside both the period and the synced data count as history: a partial week, or a week before the synced data, would read as a slow week. The simulation uses a fixed seed, so the same data gives the same answer. It assumes that the future resembles the history, and it says so, with the number of weeks of history, under the table, along with the days a `--by` date leaves out past the last whole week and, for a count, that the work is assumed not to grow.

Above the table, one line gives the answer: the 50% and the 85% date for each count, the count that is 85% sure by a deadline, or, with both, a verdict for the deadline: On track at an 85% chance or more, At risk from 50%, Off track below. The verdict is bold, never colored.

A forecast replaces dividing the remaining work by the average rate. That division gives the 50% answer, so half the futures take longer; the forecast says how much longer.

Throughput, WIP and cycle time relate through Little's law: average cycle time equals average WIP divided by average throughput. A cycle time that grows while throughput stays flat points to too much work in progress.

### PRs per Ticket

`ghstat tickets` answers how many pull requests a ticket takes. That ratio turns a list of tickets into the number of pull requests that `ghstat forecast` needs. The command takes the pull requests of the scope that merged in the period and groups them by [ticket](#tickets). Its one row holds:

| Column | Meaning |
|---|---|
| `tickets` | Tickets with at least one pull request merged in the period |
| `prs` | Merged pull requests that name a ticket |
| `mean`, `p50`, `p85`, `p95` | Pull requests per ticket; `mean` equals `prs` divided by `tickets` |
| `no_ticket`, `no_ticket_pct` | Merged pull requests that name no ticket, as a count and as a share of all merged pull requests |

One line above the table gives the mean and the 85% value, and a second line gives the share that names no ticket. With fewer than 5 tickets, a note calls the number rough.

The mean is the multiplier for a list of tickets. The count for many tickets is a sum, and a few large tickets carry much of it, so `p50`, the typical ticket, undercounts. `p85` suits a short list, where one large ticket changes the total, and a count with a safety margin.

Two things make the ratio lean low. A ticket that began before the period, or is still in progress, counts only the pull requests merged inside the period; ghstat does not know when a ticket is done. Pull requests that name no ticket are outside the ratio, so when their share is large, the pull request count for a forecast grows by it: [forecasting.md](forecasting.md#choices-that-change-the-answer) shows the arithmetic.

### Common Options

All analysis commands accept the options below. An option that would not change a command's output is left out of that command: `throughput`, `forecast` and `tickets` take no `--calendar`, `--include-stacked` or `--anonymize`, and `size` takes no `--anonymize`.

- `--scope NAME` or `--repo owner/name`
- `--since VALUE`, with the formats of `ghstat sync`. Without it, a report starts where the synced data of its repositories starts. Each sync records that date: a sync that continues the previous one keeps the earlier start, and a sync after a gap starts the coverage again at its own cutoff. A `--since` earlier than the synced data prints a warning naming the `ghstat sync` command that fetches the rest, and the title names where the data starts, because the report counts nothing before that date
- `--until VALUE`, the last day to count, with the same formats; without it, the period runs to now. A closed period makes a report repeatable: the numbers quoted for "9 August to 9 December" stay the same when the report runs again later. The title then names both ends, as in `Cycle time (working hours, 2026-08-09 to 2026-12-09)`
- `--area NAME`, which keeps only the pull requests that touch that area
- `--calendar`
- `--include-stacked`
- `--format table|json|csv`, where `table` is the default and prints a Rich table, and `--json` as a short form of `--format json`
- `--anonymize`, which replaces GitHub logins with stable aliases such as `reviewer-1`

`--anonymize` exists because `reviewers` and `--group-by author` show names. Output shared beyond the team uses aliases, so that the numbers describe the flow of work and do not rank people.

## Testing

Tests run against recorded GraphQL responses stored as fixtures, and no test calls GitHub; [testing.md](testing.md) describes the suite. The phase calculation and the working-hours calculation are written test-first: an error in either one changes every number the tool prints, and nothing in the output would reveal it.

## Hosting

The code holds no company data: examples and fixtures use made-up names such as `acme/api` and `alice`. The database and the output do hold the data of the repositories synced, so they stay out of git (`.gitignore` covers `*.duckdb`, `*.json` and `*.csv`) and are shared only where that data may go.

## Roadmap

Version 1 contains everything above. Later versions add, in order:

1. CI metrics: failure rate, flaky checks, and time spent waiting on checks.
2. Jira linking beyond the key in a title or branch: the status and type of each ticket, so that `ghstat tickets` counts finished tickets only.
3. A UI over the database or the JSON output.
