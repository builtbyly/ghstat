from __future__ import annotations

import csv
import io
import json
import os
import shutil
import sys
from collections.abc import Sequence
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from ghstat.style import HEADING, SHORTHAND_PATTERN, TYPED, TYPED_PATTERN, UNTRUSTED


TABLE_HEADERS = {
    "number": "#",
    "review_rounds": "rounds",
    "share_pct": "share%",
    "chance_pct": "chance%",
    "cumulative_pct": "cum%",
    "no_ticket": "no ticket",
    "no_ticket_pct": "no ticket%",
}


def _header(column: str) -> str:
    return TABLE_HEADERS.get(column, column.removeprefix("pickup_"))


SMALL_N = 5
SMALL_N_NOTE = f"dim: under {SMALL_N} PRs; percentiles rest on one or two of them"


class OutputFormat(StrEnum):
    TABLE = "table"
    JSON = "json"
    CSV = "csv"


def render(
    rows: Sequence[dict[str, Any]],
    columns: Sequence[str],
    fmt: OutputFormat,
    title: str = "",
    *,
    table_columns: Sequence[str] | None = None,
    flex: str | None = None,
    optional: Sequence[str] = (),
    legend: str | None = None,
    wrap: str | None = None,
    answer: Sequence[str] = (),
) -> str:
    if fmt is OutputFormat.JSON:
        return json.dumps([{column: _plain(row.get(column)) for column in columns} for row in rows], indent=2)
    if fmt is OutputFormat.CSV:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if row.get(column) is None else _plain(row.get(column)) for column in columns])
        return buffer.getvalue().rstrip("\n")
    width = shutil.get_terminal_size((160, 24)).columns
    cells = {column: [_cell(row.get(column)) for row in rows] for column in table_columns or columns}
    widths = {
        # A flex column shrinks and a wrap column folds, so neither needs its full length.
        column: 12 if column in (flex, wrap) else max([len(_header(column)), *map(len, values)])
        for column, values in cells.items()
    }
    shown = list(cells)

    def needed() -> int:
        return sum(widths[name] for name in shown) + 3 * (len(shown) - 1) + 2

    for column in optional:
        if needed() <= width:
            break
        if column in shown:
            shown.remove(column)
    # A table that still does not fit prints at its full width and lets the terminal wrap the lines: a wrapped
    # line is ugly, a cut number is wrong.
    width = max(width, needed())
    table = Table(expand=flex is not None, box=box.SIMPLE_HEAD, pad_edge=False)
    for column in shown:
        numeric = all(
            row.get(column) is None or (isinstance(row.get(column), (int, float)) and not isinstance(row.get(column), bool))
            for row in rows
        )
        table.add_column(
            _header(column),
            justify="right" if numeric else "left",
            no_wrap=column != wrap,
            overflow="fold" if column == wrap else "ellipsis",
            ratio=1 if column == flex else None,
            min_width=None if column == wrap else widths[column],
        )
    color = _use_color()
    dimmed = False
    for index, row in enumerate(rows):
        small = color and isinstance(row.get("n"), int) and row["n"] < SMALL_N
        dimmed = dimmed or small
        table.add_row(*(cells[column][index] for column in shown), style=UNTRUSTED if small else None)
    hidden = len(cells) - len(shown)
    notes = []
    if hidden:
        notes.append(f"{hidden} more column{'s' if hidden > 1 else ''} in a wider terminal or with --format csv")
    if dimmed:
        notes.append(SMALL_N_NOTE)
    if legend:
        notes.append(legend)
    console = Console(
        file=io.StringIO(),
        width=width,
        color_system="standard" if color else None,
        force_terminal=color,
        highlight=False,
    )
    if title:
        # A title too wide for the terminal breaks before its parenthesis, so the window stays on one line.
        if len(title) > shutil.get_terminal_size((160, 24)).columns and " (" in title:
            title = title.replace(" (", "\n(", 1)
        console.print(title, highlight=False, markup=False)
    for line in answer:
        # The verdict or subject before the colon is bold: it says the same as the words, so color is not needed.
        subject, colon, rest = line.partition(":")
        console.print(Text.assemble((subject + colon, HEADING), rest) if colon else Text(line))
    console.print(table)
    for note in notes:
        text = Text(note)
        text.highlight_regex(TYPED_PATTERN, TYPED)
        if "ghstat help " in note:
            text.highlight_regex(SHORTHAND_PATTERN, TYPED)
        console.print(text)
    return console.file.getvalue().rstrip("\n")


def _use_color() -> bool:
    """Style only a terminal, as Rich does: FORCE_COLOR forces it, and NO_COLOR turns it off."""
    if os.environ.get("NO_COLOR"):
        return False
    return bool(os.environ.get("FORCE_COLOR")) or sys.stdout.isatty()


def _plain(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.1f}"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)
