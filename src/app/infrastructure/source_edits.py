"""Finds entries from the reader's line positions and changes only their own text.

Lines count from 1 and end at `"\\n"` only, as both readers count them.
"""

import logging
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass

from autobean_refactor import models
from autobean_refactor.parser import Parser
from lark.exceptions import UnexpectedInput

from app.domain.ledger import LedgerError, Transaction
from app.infrastructure.beancount_journal import append, render, replace_directive
from app.infrastructure.journal_rules import SourceIndex

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Chunk:
    """One entry's own text: from its comments up to the next entry's."""

    start: int
    text: str
    file: models.File


def _lost(kind: str, line: int) -> LedgerError:
    logger.warning(
        "An entry to edit was not where the journal index put it (%s, line %s)", kind, line
    )
    return LedgerError("crud_lossless")


def _entries(file: models.File) -> list[models.RawTreeModel]:
    return [
        entry
        for entry in file.raw_directives
        if not isinstance(entry, (models.BlockComment, models.IgnoredLine))
    ]


def _matches(entry: models.Transaction, expected: Transaction) -> bool:
    postings = [
        (posting.account, (posting.currency or "").upper())
        for posting in entry.postings
        if isinstance(posting, models.Posting)
    ]
    return (
        entry.date == expected.date
        and (entry.payee or "") == expected.payee
        and (entry.narration or "") == expected.narration
        and postings == [(posting.account, posting.currency) for posting in expected.postings]
    )


