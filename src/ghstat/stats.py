from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import astuple, dataclass, fields
from datetime import date, datetime
from typing import Any

import duckdb

GROUP_KEYS = {
    "week": ("date_trunc('week', end_local)::DATE", "week"),
    "repo": ("repo", "repo"),
    "size": ("size", "min(size_rank)"),
    "author": ("author", "author"),
    "reviewer": ("reviewer", "reviewer"),
    "area": ("area", "area"),
    "ticket": ("ticket", "ticket"),
}


def stat_columns(percentiles: Sequence[int]) -> tuple[str, ...]:
    return ("n", "mean", *(f"p{p}" for p in percentiles))


def _stats_sql(percentiles: Sequence[int]) -> str:
    quantiles = ", ".join(f"round(quantile_cont(value, {p / 100}), 2) AS p{p}" for p in percentiles)
    return f"count(*) AS n, round(avg(value), 2) AS mean, {quantiles}"


@dataclass(frozen=True)
class Sample:
    metric: str
    metric_rank: int
    value: float
    end_local: datetime
    repo: str
    author: str
    size: str
    size_rank: int
    reviewer: str | None
    area: str = ""
    ticket: str = ""


@dataclass(frozen=True)
class ReviewEntry:
    reviewer: str
    repo: str
    number: int


@dataclass(frozen=True)
class OpenSpan:
    opened_local: datetime
    merged_local: datetime | None
    ended_local: datetime | None


def summarize(
    samples: Sequence[Sample], group_by: str | None, metrics: Sequence[str], percentiles: Sequence[int]
) -> list[dict[str, Any]]:
    stats = _stats_sql(percentiles)
    with _database(samples=samples) as connection:
        if group_by is None:
            sql = f"SELECT metric, {stats} FROM samples GROUP BY metric, metric_rank ORDER BY metric_rank"
            found = {row["metric"]: row for row in _rows(connection, sql)}
            empty = dict.fromkeys(stat_columns(percentiles)[1:])
            return [found.get(metric, {"metric": metric, "n": 0, **empty}) for metric in metrics]
        key, order = GROUP_KEYS[group_by]
        sql = (
            f"SELECT {key} AS {group_by}, metric, {stats} FROM samples "
            f"GROUP BY {key}, metric, metric_rank ORDER BY {order}, metric_rank"
        )
        return _rows(connection, sql)


def distribution(values: Sequence[float], percentiles: Sequence[int]) -> dict[str, Any]:
    """n, mean and percentiles of plain numbers, such as the pull requests of each ticket."""
    with _database() as connection:
        sql = f"SELECT {_stats_sql(percentiles)} FROM (SELECT unnest($values::DOUBLE[]) AS value)"
        return _rows(connection, sql, {"values": list(values)})[0]


def reviewer_summary(
    reviews: Sequence[ReviewEntry], pickups: Sequence[Sample], percentiles: Sequence[int]
) -> list[dict[str, Any]]:
    pickup_columns = ", ".join(f"pickup.{column} AS pickup_{column}" for column in stat_columns(percentiles)[1:])
    with _database(samples=pickups, reviews=reviews) as connection:
        return _rows(
            connection,
            f"""
            WITH counts AS (
                SELECT reviewer, count(*) AS reviews, count(DISTINCT (repo, number)) AS prs
                FROM reviews GROUP BY reviewer
            ), pickup AS (
                SELECT reviewer, {_stats_sql(percentiles)} FROM samples GROUP BY reviewer
            )
            SELECT
                counts.reviewer,
                counts.reviews,
                counts.prs,
                round(100 * counts.reviews / sum(counts.reviews) OVER (), 1) AS share_pct,
                round(
                    100 * sum(counts.reviews) OVER (ORDER BY counts.reviews DESC, counts.reviewer
                                                    ROWS UNBOUNDED PRECEDING)
                    / sum(counts.reviews) OVER (),
                    1
                ) AS cumulative_pct,
                coalesce(pickup.n, 0) AS pickup_n,
                {pickup_columns}
            FROM counts LEFT JOIN pickup USING (reviewer)
            ORDER BY counts.reviews DESC, counts.reviewer
            """,
        )


def weekly_throughput(spans: Sequence[OpenSpan], first_week: date, now_local: datetime) -> list[dict[str, Any]]:
    with _database(spans=spans) as connection:
        return _rows(
            connection,
            """
            WITH weeks AS (
                SELECT week::DATE AS week,
                       least(week + INTERVAL 7 DAY, $now::TIMESTAMP) AS sampled_at
                FROM generate_series(date_trunc('week', $first::TIMESTAMP), date_trunc('week', $now::TIMESTAMP),
                                     INTERVAL 7 DAY) AS t(week)
            )
            SELECT
                weeks.week,
                (SELECT count(*) FROM spans
                 WHERE date_trunc('week', merged_local)::DATE = weeks.week) AS merged,
                (SELECT count(*) FROM spans
                 WHERE opened_local < weeks.sampled_at
                   AND (ended_local IS NULL OR ended_local >= weeks.sampled_at)) AS wip
            FROM weeks
            ORDER BY weeks.week
            """,
            {"first": first_week, "now": now_local},
        )


@contextmanager
def _database(**tables: Sequence[Any]) -> Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect()
    try:
        for name, rows in tables.items():
            columns = fields(_TABLES[name])
            schema = ", ".join(f"{column.name} {_SQL_TYPES[column.type]}" for column in columns)
            connection.execute(f"CREATE TABLE {name} ({schema})")
            if rows:
                placeholders = ", ".join("?" * len(columns))
                connection.executemany(f"INSERT INTO {name} VALUES ({placeholders})", [astuple(row) for row in rows])
        yield connection
    finally:
        connection.close()


_TABLES = {"samples": Sample, "reviews": ReviewEntry, "spans": OpenSpan}
_SQL_TYPES = {
    "str": "TEXT",
    "str | None": "TEXT",
    "int": "INTEGER",
    "float": "DOUBLE",
    "datetime": "TIMESTAMP",
    "datetime | None": "TIMESTAMP",
}


def _rows(
    connection: duckdb.DuckDBPyConnection, sql: str, parameters: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    cursor = connection.execute(sql, parameters or {})
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]
