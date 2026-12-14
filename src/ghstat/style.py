"""ghstat's palette: one style per job, shared by tables, help topics and messages.

Typer styles options in --help as "bold cyan", so everything you type uses the same. Nothing is colored to mean
good or bad. Rich drops the colors in a pipe and under NO_COLOR, so every style here repeats something the text
already says: an "error:" prefix, an n column, a command you could also read plainly.
"""

import re

from rich.console import Console
from rich.text import Text

TYPED = "bold cyan"  # commands and flags you can type, as Typer shows options
HEADING = "bold"  # titles, section headings and the terms you scan for
UNTRUSTED = "dim"  # table rows with too few pull requests to trust their percentiles
ERROR = "bold red"  # the "error:" prefix; the message itself stays plain
WARNING = "yellow"  # the "warning:" prefix

# What gets TYPED: a ghstat command with its words, or a flag on its own.
# "ghstat" counts as typed only before a command, so prose such as "the ghstat repo" stays plain.
COMMANDS = ("sync", "cycle-time", "size", "throughput", "forecast", "reviewers", "prs", "tickets", "config", "help")
TYPED_PATTERN = re.compile(
    rf"ghstat (?:{'|'.join(COMMANDS)})(?![\w-])(?: [\w./%-]+)*|(?<![\w-])--[a-z][\w-]*"
)
# Shorthand after a help command, as in "ghstat help phases · events · stats": each name is typed too.
SHORTHAND_PATTERN = re.compile(r"(?<=· )[\w-]+")

def warn(message: str) -> None:
    _say("warning:", WARNING, message)


def error(message: str) -> None:
    _say("error:", ERROR, message)


def _say(prefix: str, style: str, message: str) -> None:
    # A new console per message reads FORCE_COLOR and NO_COLOR as they are now.
    Console(stderr=True, highlight=False, soft_wrap=True).print(Text.assemble((prefix, style), " ", message))
