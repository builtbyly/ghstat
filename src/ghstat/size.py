from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache

from ghstat.normalize import ChangedFile


def glob_match(path: str, pattern: str) -> bool:
    return _compile(pattern).fullmatch(path) is not None


def size_lines(files: Iterable[ChangedFile], ignore_globs: Sequence[str]) -> int:
    return sum(
        file.additions + file.deletions
        for file in files
        if not any(glob_match(file.path, pattern) for pattern in ignore_globs)
    )


def areas_touched(
    files: Iterable[ChangedFile], areas: Mapping[str, Sequence[str]], ignore_globs: Sequence[str]
) -> tuple[str, ...]:
    paths = [file.path for file in files if not any(glob_match(file.path, pattern) for pattern in ignore_globs)]
    return tuple(
        name for name, globs in areas.items() if any(glob_match(path, pattern) for path in paths for pattern in globs)
    )


def size_bucket(lines: int, thresholds: Sequence[tuple[str, int]]) -> str:
    return next((bucket for bucket, limit in thresholds if lines < limit), "XL")


@lru_cache(maxsize=256)
def _compile(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        elif pattern[index] == "[" and "]" in pattern[index + 1 :]:
            close = pattern.index("]", index + 1)
            body = pattern[index + 1 : close].replace("\\", "\\\\")
            parts.append("[^" + body[1:] + "]" if body.startswith("!") else "[" + body + "]")
            index = close + 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts))
