"""Finds entries from the reader's line positions and changes only their own text.

Lines count from 1 and end at `"\\n"` only, as both readers count them.
"""

import logging
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from autobean_refactor import models
from autobean_refactor.parser import Parser
from lark.exceptions import UnexpectedInput

from app.domain.budgets import Budget
from app.domain.category_migration import CategoryMigration, migrated_category
from app.domain.ledger import LedgerError, Transaction, account_path
from app.infrastructure.beancount_journal import (
    entry_text,
    parse_budget,
    render,
    replace_directive,
)
from app.infrastructure.journal_files import JournalText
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


def _nodes(entry: models.Transaction) -> list[models.Posting]:
    return [posting for posting in entry.postings if isinstance(posting, models.Posting)]


def _lines_match(
    nodes: Sequence[models.Posting], expected: Transaction, origins: tuple[int, ...] | None
) -> bool:
    """Whether the written postings are the transaction's postings.

    Without `origins` each posting has its own written one, with the same account and currency.
    With them (a transaction with a left-out amount) `origins[i]` is the written posting that
    posting `i` comes from. A posting written in full stands for exactly one posting. One that
    leaves out its number or currency may stand for several (several currencies) or none (worked
    out as zero), and a currency it does write must be the posting's.
    """
    if origins is None:
        return [(node.account, (node.currency or "").upper()) for node in nodes] == [
            (posting.account, posting.currency) for posting in expected.postings
        ]
    if len(origins) != len(expected.postings) or not all(0 <= at < len(nodes) for at in origins):
        return False
    for at, posting in zip(origins, expected.postings, strict=True):
        node = nodes[at]
        if node.account != posting.account:
            return False
        if node.currency is not None and node.currency.upper() != posting.currency:
            return False
    return all(
        origins.count(at) == 1
        for at, node in enumerate(nodes)
        if node.number is not None and node.currency is not None
    )


def _matches(
    entry: models.Transaction, expected: Transaction, origins: tuple[int, ...] | None
) -> bool:
    return (
        entry.date == expected.date
        and (entry.payee or "") == expected.payee
        and (entry.narration or "") == expected.narration
        and _lines_match(_nodes(entry), expected, origins)
    )


