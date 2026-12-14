# ghstat

`ghstat` measures how pull requests move through review on GitHub. `ghstat sync` copies pull request data from the GitHub GraphQL API into a local DuckDB file, and the analysis commands read only that file. See [Documentation](#documentation) for the design, the architecture and the tests.

## Install

Prerequisites: Python 3.11 or later, [uv](https://docs.astral.sh/uv/), and the GitHub CLI logged in with `gh auth login`. `ghstat` reads the token of that login through `gh auth token`. Syncing a scope with a `github_team` needs the `read:org` scope on that token.

```sh
uv tool install .
ghstat --help
```

## Configure

`ghstat` reads `~/.config/ghstat/config.toml`. Copy the example in [docs/design.md](docs/design.md#example) and edit the repositories, logins and working hours. Without the file, `ghstat` uses UTC working hours from 09:00 to 18:00, Monday to Friday, and no scopes, so pass `--repo owner/name`.

To count pull requests per ticket, add a `[tickets]` table with a `pattern`, a regular expression for a ticket key such as `ABC-123`; without it, `ghstat tickets`, `--group-by ticket` and the `ticket` column of `ghstat prs` are off.

`ghstat config` prints the resolved scopes, team members, phases, working hours and ticket pattern. Two global options override the default paths: `--config PATH` (or `GHSTAT_CONFIG`) and `--db PATH` (or `GHSTAT_DB`, default `~/.local/share/ghstat/ghstat.duckdb`).

## Use

```sh
ghstat sync                       # default_scope; first sync fetches 12 months
ghstat sync --scope team --since 6m
ghstat cycle-time                 # coding, pickup, review, merge, total, named phases, review rounds
ghstat cycle-time --group-by week --since 3m
ghstat cycle-time --from review_requested --to approved
ghstat throughput                 # merged per week and WIP at each week's end
ghstat throughput --area gateway --since 2026-08-09 --until 2026-12-09
ghstat forecast 46 62 --start 2027-01-11 --by 2027-03-12   # chance the next 46 PRs merge by then, and the next 62
ghstat reviewers --anonymize
ghstat size
ghstat prs --slowest pickup --top 10
ghstat tickets                    # merged PRs per ticket: turns a list of tickets into a PR count to forecast
ghstat cycle-time --group-by ticket
```

Every analysis command accepts `--scope NAME` or `--repo owner/name`, `--since VALUE` (default: as far back as synced), `--until VALUE` (default: today), `--area NAME` and `--format table|json|csv` (or `--json`). Commands that measure durations also take `--calendar` and `--include-stacked`, and commands that show names take `--anonymize`. Run `ghstat help COMMAND` for details. Durations are in working hours unless `--calendar` is given.

For how the forecast works and how to choose its inputs, read [Forecasting With ghstat](docs/forecasting.md).

To verify an installation, run `ghstat sync --repo owner/name --since 2w` on a repository you can read, then `ghstat prs --repo owner/name --since 2w` and compare a few rows with the pull requests on GitHub.

## How the Numbers Are Counted

- A phase sample counts in the window and the week in which its end event happened. For example, `--since 2026-11-01` counts the pickup of every pull request whose first review came on or after 1 November, in the configured time zone.
- `total` runs from `first_commit` to `merged`. `review_rounds` covers merged pull requests only.
- `throughput` lists every week from the week of `--since` to the current week. WIP is the number of open pull requests, drafts included, at the end of each week.
- `reviewers` counts reviews submitted in the window and credits each pickup to the person who submitted the first review.
- Bot reviews and the author's own reviews do not count as reviews.
- A pull request is stacked when any base branch it had, including the one before a retarget, is not the default branch.
- Ad hoc and named phases run from the first `from` event to the next `to` event, without the draft adjustment of the preset phases.
- The ticket of a pull request is the first match of `[tickets] pattern` in its title, or else in its branch name. Keys are compared in upper case.
- `tickets` counts the pull requests that merged in the window, per ticket. A ticket that began before the window or is still in progress counts only those, so the ratio leans low. Pull requests that name no ticket are left out of the ratio and reported as a share.
- A pull request synced before ghstat stored branch names has only its title searched. With a `[tickets]` table, `ghstat sync --since DATE` fetches the missing branch names.
- `size.ignore_globs` match the whole path from the repository root, and `**/` matches any number of directories.

## Develop

```sh
uv sync
uv run pytest
```

No test calls GitHub. [docs/testing.md](docs/testing.md) explains the fixtures and where the expected numbers come from. After changing the code, reinstall with `uv tool install . --reinstall`.

## Documentation

| Document | Read it to |
|---|---|
| [docs/design.md](docs/design.md) | learn what ghstat measures and why: events, phases, statistics, configuration |
| [docs/architecture.md](docs/architecture.md) | find where the code for each job lives and where to make a change |
| [docs/testing.md](docs/testing.md) | run, read and extend the tests |
| [docs/cli-conventions.md](docs/cli-conventions.md) | follow the rules for everything a user sees; shared with jirastat |
| [docs/forecasting.md](docs/forecasting.md) | understand and use `ghstat forecast` |
| [AGENTS.md](AGENTS.md) | see which documents to update with which change |
