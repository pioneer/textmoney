"""The include patterns, compared with Python's `glob`, whose rules Beancount takes."""

import asyncio
import glob
import os
from pathlib import Path

import pytest

from app.domain.includes import Entry, expand, matches

FILES = (
    "a.bean",
    "b.bean",
    "main.bean",
    ".hidden.bean",
    "sub/a.bean",
    "sub/b.txt",
    "sub/ax.bean",
    "sub/a[1].bean",
    "sub/deep/a.bean",
    "sub/deep/deeper/a.bean",
    "sub/.x/c.bean",
    ".dot/d.bean",
)


def tree(root: Path, files: tuple[str, ...] = FILES) -> None:
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")


def globbed(root: Path, pattern: str) -> list[str]:
    """What `glob` finds for a pattern written in a file of `root`, as `expand` names it."""
    found = glob.glob(os.path.join(glob.escape(str(root)), pattern), recursive=True)
    return sorted(
        {Path(os.path.relpath(os.path.normpath(path), root)).as_posix() for path in found}
    )


@pytest.mark.parametrize(
    "pattern",
    [
        "a.bean",
        "*.bean",
        "*/*.bean",
        "**/*.bean",
        "**",
        "sub/**",
        "sub/**/*.bean",
        "sub/*/a.bean",
        ".*.bean",
        "sub/[ab].*",
        "sub/a?.bean",
        "sub/a[[]1].bean",
        "sub/../a.bean",
        "./a.bean",
        "sub//a.bean",
        "sub/.x/*.bean",
        "[!m]*.bean",
        "**.bean",
        "sub/**/**/a.bean",
        "nope*.bean",
    ],
)
def test_expand_matches_what_glob_matches(tmp_path: Path, pattern: str) -> None:
    tree(tmp_path)

    async def listing(folder: str) -> list[Entry]:
        directory = tmp_path / folder
        if not directory.is_dir():
            return []
        return [Entry(path.name, path.is_dir()) for path in directory.iterdir()]

    assert sorted(set(asyncio.run(expand("", pattern, listing)))) == globbed(tmp_path, pattern)


BACKUP = f"x-20260101T000000000000Z-{'a' * 32}-pending.beancount"


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("2026/*", True),
        ("2026/b*", True),
        ("*/*", True),
        ("**/*.beancount", True),
        ("2026/**/*.beancount", True),
        ("2026/*.beancount", False),
        ("2026/jan*", False),
        ("2026/[!b]*", False),
        ("*/*.beancount", False),
    ],
)
def test_a_backup_that_would_be_matched(tmp_path: Path, pattern: str, expected: bool) -> None:
    """`glob` on a tree holding only the new path says the same."""
    tree(tmp_path, (f"2026/backups/{BACKUP}",))
    found = globbed(tmp_path, pattern)
    assert bool({"2026/backups", f"2026/backups/{BACKUP}"} & set(found)) is expected
    assert matches("", pattern, "2026/backups", BACKUP) is expected


@pytest.mark.parametrize(
    ("pattern", "folder", "name", "expected"),
    [
        ("*/*.beancount", "backups", BACKUP, True),
        ("*/*", "textmoney-icons", f"{'a' * 64}.json", True),
        ("*/*.beancount", "textmoney-icons", f"{'a' * 64}.json", False),
        ("*.beancount", ".", ".textmoney.beancount.recovery.json", False),
    ],
)
def test_own_files_beside_the_main_file(
    pattern: str, folder: str, name: str, expected: bool
) -> None:
    assert matches("", pattern, folder, name) is expected


def test_an_absolute_pattern() -> None:
    assert matches("", "/home/me/books/*/*", "/home/me/books/backups", BACKUP)
    assert not matches("", "/home/me/books/2026/*", "/home/me/books/backups", BACKUP)
    assert matches("", "/Books/*/*", "/books/Backups", BACKUP, fold=True)
