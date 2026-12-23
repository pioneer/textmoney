"""The journal as the accounting engine reads it: the same lines, a few tokens written its way.

The engine in `engine/` refuses a few ordinary ways of writing a Beancount journal that the
established reader and Beancount accept. `engine_text` returns a copy in which exactly those are
written the way the engine takes. Only this copy goes to the engine; the file, `Journal.source`,
saves and the established reader never see it. A line break is never added or removed, so a line
number the engine reports is a line number of the file. Where a change alters a length, `EngineText`
maps a byte offset back.

What changes (anything else, including all text in comments, ignored lines and descriptions, stays):
- a heading on the first line (`* Accounts`, `# Accounts`) becomes spaces. It is not turned into a
  `;` comment: a comment directly above a transaction is part of its identity;
- a directive date at the start of a line with a one-digit month or day (`2026-1-2`) gets a
  leading zero, and a `/` in it becomes `-` (the engine refuses `2026/01/02` on `price` and
  `custom` lines);
- `\\q` and the other backslashes the established reader reads as the character itself lose the
  backslash inside quoted text. `\\0`-`\\7`, `\\u`, `\\v` and `\\x`, which the engine reads as other
  characters, stay: the reader refuses them;
- an `option "operating_currency"` value such as `"usd"` or `"brk.b"` is upper-cased, padded to its
  length, also when a backslash dropped above stood in the value or in the option's name;
- an `option` line that says again what an earlier one said becomes spaces, in `text` only
  (`ledgermill-beancount-parser` 0.16.4 refuses the second; Beancount and the established reader
  take it). `data` keeps the line: the reader and saves find every option line there. The same
  option with another value stays, and is refused where the engine refuses it;
- a last line of only spaces and tabs, with no line break after it, loses them. Ledgermill takes
  such a line for the start of an indented line that never comes (`ledgermill-beancount-parser`
  0.16.4); Beancount and the established reader read it as a blank line.
"""

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from heapq import merge
from itertools import chain
from typing import NamedTuple

from app.domain.ledger import LedgerError, journal_currency

_MARKS = b"*#!&?%"
# A tag as Beancount reads it. `#` followed by one is not a heading.
_TAG = re.compile(rb"[A-Za-z0-9_/.-]")
# A column-0 line the established reader ignores (`beancount.lark`, `IGNORED`).
_IGNORED_FIRST = frozenset(b"*:#!&%?ABCDEFGHIJKLMNOPQRSTUVWXYZ")
# A directive date the engine does not take as written: a `/` in it, or a month or day of one digit.
_DATE = (
    rb"[0-9]{4}(?:/[0-9]{1,2}[-/][0-9]{1,2}|-[0-9]{1,2}/[0-9]{1,2}"
    rb"|-(?:[0-9]-[0-9]{1,2}|[0-9]{2}-[0-9]))(?=[ \t])"
)
_DATE_AT = re.compile(_DATE)
# What may start such a date, after a line break. Cheap to scan, a few more are found than there
# are: `_DATE_AT` decides. One pattern for all candidates is four times slower on 4 MB.
_COARSE_DATE = re.compile(rb"\n[0-9]{4}(?:/|-(?:[0-9][-/]|[0-9]{2}(?:/|-[0-9][ \t])))")
_SHORT_DATE = re.compile(rb"([0-9]{4})([-/])([0-9]{1,2})([-/])([0-9]{1,2})")
_ESCAPE_CANDIDATE = re.compile(rb"\\[^\"\\/bfnrt'0-7uvx\n]")
_OPTION_LITERAL = b'"operating_currency"'
_OPTION = re.compile(rb'"operating_currency"(?=[ \t]*"(?![A-Z]{3}")[^"\\\n]*")')
_OPTION_VALUE = re.compile(rb'[ \t]*("([^"\\\n]*)")')
_OPTION_LINE = re.compile(rb"option[ \t]*")
# A whole `option` line: its name, its value and nothing else but a comment.
_OPTION_ENTRY = re.compile(
    rb'option[ \t]*"((?:[^"\\\n]|\\.)*)"[ \t]*"((?:[^"\\\n]|\\.)*)"[ \t]*(?:;[^\n]*)?(?=\r?\n|\r?$)'
)
# What is not in a string, as far as one candidate: strings and comments are taken whole, and so is
# an ignored line, so that a quote inside one starts nothing.
_OUTSIDE = re.compile(
    rb'(?:[^"\n;]++|"(?:[^"\\]++|\\.)*+"|;[^\n]*+|\n(?:[*:#!&%?A-Z][^\n]*+)?)*+', re.DOTALL
)
_STRING = re.compile(rb'"(?:[^"\\]++|\\.)*+"', re.DOTALL)
_ESCAPE = re.compile(rb"\\(.)", re.DOTALL)
_KEPT = frozenset(b"\"\\/bfnrt'01234567uvx\n")
_NOT_CR = re.compile(rb"[^\r]")


