"""The ticket a pull request belongs to: a key, such as a Jira key, in its title or its branch name."""

from __future__ import annotations

import re

NO_TICKET = "none"
_DIGITS = re.compile(r"(\d+)")


def ticket_key(pattern: re.Pattern[str], title: str, branch: str | None) -> str | None:
    """The first match in the title, or else in the branch name, in upper case: abc-12 and ABC-12 are one ticket."""
    for text in (title, branch or ""):
        match = pattern.search(text)
        if match and match.group():
            return match.group().upper()
    return None


def ticket_order(key: str) -> list[str | int]:
    """A sort key that compares the numbers in a key as numbers, so ABC-2 comes before ABC-10."""
    return [int(part) if part.isdigit() else part for part in _DIGITS.split(key)]
