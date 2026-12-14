import pytest

from ghstat.normalize import ChangedFile
from ghstat.size import glob_match, size_bucket, size_lines

THRESHOLDS = (("XS", 10), ("S", 50), ("M", 250), ("L", 1000))


@pytest.mark.parametrize(
    ("path", "pattern", "matches"),
    [
        ("yarn.lock", "**/*.lock", True),
        ("a/b/poetry.lock", "**/*.lock", True),
        ("a/b/poetry.locked", "**/*.lock", False),
        ("conan.lock", "conan.lock", True),
        ("sub/conan.lock", "conan.lock", False),
        ("generated/api.py", "**/generated/**", True),
        ("src/generated/deep/api.py", "**/generated/**", True),
        ("src/regenerated/api.py", "**/generated/**", False),
        ("tests/fixtures/a.json", "**/fixtures/**", True),
        ("src/app.py", "src/*.py", True),
        ("src/pkg/app.py", "src/*.py", False),
        ("src/pkg/app.py", "src/**/*.py", True),
        ("src/app.py", "src/**/*.py", True),
        ("a1.txt", "a?.txt", True),
        ("a/.txt", "a?.txt", False),
        ("v1.json", "v[0-9].json", True),
        ("v-.json", "v[0-9].json", False),
        ("va.json", "v[!0-9].json", True),
        ("file(1).txt", "file(1).txt", True),
    ],
)
def test_glob_match(path: str, pattern: str, matches: bool) -> None:
    assert glob_match(path, pattern) is matches


def test_size_ignores_matching_files() -> None:
    files = [ChangedFile("src/app.py", 30, 10), ChangedFile("poetry.lock", 500, 200), ChangedFile("gen/x.py", 7, 0)]
    assert size_lines(files, ["**/*.lock"]) == 47
    assert size_lines(files, ["**/*.lock", "gen/**"]) == 40
    assert size_lines(files, []) == 747


@pytest.mark.parametrize(
    ("lines", "bucket"),
    [(0, "XS"), (9, "XS"), (10, "S"), (49, "S"), (50, "M"), (249, "M"), (250, "L"), (999, "L"), (1000, "XL")],
)
def test_size_buckets(lines: int, bucket: str) -> None:
    assert size_bucket(lines, THRESHOLDS) == bucket
