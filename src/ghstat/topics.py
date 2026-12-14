"""The glossary behind `ghstat help TOPIC`, in Rich markup: [bold] for headings and terms, \\[ for a literal [.

Every line fits a 60-column terminal (tests check it), because the terminal rewraps longer lines and breaks
the indentation.
"""

from ghstat.style import TYPED, TYPED_PATTERN

PHASES = """\
[bold]Phases[/bold]: where a pull request spends its time

  coding ─▶ pickup ─▶ review ─▶ merge   together: total

  [bold]coding[/bold]   first commit → ready for review
           The author writes it. Draft time counts here.

  [bold]pickup[/bold]   ready for review → first review
           It waits for a reviewer to pick it up.

  [bold]review[/bold]   first review → last approval
           Reviewers and the author go back and forth.

  [bold]merge[/bold]    last approval → merged
           Approved, waiting for someone to merge it.

  [bold]total[/bold]    first commit → merged

For one pull request, the phases add up to total. These
are the usual names: "pickup time" means the same in other
tools.

cycle-time also counts [bold]review_rounds[/bold]: reviews that sent
the work back, with changes requested or a push after them.

[bold]Good to know[/bold]

  • Back in draft? That time moves to coding, so
    reviewers are not charged for it.
  • Stacked pull requests, based on another PR's branch,
    skip pickup and review: they wait on their parent.
    --include-stacked keeps them.
  • Open pull requests count only in the phases they
    have finished.
  • Hours are working hours from the config.
    --calendar counts clock time.

[bold]See also[/bold]

  ghstat help events   any two events, with --from, --to
  ghstat help stats    how to read n, mean and pXX
"""

EVENTS = """\
[bold]Events[/bold]: measure between any two moments

  ghstat cycle-time --from opened --to merged

gives one row, [bold]opened_to_merged[/bold]: from the first --from
event to the next --to event after it. To keep one, add
it to the config as \\[phases.NAME].

[bold]Writing[/bold]

  first_commit         the earliest commit (author date)
  opened               the pull request was created
  ready_for_review     marked ready, or opened if it was
                       never a draft
  converted_to_draft   sent back to draft

[bold]Review[/bold]

  review_requested     a person or team was asked
  first_review         first review by someone else
  changes_requested    a review that asked for changes
  approved             a review that approved

[bold]End[/bold]

  merged               merged
  closed               closed without a merge

Unlike the phases, these spans keep draft time where it
falls.
"""

STATS = """\
[bold]Stats[/bold]: how to read n, mean and pXX

  [bold]n[/bold]      how many pull requests the row covers
  [bold]mean[/bold]   the average; a few slow ones pull it up
  [bold]p50[/bold]    half took at most this long: the typical one
  [bold]p85[/bold]    85% took at most this long: use it for
         commitments, such as "85% get a first review
         within a day"
  [bold]p95[/bold]    95% took at most this long: beyond it are
         the outliers

[bold]Reading tips[/bold]

  • mean far above p50? A few pull requests are stuck.
    Find them with: ghstat prs --slowest merge
  • Under about 20 pull requests, p85 and p95 rest on
    the slowest one or two.
  • Rows with n under 5 are dimmed: read them as
    anecdotes, not statistics.
  • The percentiles come from \\[stats] in the config
    (default 50, 85, 95).
"""

FORECAST = """\
[bold]Forecast[/bold]: when the remaining work is likely done

  ghstat forecast 46 62
      when will the next 46 PRs merge? And the next 62?
  ghstat forecast --by 2027-03-12
      how many merge by then?
  ghstat forecast 46 --by 2027-03-12
      how likely are 46 by then?

[bold]How it works[/bold]

It takes the merges of every full week in the period
(--since, --until), then builds 10,000 possible futures:
each future week gets the count of a randomly picked past
week. Slow weeks, holidays and good weeks all come back.

  [bold]chance%[/bold]       share of the futures done by then;
                85% is the usual level for a commitment
  [bold]weeks[/bold]         full weeks from --start (default:
                today)

[bold]The answer above the table[/bold]

One line says it plainly, such as "46 PRs: 50% by
2027-03-07, 85% by 2027-03-21". With counts and --by,
it gives a verdict for the deadline:

  [bold]On track[/bold]      85% chance or more
  [bold]At risk[/bold]       50% to 84%
  [bold]Off track[/bold]     under 50%

Under the table, it says what the forecast rests on: the
history, the days a --by date leaves out past the last
whole week, and that it assumes the work does not grow.

[bold]Past and future[/bold]

--since and --until pick the past weeks it learns from;
--start and --by set the future it plays out:

  ─────── past ────────── today ────────── future ──────▶
  --since ······· --until   │   --start ·········· --by
  the weeks it learns from  │   the weeks it plays out

[bold]Why not divide by the average?[/bold]

Dividing is what most people do, and it gives a date you
make only about half the time. Think of a commute that
takes 30 minutes on average. Leave 30 minutes before a
meeting and you are late about every other day, because
the bad days push past the average. To be on time most
days, you leave earlier.

46 PRs at 5.4 a week is 8.5 weeks: that is the 50% date,
the coin flip. The 85% row is the date to commit to: in
85 of 100 futures the work is done by then.

[bold]From tickets to PRs[/bold]

The forecast counts pull requests. For work listed as
tickets, measure how many PRs a ticket took:

  ghstat tickets
      Per ticket: 3.1 PRs on average, 5.0 to be safe (p85)

46 tickets × 3.1 is about 143 PRs to merge:

  ghstat forecast 143

Use the average for a long list. Use p85 for a short list
or a safer count. The ticket of a PR is the first key in
its title, or else in its branch name; \\[tickets] pattern
in the config says what a key looks like, such as ABC-123.

[bold]Good to know[/bold]

  • It assumes the future looks like the history: the
    same people, the same kind of work.
  • Use at least 8 to 10 weeks of history.
  • Start after a known break: --start 2027-01-11.

[bold]See also[/bold]

  ghstat forecast --help   all options
  ghstat tickets --help    PRs per ticket
  docs/forecasting.md      the full guide, in the repo
"""

TOPICS = {"phases": PHASES, "events": EVENTS, "stats": STATS, "forecast": FORECAST}



def styled(topic: str) -> str:
    """The topic with every command and flag in cyan, so what you can type stands out."""
    return TYPED_PATTERN.sub(lambda match: f"[{TYPED}]{match.group()}[/]", TOPICS[topic])
