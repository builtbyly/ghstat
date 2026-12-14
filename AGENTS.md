# Agent notes for ghstat

Before changing anything a user sees (tables, notes, legends, help, flags, sync output or error messages), read [docs/cli-conventions.md](docs/cli-conventions.md). jirastat keeps an identical copy: update both copies, and both tools, together.

## Keep the documents current

The documents in `docs/` describe the code as it is, not as it was planned. Update them in the same change as the code:

| When you change | Update |
|---|---|
| a command, an option or its default | the command's help and Examples, `README.md` (Use), `docs/design.md` (Commands, Common Options) |
| what a number means or how it is counted | `docs/design.md`, `README.md` (How the Numbers Are Counted), the matching topic in `src/ghstat/topics.py` |
| a config key | `docs/design.md` (Configuration and its example) and `ghstat config` output |
| a module's job, or add or remove a module | `docs/architecture.md` (Modules, Where to Make Common Changes) |
| the fixtures, the test harness or a rule a test enforces | `docs/testing.md` |
| the forecast's method or output | `docs/forecasting.md` and `topics.FORECAST` |
| a lesson that applies to any CLI | `~/dev/brain/cli-design-lessons.md`, shared with jirastat |

Before finishing, run `uv run pytest -q` and check that every path, command and flag a changed document names still exists.