class SourceEdits:
    """One save's changes against a journal's files, read as one text.

    `index` counts its lines in that text and holds the statements the reader did not see (see
    `journal_files.with_hidden`). Every change stays in the file of its entry.
    """

    def __init__(self, files: JournalText, index: SourceIndex, parser: Parser) -> None:
        self._files = files
        source = self._source = files.source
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
        # Which position holds an entry given out here, by the entry's identity.
        self._owners: dict[int, int] = {}
        self._changes: dict[int, str] = {}
        # The own text each changed entry has in the result, by position.
        self._texts: dict[int, str] = {}
        # (file, text); None is the main file.
        self._appends: list[tuple[str | None, str]] = []

    @property
    def files(self) -> JournalText:
        return self._files

    @property
    def source(self) -> str:
        """The text these edits apply to."""
        return self._source

    def file_of(self, entry: models.RawTreeModel) -> str:
        """The name of the file that holds an entry given out here."""
        position = self._owners.get(id(entry))
        if position is None:
            raise LedgerError("crud_lossless")
        return self._files.parts[self._part(position)].name

    def _part(self, position: int) -> int:
        return self._files.part_of(self._chunks[position].start)

    def _newline(self, position: int) -> str:
        return "\r\n" if "\r\n" in self._files.parts[self._part(position)].text else "\n"

    def _ordinal(self, identifier: str) -> int:
        """The position of a transaction among the transactions, from its identifier."""
        try:
            number = int(identifier.split("-")[1])
            if not identifier.startswith("source-") or not 0 <= number < len(
                self._index.transactions
            ):
                raise ValueError("invalid source position")
        except (ValueError, IndexError) as exc:
            raise LedgerError("crud_transaction_readonly") from exc
        return number

    def transaction(self, identifier: str, expected: Transaction) -> models.Transaction:
        number = self._ordinal(identifier)
        line = self._index.transactions[number]
        position, entry = self._entry(line, "transaction")
        if (
            identifier.rsplit("-", 1)[-1] != str(self._chunks[position].start)
            or not isinstance(entry, models.Transaction)
            or not _matches(entry, expected, self._index.filled.get(number))
        ):
            raise _lost("transaction", line)
        return entry

    def postings(self, identifier: str, entry: models.Transaction) -> list[models.Posting]:
        """The written postings of a transaction given out here, one per posting of its domain
        transaction and in its order.

        A written posting that stands for several postings repeats, and one worked out as zero
        is absent; both only happen when the transaction leaves an amount out.
        """
        nodes = _nodes(entry)
        origins = self._index.filled.get(self._ordinal(identifier))
        return nodes if origins is None else [nodes[at] for at in origins]

    def declared(self, account: str) -> bool:
        """Whether the journal opens this account; nothing is parsed."""
        return account in self._index.declarations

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

    def balance(self, identifier: str) -> models.Balance:
        prefix, _, number = identifier.rpartition("-")
        if (
            prefix != "balance-line"
            or not number.isdigit()
            or int(number) not in self._index.balances
        ):
            raise LedgerError("crud_missing")
        _position, entry = self._entry(int(number), "balance")
        if not isinstance(entry, models.Balance):
            raise _lost("balance", int(number))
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
        position = self._given(entry)
        self._changes[position] = replace_directive(
            self._chunks[position].text, entry, update, newline=self._newline(position)
        )
        if update is not None:
            self._texts[position] = entry_text(entry)

    def replace(self, entry: models.RawTreeModel, text: str) -> None:
        """Write `text` in place of the own text of an entry given out here.

        `text` has `"\\n"` line endings; the comments around the entry and everything after it
        stay as they are.
        """
        position = self._given(entry)
        self._changes[position] = replace_directive(
            self._chunks[position].text, entry, None, newline=self._newline(position), text=text
        )
        self._texts[position] = text.replace("\r\n", "\n")

    def entry_text(self, entry: models.RawTreeModel) -> str:
        """The own text a changed entry has in the result, with `"\\n"` line endings."""
        position = self._owners.get(id(entry))
        if position is None or position not in self._texts:
            raise LedgerError("crud_lossless")
        return self._texts[position]

    @property
    def changed_texts(self) -> tuple[str, ...]:
        """The own text of every entry given a new text, in file order; deletions give none."""
        return tuple(self._texts[position] for position in sorted(self._texts))

    @property
    def changed(self) -> int:
        """How many entries are changed or deleted."""
        return len(self._changes)

    @property
    def appended(self) -> bool:
        """Whether anything is added to the end of the journal."""
        return bool(self._appends)

    def _given(self, entry: models.RawTreeModel) -> int:
        position = self._owners.get(id(entry))
        if position is None or position in self._changes:
            raise LedgerError("crud_lossless")
        return position

    def mentioning(self, text: str) -> list[models.RawTreeModel]:
        """The entries whose own text holds `text`, each once, in file order.

        Comments and strings count: the caller decides what in an entry really names it.
        """
        found: list[models.RawTreeModel] = []
        hit = self._source.find(text)
        while hit >= 0:
            position = self._position(bisect_right(self._offsets, hit))
            if position < 0:
                self._check_head()
            else:
                found.append(_entries(self._chunk(position, "directive").file)[0])
            # Each text is visited once: carry on from where the next entry's text begins.
            following = position + 1
            if following < len(self._index.headers):
                resume = self._offsets[self._start(following) - 1]
            else:
                resume = len(self._source)
            hit = self._source.find(text, max(resume, hit + 1))
        return found

    def append(self, text: str, into: str | None = None) -> None:
        """Add `text` to the end of the file `into`; None is the main file."""
        self._appends.append((into, text))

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
            file = self._head() if position < 0 else self._chunk(position, "directive").file
            if any(
                isinstance(token, (models.Account, models.EscapedString))
                and token.value == identifier
                for entry in file.raw_directives
                if entry is not besides
                for token in entry.tokens
            ):
                return True
        return False

    def result(self) -> JournalText:
        texts: dict[int, str] = {}
        limit = len(self._source)
        for position in sorted(self._changes, reverse=True):
            chunk = self._chunks[position]
            part = self._part(position)
            start = self._offsets[chunk.start - 1]
            end = start + len(chunk.text)
            assert end <= limit, "changed entries overlap"
            limit = start
            base = self._files.spans[part][0]
            text = texts.get(part, self._files.parts[part].text)
            texts[part] = text[: start - base] + self._changes[position] + text[end - base :]
        result = self._files.with_texts(
            {self._files.parts[part].name: text for part, text in texts.items()}
        )
        for into, text in self._appends:
            result = result.appended(self._files.parts[0].name if into is None else into, text)
        return result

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

    def _head(self) -> models.File:
        """The text before the first entry's own text."""
        end = self._start(0) if self._index.headers else None
        text = self._source[: None if end is None else self._offsets[end - 1]]
        return self._parse(text, "head", 1)

    def _check_head(self) -> None:
        """The head of the file holds comments and headings; an entry there is out of step."""
        if _entries(self._head()):
            raise _lost("head", 1)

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
        # An entry's text ends where the next one begins, or where its file does.
        end = self._files.spans[self._files.part_of(start)][1]
        if position + 1 < len(headers):
            end = min(end, self._offsets[self._start(position + 1) - 1])
        text = self._source[self._offsets[start - 1] : end]
        file = self._parse(text, kind, headers[position])
        if len(_entries(file)) != 1:
            raise _lost(kind, headers[position])
        chunk = self._chunks[position] = _Chunk(start, text, file)
        self._owners[id(_entries(file)[0])] = position
        return chunk

    def _entry(self, line: int, kind: str) -> tuple[int, models.RawTreeModel]:
        headers = self._index.headers
        position = bisect_left(headers, line)
        if position == len(headers) or headers[position] != line:
            raise _lost(kind, line)
        return position, _entries(self._chunk(position, kind).file)[0]