class SourceEdits:
    """One save's changes against one source text."""

    def __init__(self, source: str, index: SourceIndex, parser: Parser) -> None:
        self._source = source
        self._index = index
        self._parser = parser
        # Where line N begins is `_offsets[N - 1]`.
        self._offsets = [0]
        position = source.find("\n")
        while position >= 0:
            self._offsets.append(position + 1)
            position = source.find("\n", position + 1)
        self._starts: dict[int, int] = {}
        # Keyed by position in `index.headers`.
        self._chunks: dict[int, _Chunk] = {}
        self._changes: dict[int, str] = {}
        self._appends: list[str] = []

    def transaction(self, identifier: str, expected: Transaction) -> models.Transaction:
        try:
            number = int(identifier.split("-")[1])
            if not identifier.startswith("source-") or number < 0:
                raise ValueError("invalid source position")
            line = self._index.transactions[number]
        except (ValueError, IndexError) as exc:
            raise LedgerError("crud_transaction_readonly") from exc
        position, entry = self._entry(line, "transaction")
        if (
            identifier.rsplit("-", 1)[-1] != str(self._chunks[position].start)
            or not isinstance(entry, models.Transaction)
            or not _matches(entry, expected)
        ):
            raise _lost("transaction", line)
        return entry

    def declaration(self, account: str) -> models.Open:
        line = self._index.declarations.get(account)
        if line is None:
            raise LedgerError("crud_missing")
        _position, entry = self._entry(line, "open")
        if not isinstance(entry, models.Open) or entry.account != account:
            raise _lost("open", line)
        return entry

    def budget(self, identifier: str) -> models.Custom:
        prefix, _, number = identifier.rpartition("-")
        if (
            prefix != "budget-line"
            or not number.isdigit()
            or int(number) not in self._index.budgets
        ):
            raise LedgerError("crud_missing")
        _position, entry = self._entry(int(number), "budget")
        if not isinstance(entry, models.Custom) or entry.type != "budget":
            raise _lost("budget", int(number))
        return entry

    def options(self, key: str) -> list[models.Option]:
        found: list[models.Option] = []
        for name, line in self._index.options:
            if name != key:
                continue
            _position, entry = self._entry(line, "option")
            if not isinstance(entry, models.Option) or entry.key != key:
                raise _lost("option", line)
            found.append(entry)
        return found

    def change(self, entry: models.RawTreeModel, update: Callable[[], None] | None) -> None:
        """Apply `update` to an entry given out here, or delete it when there is none."""
        position = next(
            position
            for position, chunk in self._chunks.items()
            if any(item is entry for item in _entries(chunk.file))
        )
        if position in self._changes:
            raise LedgerError("crud_lossless")
        self._changes[position] = replace_directive(
            self._chunks[position].text,
            entry,
            update,
            newline="\r\n" if "\r\n" in self._source else "\n",
        )

    def append(self, text: str) -> None:
        self._appends.append(text)

    def referenced(self, identifier: str, besides: models.Open) -> bool:
        """Whether anything but `besides` names this account, outside comments."""
        # A longer account name that merely starts or ends the same way is not an occurrence.
        pattern = rf"(?<![\w:-]){re.escape(identifier)}(?![\w:-])"
        searched: set[int] = set()
        for match in re.finditer(pattern, self._source):
            position = self._position(bisect_right(self._offsets, match.start()))
            if position in searched:
                continue
            searched.add(position)
            if position < 0:
                end = self._start(0) if self._index.headers else None
                text = self._source[: None if end is None else self._offsets[end - 1]]
                file = self._parse(text, "head", 1)
            else:
                file = self._chunk(position, "directive").file
            if any(
                isinstance(token, (models.Account, models.EscapedString))
                and token.value == identifier
                for entry in file.raw_directives
                if entry is not besides
                for token in entry.tokens
            ):
                return True
        return False

    def result(self) -> str:
        source = self._source
        limit = len(source)
        for position in sorted(self._changes, reverse=True):
            chunk = self._chunks[position]
            start = self._offsets[chunk.start - 1]
            end = start + len(chunk.text)
            assert end <= limit, "changed entries overlap"
            source = source[:start] + self._changes[position] + source[end:]
            limit = start
        for text in self._appends:
            source = append(source, text)
        return source

    def _line(self, number: int) -> str:
        end = self._offsets[number] if number < len(self._offsets) else len(self._source)
        return self._source[self._offsets[number - 1] : end]

    def _comment_start(self, line: int) -> int:
        """The first of the column-0 `;` lines directly above a line, as `engine/` walks back."""
        while line > 1 and self._line(line - 1).startswith(";"):
            line -= 1
        return line

    def _start(self, position: int) -> int:
        """The first line of the entry at `index.headers[position]`, its comments included."""
        if (start := self._starts.get(position)) is not None:
            return start
        headers = self._index.headers
        line = headers[position]
        if not 1 <= line <= len(self._offsets):
            raise _lost("directive", line)
        start = self._comment_start(line)
        above = self._line(line - 1) if line > 1 else ""
        if start == line and above[:1] in (" ", "\t") and above.lstrip().startswith(";"):
            # An indented comment belongs to the entry above or to this one, depending on what
            # precedes it. `JournalCodec` accepts both, so the parser is asked which it is.
            base = self._comment_start(headers[position - 1]) if position else 1
            end = (
                self._offsets[self._comment_start(headers[position + 1]) - 1]
                if position + 1 < len(headers)
                else len(self._source)
            )
            file = self._parse(self._source[self._offsets[base - 1] : end], "directive", line)
            entries = _entries(file)
            if not entries:
                raise _lost("directive", line)
            first = entries[-1].first_token
            start = base + entries[-1].token_store.get_position(first).line
        self._starts[position] = start
        return start

    def _position(self, line: int) -> int:
        """Which header's text holds a line; -1 for the head of the file."""
        headers = self._index.headers
        position = bisect_right(headers, line) - 1
        if position + 1 < len(headers) and line >= self._start(position + 1):
            return position + 1
        return position

    def _parse(self, text: str, kind: str, line: int) -> models.File:
        try:
            file = self._parser.parse(text, models.File)
        except (UnexpectedInput, ValueError):
            raise _lost(kind, line) from None
        if render(file) != text:
            raise _lost(kind, line)
        return file

    def _chunk(self, position: int, kind: str) -> _Chunk:
        if (chunk := self._chunks.get(position)) is not None:
            return chunk
        headers = self._index.headers
        start = self._start(position)
        if position + 1 < len(headers):
            end = self._offsets[self._start(position + 1) - 1]
        else:
            end = len(self._source)
        text = self._source[self._offsets[start - 1] : end]
        file = self._parse(text, kind, headers[position])
        if len(_entries(file)) != 1:
            raise _lost(kind, headers[position])
        chunk = self._chunks[position] = _Chunk(start, text, file)
        return chunk

    def _entry(self, line: int, kind: str) -> tuple[int, models.RawTreeModel]:
        headers = self._index.headers
        position = bisect_left(headers, line)
        if position == len(headers) or headers[position] != line:
            raise _lost(kind, line)
        return position, _entries(self._chunk(position, kind).file)[0]