class Shift(NamedTuple):
    """A change that made the copy longer or shorter."""

    start: int  # where the changed text starts in the copy
    end: int  # where it ends in the copy; `start == end` for a dropped backslash
    added: int  # bytes added by this and all earlier changes; negative when the copy is shorter


@dataclass(frozen=True)
class EngineText:
    """The journal as the engine reads it."""

    text: str  # what the engine is given
    # `text` as UTF-8, but still with the option lines `text` leaves blank or, at the end, out.
    data: bytes
    shifts: tuple[Shift, ...] = ()  # ascending; empty when no change altered a length

    def original_offset(self, offset: int) -> int:
        """The byte offset in the journal for a byte offset in the copy.

        An offset inside a widened date is the place where the date was widened.
        """
        index = bisect_right(self.shifts, offset, key=lambda shift: shift.end)
        before = self.shifts[index - 1].added if index else 0
        if index < len(self.shifts) and self.shifts[index].start <= offset:
            return self.shifts[index].start - before
        return offset - before


def engine_text(text: str) -> EngineText:
    """The copy to hand the engine; the same `text` object when nothing needs changing."""
    data = text.encode("utf-8")
    edits: list[tuple[int, int, bytes]] = []
    resolved = 0
    if data[:1] and data[0] in _IGNORED_FIRST:
        end = data.find(b"\n")
        end = len(data) if end < 0 else end
        if _is_heading(data):
            edits.append((0, end, _NOT_CR.sub(b" ", data[:end])))
        # Nothing on the first line is read any other way.
        resolved = end
    candidates = _candidates(data)
    first = next(candidates, None)
    if first is not None:
        edits.extend(_edits(data, resolved, chain([first], candidates)))
    prepared = _apply(data, edits) if edits else EngineText(text, data)
    # In this order: two lines may say the same only once their codes are capitals.
    return _once(_capitalized(prepared, resolved), resolved)


def _is_heading(data: bytes) -> bool:
    """Whether the first line is a heading that Beancount takes: a mark and some text."""
    if data[0] not in _MARKS:
        return False
    second, third = data[1:2], data[2:3]
    if second in {b"", b"\n"} or (second == b"\r" and third in {b"", b"\n"}):
        return False
    return not (data[0:1] == b"#" and _TAG.match(second))


def _candidates(data: bytes) -> Iterator[tuple[int, str]]:
    """Where something may have to change, in file order, as (offset, kind)."""
    dates = (
        (match.start() + 1, "date")
        for match in _COARSE_DATE.finditer(data)
        if _DATE_AT.match(data, match.start() + 1)
    )
    first = [(0, "date")] if _DATE_AT.match(data) else []
    escapes = ((match.start(), "escape") for match in _ESCAPE_CANDIDATE.finditer(data))
    return merge(chain(first, dates), escapes, _trailing_blank(data))


def _capitalized(prepared: EngineText, resolved: int) -> EngineText:
    """`prepared` with each lowercase operating currency in capitals.

    Done on the copy, where a needless backslash in a value or an option name is gone. A change
    here keeps the length, so the shifts stay right.
    """
    candidates = ((match.start(), "option") for match in _OPTION.finditer(prepared.data))
    first = next(candidates, None)
    if first is None:
        return prepared
    edits = list(_edits(prepared.data, resolved, chain([first], candidates)))
    if not edits:
        return prepared
    copy = _apply(prepared.data, edits)
    return EngineText(copy.text, copy.data, prepared.shifts)


def _once(prepared: EngineText, resolved: int) -> EngineText:
    """`prepared` giving the engine each `option` line once; a later copy of one is blank."""
    data = prepared.data
    starts = list(_option_lines(data))
    if len(starts) < 2:
        return prepared
    seen: set[tuple[bytes, ...]] = set()
    repeats: list[tuple[int, int]] = []
    for start, end, _ in _edits(data, resolved, ((start, "entry") for start in starts)):
        entry = _OPTION_ENTRY.match(data, start)
        if entry is None:
            continue  # A backslash the first pass left, in a journal that is refused anyway.
        if entry.groups() in seen:
            repeats.append((start, end))
        seen.add(entry.groups())
    if not repeats:
        return prepared
    copy = bytearray(data)
    for start, end in reversed(repeats):
        # Spaces on a last line with no line break are refused; nothing follows to move.
        copy[start:end] = b"" if end == len(data) else _NOT_CR.sub(b" ", data[start:end])
    return EngineText(copy.decode("utf-8"), data, prepared.shifts)


