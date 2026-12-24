"""Which files an `include` names, by the rules Beancount takes from Python's `glob`.

Names are relative to the folder of the main file and `/` separated; `"."` is that folder.
Desktop folders are searched by `glob` itself. These functions are for places that can only be
listed folder by folder (Android), and for asking whether a file about to be made would match.
"""

import posixpath
from collections.abc import Awaitable, Callable, Generator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase

MAX_FILES = 1000


class IncludeProblem(StrEnum):
    """Why an include cannot be followed; each value is its message key."""

    MISSING = "include_missing"
    TWICE = "include_twice"
    UNREADABLE = "include_unreadable"
    NOT_UTF8 = "include_not_utf8"
    ENCRYPTED = "include_encrypted"
    OUTSIDE = "include_outside"
    BACKUP = "include_backup"
    OPEN_QUOTE = "include_open_quote"
    LIMIT = "include_limit"
    BACKUPS_MATCHED = "include_backups_matched"


@dataclass(frozen=True)
class Entry:
    name: str
    is_dir: bool


def join_name(directory: str, name: str) -> str:
    """`name`, written in a file of `directory`, relative to the main file's folder."""
    return posixpath.normpath(posixpath.join(directory, name))


def has_magic(part: str) -> bool:
    return any(char in part for char in "*?[")


def _matches_part(name: str, pattern: str, fold: bool) -> bool:
    if name.startswith(".") and not pattern.startswith("."):
        return False
    if fold:
        return fnmatchcase(name.lower(), pattern.lower())
    return fnmatchcase(name, pattern)


def _walk(directory: str, pattern: str, fold: bool) -> Generator[str, Sequence[Entry], list[str]]:
    """Search part by part. Yields each folder it needs listed and is sent its entries."""
    parts = pattern.split("/")
    current = {join_name("", directory)}
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        following: set[str] = set()
        for folder in sorted(current):
            if part in ("", ".", ".."):
                following.add(join_name(folder, part) if part else folder)
            elif part == "**":
                # This folder and everything below that is not hidden.
                following.add(folder)
                pending = [folder]
                while pending:
                    parent = pending.pop()
                    for entry in (yield parent):
                        if entry.name.startswith("."):
                            continue
                        child = join_name(parent, entry.name)
                        if entry.is_dir:
                            pending.append(child)
                        if entry.is_dir or last:
                            following.add(child)
            else:
                for entry in (yield folder):
                    if not (last or entry.is_dir):
                        continue
                    if (
                        _matches_part(entry.name, part, fold)
                        if has_magic(part)
                        else entry.name == part or fold and entry.name.lower() == part.lower()
                    ):
                        following.add(join_name(folder, entry.name))
        current = following
    return sorted(current)


async def expand(
    directory: str,
    pattern: str,
    listing: Callable[[str], Awaitable[Sequence[Entry]]],
) -> list[str]:
    """Everything `pattern`, written in a file of `directory`, matches: files and folders.

    `listing` returns the entries of a folder, none for one that is not there. The pattern is
    relative; only folders that are needed are listed.
    """
    walk = _walk(directory, pattern, False)
    try:
        folder = next(walk)
        while True:
            folder = walk.send(await listing(folder))
    except StopIteration as done:
        return done.value


def matches(
    pattern_directory: str,
    pattern: str,
    folder: str,
    name: str,
    *,
    fold: bool = False,
) -> bool:
    """Whether `folder`, or the file `name` in it, would be matched once it is there.

    `folder` counts too, as Beancount tries to read a matched folder and fails. An absolute
    pattern is compared with an absolute `folder`. `fold` compares without case, as `glob` does
    on Windows.
    """
    if pattern.startswith("/"):
        pattern_directory, pattern, folder = "", pattern.lstrip("/"), folder.lstrip("/")
    folder = join_name("", folder)
    target = join_name(folder, name)
    parts = target.split("/")
    ancestors = {"/".join(parts[: count + 1]) for count in range(len(parts))}

    def listing(parent: str) -> list[Entry]:
        # A tree that holds only the path of the new file.
        found = []
        for path in sorted(ancestors):
            above, _, child = path.rpartition("/")
            if (above or ".") == parent and child not in (".", ".."):
                found.append(Entry(child, path != target))
        return found

    walk = _walk(pattern_directory, pattern, fold)
    try:
        wanted = next(walk)
        while True:
            wanted = walk.send(listing(wanted))
    except StopIteration as done:
        found = done.value
    if fold:
        return bool({item.lower() for item in found} & {folder.lower(), target.lower()})
    return folder in found or target in found
