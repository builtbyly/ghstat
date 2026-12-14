# ghstat Architecture

This document is for engineers changing ghstat's code. It shows where each job lives, how data flows from GitHub to a table, and where to make common changes. For what the tool measures and why, read [design.md](design.md); for how its output looks, read [cli-conventions.md](cli-conventions.md).

## Two Stages

`ghstat sync` is the only command that talks to GitHub. It writes every pull request of a repository into a local DuckDB file. All other commands open that file read-only, filter and measure in Python, and summarize in DuckDB. They work offline, and one sync of a repository serves every scope on it, because scopes filter at read time.

```
                sync                                    report commands
GitHub GraphQL ──────▶ github ─▶ normalize ─▶ db ═══▶ db ─▶ analysis ─▶ stats ─▶ output
                                                (DuckDB file)       (phases, size,       (render
                                                                     workhours)           tables)
```

## Modules

All modules are in `src/ghstat/`.

| Module | Job |
|---|---|
| `cli.py` | Typer app: every command, shared options, `Run` (one resolved invocation: config, scope, window, records) and `_prepare`, which builds it |
| `config.py` | Reads and validates `config.toml` into `Config`; resolves `--scope` and `--repo` into a `Scope` |
| `github.py` | GraphQL client with retries and rate-limit waits; lists pull requests updated since a cutoff and fetches their details in batches of 20 |
| `normalize.py` | Turns one raw GraphQL pull request into a `PullRequestRecord`: the PR, its events, reviews, commits and changed files |
| `db.py` | DuckDB schema, upserts, sync coverage, team members, and `load_records` back into `PullRequestRecord`s |
| `events.py` | `EventType`, the named moments in a pull request's life (`opened`, `review_requested`, `merged`, ...) |
| `phases.py` | Preset phases (coding, pickup, review, merge, total), ad hoc phases between two events, review rounds |
| `workhours.py` | Duration between two moments in working hours or calendar time |
| `size.py` | Path globs, changed lines without ignored files, size buckets, areas a pull request touches |
| `tickets.py` | The ticket key of a pull request, found in its title or branch name with the `[tickets]` pattern, and the order of keys in a table |
| `bots.py`, `anonymize.py` | Bot detection; stable aliases for `--anonymize` |
| `analysis.py` | Selects a scope's records and measures each one (`measure_pr`), then turns measurements into `Sample`s for `stats` |
| `stats.py` | Summaries in an in-memory DuckDB: `n`, mean and percentiles with `quantile_cont`, of duration samples or of plain numbers (`distribution`), reviewer shares, weekly throughput and WIP |
| `forecast.py` | Weekly merge history and the Monte Carlo runs behind `ghstat forecast` |
| `since.py` | Parses `--since` and `--until` values (`2026-11-01`, `3m`, `2w`) |
| `output.py` | Renders rows as a table, JSON or CSV, with notes; drops optional columns to fit the terminal; dims small samples |
| `style.py` | The palette and the patterns that decide what is styled; `warn` and `error` |
| `topics.py` | The text of `ghstat help phases`, `events`, `stats` and `forecast` |

## Sync

`cli.sync` resolves the scope's repositories and, for each one:

1. lists pull requests updated since the cutoff (`github.list_pull_requests`) and compares each `updatedAt` with what the database holds (`db.stored_updates`), so unchanged pull requests are skipped, except, with a `[tickets]` table, those stored without a branch name;
2. fetches the details of the rest in batches, in parallel (`github.fetch_details`);
3. normalizes each response and upserts the normalized rows together with the raw response (`db.upsert_prs`);
4. records the covered period (`db.mark_synced`), which report commands use to start their default window and the forecast uses to ignore weeks it has no data for.

The raw responses stay in `raw_prs`, so a new event or metric can be derived again without fetching from GitHub.

## A Report Command

Every report command follows the same path through `_prepare` in `cli.py`:

1. Load the config and resolve the scope, the window (`--since`, `--until`) and the area.
2. Open the database read-only and load the scope's records (`db.load_records`).
3. Keep the scope's authors and drop bots (`analysis.select_records`), then filter by area.
4. Measure each pull request once (`analysis.measure_pr`): phase durations, review rounds, size, areas, ticket.

The command then builds rows, from `stats` for summaries or from the measurements directly for `prs`, and hands them to `Run.emit`, which calls `output.render` with the title, the column order and the notes.

## Where to Make Common Changes

| Change | Where |
|---|---|
| A new event | `events.EventType`, `normalize.normalize`, `topics.EVENTS`, and the events table in `design.md` |
| A new phase or metric | `phases.py` or `analysis.measure_pr`, then the command that shows it, `topics.PHASES` and `design.md` |
| A new column of the `pull_requests` table | `db.SCHEMA` as an `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, last in `db._pr_row`, and a `_has_column` check in `db.load_records`, because report commands open older databases read-only |
| A new command | a function in `cli.py` with a `short_help`, an Examples block and a legend from `_legend`, and its name in `style.COMMANDS`; see [cli-conventions.md](cli-conventions.md) |
| A new option shared by commands | an `Annotated` alias next to `ScopeOption` in `cli.py`, with a named placeholder and a help text that names the default |
| A new config key | `config.parse_config` and its validation, the example in `design.md`, and `ghstat config` output |
| A new color or styled pattern | `style.py` only; nothing else picks colors |
| Text of a help topic | `topics.py`; every line fits 60 columns, and a test checks it |

## Constraints That Shape the Code

- DuckDB allows one writer per file. Report commands open the database read-only and retry while a sync holds the lock (`db.open_read`).
- Working-hours durations depend on the config, so Python computes them and DuckDB only summarizes.
- Every output a user sees follows [cli-conventions.md](cli-conventions.md): tables never cut a number, notes and help fit 60 columns, color repeats what the text says.
- Forecasts use a fixed seed, so the same data and options give the same answer.