def _option_lines(data: bytes) -> Iterator[int]:
    """Where a line starts with `option`; `bytes.find` is far quicker than a pattern on 4 MB."""
    if data.startswith(b"option"):
        yield 0
    found = data.find(b"\noption")
    while found >= 0:
        yield found + 1
        found = data.find(b"\noption", found + 1)


def _trailing_blank(data: bytes) -> Iterator[tuple[int, str]]:
    """The start of a last line of only spaces and tabs, when it has no line break after it."""
    if data[-1:] not in {b" ", b"\t"}:
        return
    start = len(data.rstrip(b" \t"))
    if start and data[start - 1] == ord("\n"):
        yield start, "end"


def _outside(data: bytes, start: int, stop: int) -> int:
    """How far from `start` the text up to `stop` is outside every string; a quote ends it."""
    match = _OUTSIDE.match(data, start, stop)
    assert match is not None, "the pattern can match nothing"
    return match.end()


def _edits(
    data: bytes, resolved: int, candidates: Iterator[tuple[int, str]]
) -> Iterator[tuple[int, int, bytes]]:
    """The changes at the candidates that are not in a string, a comment or an ignored line.

    `resolved` is a place that is known to be outside every string.
    """
    for position, kind in candidates:
        if position < resolved:
            continue
        while (quote := _outside(data, resolved, position)) != position:
            # The candidate is in the string that opens at `quote`: take the string whole.
            string = _STRING.match(data, quote)
            if string is None:
                return  # Never closed: the journal is refused anyway.
            for escape in _ESCAPE.finditer(data, quote + 1, string.end() - 1):
                if escape[1][0] not in _KEPT:
                    yield escape.start(), escape.start() + 1, b""
            resolved = string.end()
            if position < resolved:
                break
        else:
            resolved = position
            if kind == "date":
                yield from _widened(data, position)
            elif kind == "option":
                resolved = position + len(_OPTION_LITERAL)
                yield from _currency(data, resolved)
            elif kind == "entry":
                if entry := _OPTION_ENTRY.match(data, position):
                    resolved = entry.end()
                    yield position, resolved, entry[0]
            elif kind == "end":
                resolved = len(data)
                yield position, len(data), b""
            else:
                # A backslash outside a string is in a comment or in a line nothing reads.
                line_end = data.find(b"\n", position)
                resolved = len(data) if line_end < 0 else line_end


def _widened(data: bytes, start: int) -> Iterator[tuple[int, int, bytes]]:
    date = _SHORT_DATE.match(data, start)
    assert date is not None
    for separator, number in ((2, 3), (4, 5)):
        if date[separator] == b"/":
            yield date.start(separator), date.end(separator), b"-"
        if date.end(number) - date.start(number) == 1:
            yield date.start(number), date.start(number), b"0"


def _currency(data: bytes, start: int) -> Iterator[tuple[int, int, bytes]]:
    """The value of an `option "operating_currency"` line, written as the engine takes it."""
    line = data.rfind(b"\n", 0, start - len(_OPTION_LITERAL)) + 1
    prefix = _OPTION_LINE.match(data, line)
    value = _OPTION_VALUE.match(data, start)
    if prefix is None or prefix.end() != start - len(_OPTION_LITERAL) or value is None:
        return
    try:
        code = journal_currency(value[2].decode("utf-8")).encode("ascii")
    except (LedgerError, UnicodeError):
        return  # Refused with its own reason.
    padding = len(value[1]) - len(code) - 2
    if value[1] != b'"' + code + b'"' and padding >= 0:
        yield value.start(1), value.end(1), b'"' + code + b'"' + b" " * padding


def _apply(data: bytes, edits: list[tuple[int, int, bytes]]) -> EngineText:
    parts: list[bytes] = []
    shifts: list[Shift] = []
    last, length, added = 0, 0, 0
    for start, end, replacement in edits:
        parts.append(data[last:start])
        length += start - last
        parts.append(replacement)
        if len(replacement) != end - start:
            added += len(replacement) - (end - start)
            shifts.append(Shift(length, length + len(replacement), added))
        length += len(replacement)
        last = end
    parts.append(data[last:])
    copy = b"".join(parts)
    return EngineText(copy.decode("utf-8"), copy, tuple(shifts))
