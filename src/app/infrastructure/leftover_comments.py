"""Indented comments an old deletion left without an entry, and the one repair of them.

Before #124, deleting a transaction, account, category or budget that held an indented comment
kept that comment with its indentation. When a blank line, a heading, an option, a column-0 comment
or the start of the file stood above the deleted entry, the comment was left indented with no entry
above it. Beancount refuses that, and so does the accounting engine in `engine/`. The established
reader accepts it.

A leftover comment is an indented line, spaces or tabs and then `;`, where the line above does not
belong to a dated entry. Directly under a dated entry an indented comment is valid and is never
touched. The repair removes the leading spaces and tabs of every leftover comment and changes
nothing else: no line is added or removed, and line endings, comment text and every other line stay
as they are.

This module only reads and rewrites text. It has no I/O and no Flet.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

# A column-0 line the readers take whole, and in which a quote starts no string. It is the rule of
# `engine_text` (`_IGNORED_FIRST`).
_IGNORED_FIRST = frozenset("*:#!&%?ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_OUTSIDE_STRING = re.compile(r'[";]')
_INSIDE_STRING = re.compile(r'["\\]')

# What the lines above the current one amount to.
_NONE = 0  # nothing: the start of the file, a blank line, a comment, a heading, an option
_ENTRY = 1  # a dated entry and its indented lines
_ORPHAN = 2  # indented lines with no entry above them, which is a fault of its own


@dataclass(frozen=True)
class CommentRepair:
    """Every leftover comment of a journal, and the journal with them moved to column 0."""

    changes: tuple[tuple[int, str], ...]  # (line from 1, the line now, no line ending), ascending
    text: str  # the repaired journal


def _inside_string(line: str, inside: bool) -> bool:
    """Whether a quoted string is still open at the end of `line`."""
    position = 0
    while True:
        found = (_INSIDE_STRING if inside else _OUTSIDE_STRING).search(line, position)
        if found is None:
            return inside
        mark = found.group()
        if inside:
            if mark == "\\":
                position = found.end() + 1
                continue
            inside = False
        elif mark == ";":
            return False
        else:
            inside = True
        position = found.end()


def open_quote_line(text: str) -> int | None:
    """The line, from 1, where a quoted string is opened that the text never closes."""
    inside = False
    opened = 0
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.removesuffix("\r")
        if not inside and line[:1] in _IGNORED_FIRST | {";"}:
            continue
        position = 0
        while found := (_INSIDE_STRING if inside else _OUTSIDE_STRING).search(line, position):
            mark = found.group()
            position = found.end()
            if inside:
                if mark == "\\":
                    position += 1
                else:
                    inside = False
            elif mark == ";":
                break
            else:
                inside, opened = True, number
    return opened if inside else None


def leftover_lines(source: str) -> tuple[int, ...]:
    """The numbers, from 1, of every leftover comment. Lines are counted by `"\\n"` only."""
    leftovers: list[int] = []
    state = _NONE
    inside = False
    for number, raw in enumerate(source.split("\n"), 1):
        line = raw.removesuffix("\r")
        if inside:
            # The line continues a string: it belongs to the line that opened it.
            inside = _inside_string(line, True)
            continue
        text = line.lstrip(" \t")
        if not text:
            state = _NONE
        elif len(text) < len(line):
            if text[0] == ";":
                if state == _NONE:
                    leftovers.append(number)
                continue
            if state != _ENTRY:
                state = _ORPHAN
            inside = _inside_string(text, False)
        else:
            first = text[0]
            if first.isascii() and first.isdigit():
                state = _ENTRY
                inside = _inside_string(text, False)
            else:
                state = _NONE
                if first != ";" and first not in _IGNORED_FIRST:
                    inside = _inside_string(text, False)
    return tuple(leftovers)


def repaired(source: str, lines: Collection[int]) -> str:
    """`source` with the leading spaces and tabs removed from the numbered lines, and no more."""
    wanted = set(lines)
    if not wanted:
        return source
    parts = source.split("\n")
    for number in wanted:
        parts[number - 1] = parts[number - 1].lstrip(" \t")
    return "\n".join(parts)


def comment_repair(source: str, line: int | None) -> CommentRepair | None:
    """The repair, when `line` is a leftover comment, such as the line a reader refused."""
    if line is None or line < 1:
        return None
    parts = source.split("\n")
    if line > len(parts):
        return None
    text = parts[line - 1].lstrip(" \t")
    if not text.startswith(";") or text == parts[line - 1]:
        return None
    leftovers = leftover_lines(source)
    if line not in leftovers:
        return None
    changes = tuple((number, parts[number - 1].removesuffix("\r")) for number in leftovers)
    return CommentRepair(changes, repaired(source, leftovers))
