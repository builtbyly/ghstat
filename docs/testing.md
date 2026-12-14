# Testing ghstat

This document is for engineers adding or changing ghstat's tests. It covers how the suite replaces GitHub, where the expected numbers come from, and which rules the tests enforce.

## Run the Suite

```sh
uv sync
uv run pytest -q
```

The suite takes about 15 seconds and makes no network calls. A passing run ends with `N passed` and no failures.

## How GitHub Is Replaced

No test calls GitHub. `tests/fake_github.py` answers the client's GraphQL requests through `httpx.MockTransport`, serving pull requests from two recorded repositories in `tests/fixtures/`: `acme_api.json` and `acme_web.json`. It pages listings like GitHub does and answers team queries from a dictionary. Ticket keys in the fixtures are synthetic (`ABC-1`): no title or branch names a real project.

`tests/conftest.py` builds a `Workspace` for each test:

- a temporary config (`CONFIG`, with Europe/Amsterdam working hours, the `team` and `solo` scopes and a named phase, `open_to_merge`) and a temporary database, passed through `GHSTAT_CONFIG` and `GHSTAT_DB`;
- the fake GitHub client in place of `cli.github_client`;
- a fixed clock, `NOW` = 2026-12-18 17:00 UTC, in place of `cli.now`, so "today", default windows and forecasts never drift;
- `COLUMNS=300`, so tables are not narrowed unless a test asks for it.

`workspace.invoke(...)` runs a command and asserts exit code 0; `workspace.fail(...)` asserts exit code 1 and returns stderr.

## Test Layers

| File | What it covers |
|---|---|
| `test_workhours.py`, `test_phases.py` | Working-hours durations and phase boundaries. These were written test-first: an error here changes every number and nothing in the output would show it |
| `test_normalize.py`, `test_github.py`, `test_sync.py`, `test_db.py` | Parsing GraphQL responses, the client's paging, retries and rate limits, and what sync stores and skips |
| `test_config.py`, `test_since.py`, `test_size.py`, `test_bots_and_anonymize.py`, `test_tickets.py` | Config validation, window parsing, globs and sizes, bots and aliases, ticket keys |
| `test_forecast.py` | Weekly history and the Monte Carlo helpers, with fixed seeds |
| `test_end_to_end.py` | Syncs both fixture repositories, then runs every command through the CLI and checks the printed numbers and the output conventions |

## Expected Numbers Are Computed by Hand

The docstring at the top of `test_end_to_end.py` says which fixture pull requests are in the `team` scope and which are left out and why. Every expected number in that file, such as the `CYCLE_TIME` table, was worked out by hand from the fixture timestamps and the working hours in `CONFIG`. Fixture times are UTC; Amsterdam is UTC+1 in December, so `09:00Z` is 10:00 local.

When a test's expected number changes, recompute it by hand before you update it. A test updated to match the new output proves nothing.

## Output Rules Are Tests

The conventions in [cli-conventions.md](cli-conventions.md) are checked by tests, so a change that breaks one fails the suite. Among them:

- every command prints the same rows as a table, JSON and CSV;
- tables at 80, 60 and 40 columns drop optional columns or wrap, and never cut a number;
- notes come in a fixed order, and each table points to its command help and the glossary;
- help topics fit 60 columns, and commands and flags in them are styled;
- with `FORCE_COLOR`, small samples are dimmed and message prefixes colored; with `NO_COLOR`, no color codes appear.

To test styled output, set `FORCE_COLOR=1` with `monkeypatch` and look for the escape codes, such as `36m` for cyan.

## Adding a Test

- **A new behavior visible in the output:** add a test to `test_end_to_end.py` using the `synced` fixture, `with_areas` when it needs `[areas]`, or `with_tickets` when it needs `[tickets]`; the docstring of `with_tickets` lists which fixture pull request names which key. Assert on JSON rows (`as_json`) for numbers and on the table text for wording.
- **A new kind of pull request:** add it to a fixture JSON file, then update the docstring's scope list and every expected number it changes, recomputed by hand.
- **A new pure function:** test it directly in the module's own test file.

## Checking Against Real Data

The fixtures cannot show how output looks on a real repository. Before calling an output change done, run it against a copy of a real database at the widths users have:

```sh
GHSTAT_DB=/path/to/copy.duckdb COLUMNS=60 uv run ghstat cycle-time --group-by area
```

Use a copy, so a running sync does not hold the lock, and add `FORCE_COLOR=1 ... | cat -v` to see which escape codes are emitted.