def category_migration(
    edits: SourceEdits, budgets: Sequence[Budget], original: str, target: str
) -> tuple[CategoryMigration, JournalText]:
    """Move a category and everything under it, changing only the entries that name it.

    Returns the plan and the files as it would leave them. `budgets` are the loaded journal's; a
    quoted budget account written with escapes does not contain the name literally, so those are
    found through them.
    """

    def moves(identifier: str) -> bool:
        return migrated_category(identifier, original, target) != identifier

    root = original.split(":")[0]
    if root not in {"Expenses", "Income"} or not edits.declared(original):
        raise LedgerError("crud_missing")
    if (
        account_path(target, root) != target
        or target.split(":")[0] != root
        or target == original
        or target.startswith(original + ":")
    ):
        raise LedgerError("category_migration_target_invalid")
    parent = target.rsplit(":", 1)[0]
    if parent != root and (
        not edits.declared(parent)
        or edits.declaration(parent).meta.get("textmoney-active") is False
    ):
        raise LedgerError("category_migration_target_invalid")
    named = edits.mentioning(target) + [
        edits.budget(budget.id)
        for budget in budgets
        if budget.account == target or budget.account.startswith(target + ":")
    ]
    for entry in named:
        identifiers = [token.value for token in entry.tokens if isinstance(token, models.Account)]
        identifiers += [value.value for value in _quoted_budget_account(entry)]
        if any(
            (identifier == target or identifier.startswith(target + ":")) and not moves(identifier)
            for identifier in identifiers
        ):
            raise LedgerError("category_migration_collision")
    affected = edits.mentioning(original) + [
        edits.budget(budget.id) for budget in budgets if moves(budget.account)
    ]
    categories = transactions = counted_budgets = references = 0
    for entry in {id(entry): entry for entry in affected}.values():
        accounts = [
            token
            for token in entry.tokens
            if isinstance(token, models.Account) and moves(token.value)
        ]
        quoted = [value for value in _quoted_budget_account(entry) if moves(value.value)]
        if isinstance(entry, models.Open):
            categories += moves(entry.account)
        elif isinstance(entry, models.Transaction):
            transactions += bool(accounts)
        elif isinstance(entry, models.Custom) and entry.type == "budget":
            counted_budgets += moves(parse_budget(entry).account)
        if accounts or quoted:
            references += len(accounts) + len(quoted)

            def update(
                accounts: list[models.Account] = accounts,
                quoted: list[models.EscapedString] = quoted,
            ) -> None:
                for token in (*accounts, *quoted):
                    token.value = migrated_category(token.value, original, target)

            edits.change(entry, update)
    result = edits.result()
    plan = CategoryMigration(
        original,
        target,
        edits.source,
        result.source,
        categories,
        transactions,
        counted_budgets,
        references,
        result.changed_from(edits.files),
    )
    return plan, result


def _quoted_budget_account(entry: models.RawTreeModel) -> list[models.EscapedString]:
    """The account of a budget when it is written as a quoted string."""
    if not isinstance(entry, models.Custom) or entry.type != "budget":
        return []
    return [value for value in entry.raw_values[:1] if isinstance(value, models.EscapedString)]
