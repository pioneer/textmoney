"""Reading a journal with the Ledgermill engine: the same `Ledger` as `JournalCodec`, much faster.

There is one way of reading. A journal is either read or refused with a reason; nothing falls back
to another conversion or to the other reader. Import this module only through
`app.infrastructure.engines`, so that the app starts in builds without the engine.

The engine reads a copy prepared by `engine_text`: the same lines, a few tokens written its way.

Transactions arrive from Rust as ready rows. The few other directives, and whatever Rust does not
judge itself (calculations, unusual clocks, the refused transaction), are handled here in file
order, so that the earliest problem in the file is the one reported.

A `balance` becomes a `BalanceCheck`. Whether it passes is the engine's finding, `assertion-failed`,
which marks the check instead of refusing the journal: a journal that fails a check is still the
user's to open and fix. The engine's other findings about a `balance` (an account not yet open, a
currency the account does not declare, two different amounts for one day) are refused at the line.

An `open` may declare no currency (any is allowed), one, or several, and an `Expenses:` or `Income:`
category may declare some. `Ledger.balances` refuses a posting in a currency its account or category
does not take, so a transaction fails like any other the whole-ledger check finds; the engine's own
`currency-not-allowed` finding, which also covers a `balance`, gets the same reason.

A `pad` adds the transaction Ledgermill works out for it, as Beancount does. It is a read-only
`"padding"` transaction after the written ones, with the pad's own line behind its id, and is never
written to the file. A pad that adds nothing is refused at its line.

A `close` gives its account or category a closing day: that day still counts as open, and a later
transaction is refused. Closing is separate from the Active setting. Any `Equity:` account may be
declared, with currencies and a `close`; the others are read-only names and their transactions are
`"external"`. Only the two equity accounts that TextMoney writes to cannot be closed.

Currency codes follow Beancount's syntax (`journal_currency`): `VT`, `BRK.B` and `VANGUARD` open.

An amount the journal leaves out is the engine's own: Rust takes it from Ledgermill's booking of the
same text, so it is what Beancount works out. The file keeps it left out; `SourceIndex.filled` says
which written posting each posting comes from, so that edits find their lines.
"""

import json
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import textmoney_engine

from app.domain.balance_checks import BalanceCheck
from app.domain.budgets import Budget, Price, interval_name
from app.domain.ledger import (
    ADJUSTMENTS,
    CURRENCY_NOT_ALLOWED,
    EQUITY,
    UNUSED_PAD_REASON,
    Account,
    Category,
    EquityAccount,
    JournalRefused,
    Ledger,
    LedgerError,
    Padding,
    Posting,
    Transaction,
    account_path,
    display_name,
    journal_currency,
)
from app.infrastructure.engine_text import EngineText, engine_text
from app.infrastructure.journal_rules import (
    PRESERVED,
    SourceIndex,
    arithmetic_error,
    budget_settings,
    check_balances,
    common_kind,
    currency_precisions,
    entry_error,
    infer_transaction_kind,
    resolve_related_expenses,
    syntax_error,
    transaction_clock,
)

logger = logging.getLogger(__name__)

_BOM = "﻿"
_PRAGMA_WORDS = rb"(?:option|include|plugin|pushtag|poptag|pushmeta|popmeta)(?![\w-])"
_PRAGMA_LINE = re.compile(rb"^" + _PRAGMA_WORDS, re.MULTILINE)
# Strings, comments and ignored heading lines are matched so that a word inside them is not.
_PRAGMA = re.compile(
    rb'"(?:[^"\\]|\\.)*"|;[^\n]*|^[*#:!&%?][^\n]*|^(?P<pragma>' + _PRAGMA_WORDS + rb")",
    re.MULTILINE | re.DOTALL,
)
_OPTION = re.compile(rb'option\s*"((?:[^"\\]|\\.)*)"\s*"((?:[^"\\]|\\.)*)"')
# What the engine takes without complaint although `JournalCodec` refuses it or reads it
# differently:
# - an indented line starting with `:`, `^` or `#`, which it may silently skip;
# - a metadata key with a space before its colon;
# - an indented line after a column-0 line that Beancount ignores, which it joins to the entry
#   above;
# - the escapes `\\0`-`\\7`, `\\u`, `\\v` and `\\x`, which it decodes into other characters.
# Searched for in a newline followed by the journal: a literal first character is much faster.
_SUSPECT = re.compile(
    rb"\n(?:[ \t]+(?:[:^#]|[a-z][A-Za-z0-9_-]*[ \t]+:)|[:!&%?][^\n]*\n(?=[ \t;:!&%?*#]))"
)
_SUSPECT_ESCAPE = re.compile(rb"\\[0-7uvx]")
_SOURCE = re.compile(
    rb'(?P<string>"(?:[^"\\]|\\.)*")|;[^\n]*'
    rb"|^[:!&%?][^\n]*\n(?:(?:[ \t]*;|[*#:!&%?])[^\n]*\n)*(?=(?P<orphan>[ \t]+)[^ \t\r\n;])"
    rb"|^[*#:!&%?][^\n]*|^[ \t]+(?P<stray>[:^#]|[a-z][A-Za-z0-9_-]*(?=[ \t]+:))",
    re.MULTILINE | re.DOTALL,
)
_ESCAPE = re.compile(rb"\\(.)", re.DOTALL)
# Characters `JournalCodec` takes as line breaks: in a comment on a line of its own, with more text
# after one, it refuses the journal without naming a line. A lone carriage return it refuses in any
# comment, and names the line.
_BREAKS = rb"[\x0b\x0c\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]"
_ODD = (b"\x0b", b"\x0c", b"\x1c", b"\x1d", b"\x1e", b"\xc2\x85", b"\xe2\x80\xa8", b"\xe2\x80\xa9")
_UNNAMED_BREAK = re.compile(rb"(?:" + _BREAKS + rb")(?!\r?\Z)")
_COMMENT = re.compile(
    rb'"(?:[^"\\]|\\.)*"|^[*#:!&%?][^\n]*|(?P<comment>;[^\n]*)', re.MULTILINE | re.DOTALL
)
_DATED = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}[ \t]+(\S+)")
# Directives that carry no account and no money the app needs beyond what is read above them.
_SAFE = {"note", "event", "price", "commodity", "custom", "document", "query"}
# The options that change nothing in how a journal is read. The list is Ledgermill's own
# (`HARMLESS_OPTIONS` in its `beancount/text.rs`): a Ledgermill upgrade must check it again.
# Every other option is refused, naming it, including the ones the engine itself refuses and the
# ones that rename the account roots, which TextMoney relies on.
_SUPPORTED_OPTIONS = frozenset(
    {
        "title",
        "operating_currency",
        "render_commas",
        "documents",
        "booking_method",
        "long_string_maxlines",
        "conversion_currency",
        "account_previous_balances",
        "account_previous_earnings",
        "account_previous_conversions",
        "account_current_earnings",
        "account_current_conversions",
        "account_unrealized_gains",
        "account_rounding",
    }
)
_UNSUPPORTED = "Unsupported accounting semantics; use the official engine."
_RESERVED_CLOSE = (
    "TextMoney records opening balances and balance adjustments in this account, "
    "so it must stay open."
)
_STOPPED = "Unsupported journal: the accounting engine stopped unexpectedly."
_EXPRESSION = "Invalid monetary expression."
_POSTING = "Posting inference and cost lots require the official engine."
_MISSING = "A left-out amount cannot be worked out from the other postings."
_LETTER_FLAG = "A letter is used as a flag. Use * or ! instead."
_TRAILING_POINT = "A number ends with a decimal point. Write it as 2 or 2.00, not 2."
# What may stand before a flag: a posting's indentation, or a transaction's date.
_FLAG_PREFIX = re.compile(rb"(?:[ \t]*|[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}[ \t]+)\Z")
_NUMBER_TOKEN = re.compile(rb"[0-9,.]+")
_TRAILING_NUMBER = re.compile(rb"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\.")


@dataclass(frozen=True)
class _Pragma:
    """An `option`, `include`, `plugin`, `pushtag`-like line, read from the text itself."""

    kind: str
    line: int
    start: int
    option: tuple[str, str] | None = None


def _pragmas(data: bytes) -> list[_Pragma]:
    last = -1
    for candidate in _PRAGMA_LINE.finditer(data):
        last = candidate.start()
    found: list[_Pragma] = []
    line, counted = 1, 0
    for match in _PRAGMA.finditer(data):
        start = match.start()
        if start > last:
            break
        if match["pragma"] is None:
            continue
        line, counted = line + data.count(b"\n", counted, start), start
        kind = match["pragma"].decode()
        option = None
        if kind == "option" and (values := _OPTION.match(data, start)):
            option = (_unescaped(values[1]), _unescaped(values[2]))
        found.append(_Pragma(kind, line, start, option))
    return found


def _unescaped(value: bytes) -> str:
    return re.sub(r"\\(.)", r"\1", value.decode("utf-8"), flags=re.DOTALL)


def _check_pragma(pragma: _Pragma) -> str | None:
    """Refuse an unsupported line; the operating currency of an option that names one."""
    kind = pragma.kind.capitalize()
    if pragma.kind in {"include", "plugin"}:
        raise entry_error(kind, pragma.line, _UNSUPPORTED)
    if pragma.kind != "option":
        # Editing still uses the other parser, which refuses these.
        raise entry_error(
            kind, pragma.line, "This directive requires unsupported accounting semantics."
        )
    if pragma.option is None:
        return None
    key, value = pragma.option
    if key not in _SUPPORTED_OPTIONS:
        # Neither the key nor the value is logged: this error is not.
        raise entry_error(kind, pragma.line, f'The option "{key}" is not supported.')
    if key != "operating_currency":
        return None
    try:
        return journal_currency(value)
    except LedgerError as exc:
        raise entry_error(kind, pragma.line, str(exc)) from None


def _refusal(reason: str, line: int | None = None) -> JournalRefused:
    message = f"{reason} {PRESERVED}" if line is None else f"Line {line}: {reason} {PRESERVED}"
    return JournalRefused(message, reason=reason, line=line)


def _engine_refusal(code: str, reason: str, line: int | None = None) -> JournalRefused:
    """A refusal only this engine makes; its code and line are safe to log."""
    logger.warning("The accounting engine refused the journal (%s, line %s)", code, line)
    return _refusal(reason, line)


def _finding_directive(finding: Mapping[str, Any]) -> str | None:
    """Which kind of directive a finding is about, as the refusal names it."""
    try:
        kind = json.loads(finding["details"])["directive"]
    except (KeyError, TypeError, ValueError):
        return None
    return kind.capitalize() if isinstance(kind, str) and kind.isalpha() else None


def _column(data: bytes, start: int) -> int:
    return len(data[data.rfind(b"\n", 0, start) + 1 : start].decode("utf-8", "replace")) + 1


def _line_start(data: bytes, line: int) -> int:
    start = 0
    for _ in range(line - 1):
        start = data.find(b"\n", start) + 1
    return start


def _original_column(prepared: EngineText, original: bytes, line: int, column: int) -> int:
    """A column the engine gave on `line`, as a column of the journal."""
    if not prepared.shifts:
        return column
    data = prepared.data
    start = _line_start(data, line)
    text = data[start:].split(b"\n", 1)[0].decode("utf-8", "replace")
    offset = start + len(text[: column - 1].encode("utf-8"))
    return _column(original, prepared.original_offset(offset))


def _named_refusal(data: bytes, start: int, line: int) -> JournalRefused | None:
    """The refusal for what other readers take and this one does not: say what it is."""
    line_start = data.rfind(b"\n", 0, start) + 1
    if (
        start < len(data)
        and 65 <= data[start] <= 90
        and data[start + 1 : start + 2] in {b"", b" ", b"\t", b"\r", b"\n"}
        and _FLAG_PREFIX.match(data[line_start:start])
    ):
        return _engine_refusal("letter-flag", _LETTER_FLAG, line)
    line_end = data.find(b"\n", start)
    text = data[line_start : len(data) if line_end < 0 else line_end]
    for token in _NUMBER_TOKEN.finditer(text):
        if token.start() <= start - line_start < token.end():
            # Not the last part of a date, such as the `03.` of `2026-01-03.`.
            dated = re.fullmatch(rb"[0-9][-/]", text[max(token.start() - 2, 0) : token.start()])
            if _TRAILING_NUMBER.fullmatch(token[0]) and not dated:
                return _engine_refusal("trailing-point", _TRAILING_POINT, line)
            break
    return None


def _unread_faults(data: bytes) -> Iterator[tuple[int, int]]:
    """Line and column of what only this check refuses; see `_SUSPECT`."""
    if not (_SUSPECT.search(b"\n" + data) or _SUSPECT_ESCAPE.search(data)):
        return
    for match in _SOURCE.finditer(data):
        if match["stray"] is not None:
            position = match.start("stray")
        elif match["orphan"] is not None:
            position = match.end("orphan")
        elif match["string"] is not None:
            escape = next(
                (e for e in _ESCAPE.finditer(match["string"]) if e[1] in b"01234567uvx"), None
            )
            if escape is None:
                continue
            position = match.start() + escape.start()
        else:
            continue
        yield data.count(b"\n", 0, position) + 1, _column(data, position)


def _comment_faults(data: bytes) -> Iterator[tuple[int, int]]:
    """Where comments hold characters only the other reader minds; see `_BREAKS`."""
    # Counting and searching bytes is far cheaper than a pattern over a whole journal.
    if data.count(b"\r") == data.count(b"\r\n") and not any(odd in data for odd in _ODD):
        return
    for match in _COMMENT.finditer(data):
        comment = match["comment"]
        if comment is None:
            continue
        own_line = not data[data.rfind(b"\n", 0, match.start()) + 1 : match.start()].strip()
        if own_line and _UNNAMED_BREAK.search(comment):
            raise syntax_error(None, None)
        # A carriage return that neither ends the line nor the file.
        position = match.start() + comment.find(b"\r")
        if position >= match.start() and position + 1 < match.end():
            yield data.count(b"\n", 0, position) + 1, _column(data, position)


def _indented_column(data: bytes, line: int) -> int:
    """The column of the first character of a line, for a finding that names none."""
    text = data.split(b"\n", line)[line - 1]
    return len(text) - len(text.lstrip()) + 1


def _expression_refusal(text: str, line: int) -> JournalRefused:
    """Name the directive holding `line`: the last line above it that starts with a date."""
    lines = text.split("\n")
    for number in range(min(line, len(lines)), 0, -1):
        if found := _DATED.match(lines[number - 1]):
            word = found[1]
            kind = word.capitalize() if word.isalpha() and word != "txn" else "Transaction"
            return entry_error(kind, number, _EXPRESSION)
    return arithmetic_error()


def _syntax_refusal(
    loaded: textmoney_engine.Loaded,
    text: str,
    original: bytes,
    prepared: EngineText,
    errors: list[tuple[str, int, int, int]],
) -> JournalRefused:
    """The message for a failed syntax pass. The engine's findings are more exact, so they lead.

    Positions come from the engine and count in `prepared`; the columns named are the file's.
    """
    data = prepared.data
    findings = [finding for finding in loaded.findings() if finding["severity"] == "error"]
    codes = {finding["code"] for finding in findings}
    for finding in findings:
        if finding["code"] == "input-refused":
            return _engine_refusal(
                "input-refused", "This line is too long (over 256 KB).", finding["line"]
            )
    message, start, _, line = errors[0]
    if message.startswith("the parser stopped unexpectedly"):
        located = sorted(
            (
                finding
                for finding in findings
                if finding["line"] > 0 and finding["code"] != "engine-panic"
            ),
            key=lambda finding: finding["line"],
        )
        for finding in located:
            if finding["code"] == "division-by-zero" or "too large" in finding["message"]:
                logger.warning(
                    "The accounting engine refused the journal (%s, line %s)",
                    finding["code"],
                    finding["line"],
                )
                return _expression_refusal(text, finding["line"])
        if located:
            line, column = located[0]["line"], located[0]["column"]
            return syntax_error(
                line, _original_column(prepared, original, line, column) if column else 1
            )
        return _engine_refusal("engine-panic", _STOPPED)
    pragmas = _pragmas(data)
    pragma_lines = {pragma.line for pragma in pragmas if pragma.kind != "plugin"}
    others = [error for error in errors if error[3] not in pragma_lines]
    if not others:
        # Every fault is on a line this module reads itself, such as an `include`.
        try:
            for pragma in pragmas:
                _check_pragma(pragma)
        except JournalRefused as exc:
            return exc
        others = errors
    if "engine-panic" in codes:
        return _engine_refusal("engine-panic", _STOPPED)
    message, start, _, line = others[0]
    # An option above the fault comes first: the earliest problem wins. An `include` or `plugin`
    # does not: the established reader names a syntax fault above all of them.
    for pragma in pragmas:
        if pragma.kind == "option" and pragma.line < line:
            try:
                _check_pragma(pragma)
            except JournalRefused as exc:
                return exc
    if message.startswith("duplicate key"):
        return _engine_refusal("duplicate-metadata", "The same metadata key is given twice.", line)
    if named := _named_refusal(data, start, line):
        return named
    return syntax_error(line, _column(original, prepared.original_offset(start)))


def _number(value: Any) -> Any:
    """A posting value from a row: an expression is still text."""
    return textmoney_engine.number(value) if isinstance(value, str) else value


def _meta(data: Mapping[str, Any], key: str) -> object:
    return textmoney_engine.decode_value(data["meta"][key])


def _amounts(values: Any) -> list[tuple[Decimal, str]]:
    return [
        (textmoney_engine.number(number), currency)
        for number, currency in (value.rsplit(" ", 1) for kind, value in values if kind == "amount")
    ]


def _budget(directive: Mapping[str, Any]) -> Budget:
    values = directive["values"]
    if (
        len(values) < 3
        or values[0][0] not in {"account", "string"}
        or values[1][0] != "string"
        or values[2][0] != "amount"
    ):
        raise LedgerError("budget_directive_error")
    interval = interval_name(values[1][1])
    ((amount, currency),) = _amounts(values[2:3])
    if not amount.is_finite():
        raise LedgerError("budget_amount_error")
    return Budget(
        f"budget-line-{directive['line']}",
        values[0][1],
        date.fromisoformat(directive["date"]),
        interval,
        amount,
        currency,
    )


def _check(directive: Mapping[str, Any]) -> BalanceCheck:
    tolerance = directive["tolerance"]
    return BalanceCheck(
        f"balance-line-{directive['line']}",
        directive["account"],
        date.fromisoformat(directive["date"]),
        textmoney_engine.number(directive["number"]),
        journal_currency(directive["currency"]),
        None if tolerance is None else textmoney_engine.number(tolerance),
    )


class _Directives:
    """Everything but the transactions, gathered in file order."""

    def __init__(self, data: bytes = b"") -> None:
        self._data = data
        self._lines: list[bytes] | None = None
        self.accounts: list[Account] = []
        self.categories: list[Category] = []
        self.budgets: list[Budget] = []
        self.checks: list[BalanceCheck] = []
        self.prices: list[Price] = []
        self.budget_options: list[tuple[date, str, str]] = []
        self.closes: list[tuple[str, date]] = []
        self.precisions: dict[str, int] = {}
        self.operating_currencies: list[str] = []
        self.equity_opened: date | None = None
        self.adjustments_opened: date | None = None
        self.equity_accounts: list[EquityAccount] = []
        self.reserved_currencies: dict[str, tuple[str, ...]] = {}
        self.names: set[str] = set()
        self.places: dict[str, Counter[int]] = defaultdict(Counter)
        # Where each currency was first seen: (directive start, amount sequence).
        self.first: dict[str, tuple[int, int]] = {}

    def count(self, currency: str, position: tuple[int, int], places: int, times: int = 1) -> None:
        if currency not in self.first or position < self.first[currency]:
            self.first[currency] = position
        self.places[currency][places] += times

    def count_amount(self, currency: str, position: tuple[int, int], number: Decimal) -> None:
        exponent = number.as_tuple().exponent
        assert isinstance(exponent, int)
        self.count(currency, position, max(0, -exponent))

    def add(self, directive: Mapping[str, Any]) -> None:
        kind = directive["kind"]
        name = kind.capitalize()
        line = directive["line"]
        try:
            if kind == "close" and directive["account"] in {EQUITY, ADJUSTMENTS}:
                raise LedgerError(_RESERVED_CLOSE)
            if kind == "open":
                self._check_open(directive)
            if kind == "custom" and directive["type"] == "budget":
                self.budgets.append(_budget(directive))
            if kind == "custom" and directive["type"] == "fava-option":
                values = directive["values"]
                if len(values) >= 2 and values[0][0] == "string" and values[1][0] == "string":
                    self.budget_options.append(
                        (
                            date.fromisoformat(directive["date"]),
                            values[0][1].replace("-", "_"),
                            values[1][1],
                        )
                    )
            if kind == "price":
                self.prices.append(
                    Price(
                        date.fromisoformat(directive["date"]),
                        directive["currency"],
                        textmoney_engine.number(directive["number"]),
                        directive["quote"],
                    )
                )
            if kind == "commodity" and "precision" in directive["meta"]:
                try:
                    self.precisions[directive["currency"]] = int(str(_meta(directive, "precision")))
                except ValueError:
                    raise LedgerError("Invalid commodity display precision.") from None
            if kind == "balance":
                self.checks.append(_check(directive))
            if kind in {"open", "close", "balance", "pad"} or kind in _SAFE:
                amounts = _amounts(directive["meta"].values())
                if kind == "balance":
                    amounts.insert(
                        0, (textmoney_engine.number(directive["number"]), directive["currency"])
                    )
                if kind == "custom":
                    amounts += _amounts(directive["values"])
                elif kind == "price":
                    amounts.append(
                        (textmoney_engine.number(directive["number"]), directive["quote"])
                    )
                for sequence, (number, currency) in enumerate(amounts):
                    self.count_amount(currency, (directive["span"][0], sequence), number)
            if kind == "close":
                self.closes.append((directive["account"], date.fromisoformat(directive["date"])))
                return
            if kind in {"balance", "pad"} or kind in _SAFE:
                return
            if kind != "open":
                raise LedgerError("This directive requires unsupported accounting semantics.")
            self._open(directive)
        except LedgerError as exc:
            raise entry_error(name, line, str(exc)) from None

    @staticmethod
    def _check_open(directive: Mapping[str, Any]) -> None:
        account = directive["account"]
        if directive["booking"] is not None:
            raise LedgerError("Lot booking requires the official engine.")
        kind, name = directive["meta"].get("name", ("string", account))
        if kind != "string":
            raise LedgerError("Account name metadata must be a string.")
        display_name(name)
        for currency in directive["currencies"]:
            journal_currency(currency)
        if account.startswith(("Assets:", "Liabilities:", "Expenses:", "Income:")):
            account_path(account, account.split(":")[0])
        # Equity codes are not checked: TextMoney never creates or edits them, so any name
        # Beancount accepts is read as written.

    def _written_order(self, declared: tuple[str, ...], account: str, line: int) -> tuple[str, ...]:
        """The currencies of an `open` as the line writes them.

        The engine reports them in no fixed order, which would change from one run to the next.
        A line that cannot be read that way leaves them alphabetical.
        """
        if len(declared) < 2:
            return declared
        if self._lines is None:
            self._lines = self._data.split(b"\n")
        text = self._lines[line - 1].decode("utf-8", "replace") if line <= len(self._lines) else ""
        tail = text.partition(account)[2].partition(";")[0]
        found = {
            code: match.start()
            for code in declared
            if (match := re.search(rf"(?<![A-Z0-9'._/-]){re.escape(code)}(?![A-Z0-9'._-])", tail))
        }
        return tuple(sorted(declared, key=lambda code: (found.get(code, len(tail)), code)))

    def _open(self, directive: Mapping[str, Any]) -> None:
        account = directive["account"]
        if account in self.names:
            raise LedgerError("Duplicate account declaration.")
        self.names.add(account)
        name = display_name(directive["meta"].get("name", ("string", account))[1])
        kind, value = directive["meta"].get("textmoney-active", ("bool", "TRUE"))
        if kind != "bool":
            raise LedgerError("textmoney-active metadata must be boolean.")
        active = value == "TRUE"
        opened = date.fromisoformat(directive["date"])
        currencies = directive["currencies"]
        declared = self._written_order(
            tuple(dict.fromkeys(journal_currency(code) for code in currencies)),
            account,
            directive["line"],
        )
        if account.startswith(("Assets:", "Liabilities:")):
            self.accounts.append(Account(account, name, declared, opened, active))
        elif account.startswith(("Expenses:", "Income:")):
            self.categories.append(Category(account, name, opened, active, None, declared))
        elif account in {EQUITY, ADJUSTMENTS}:
            if declared:
                self.reserved_currencies[account] = declared
            if account == EQUITY:
                self.equity_opened = opened
            else:
                self.adjustments_opened = opened
        elif account.startswith("Equity:"):
            self.equity_accounts.append(EquityAccount(account, name, opened, declared))
        else:
            raise LedgerError("This account type requires unsupported accounting semantics.")


def _with_failures(ledger: Ledger, failures: Sequence[Mapping[str, Any]]) -> Ledger:
    """Mark the checks the engine found failing, with the balance it worked out.

    A failure that names no check, or whose details are unreadable, is not left out quietly: the
    journal is refused instead.
    """
    if not failures:
        return ledger
    failing: dict[int, tuple[Decimal, Decimal]] = {}
    lines = {check.line for check in ledger.balance_checks}
    for failure in failures:
        try:
            details = json.loads(failure["details"])
            found = (
                textmoney_engine.number(details["accumulated"]),
                textmoney_engine.number(details["difference"]),
            )
        except (KeyError, TypeError, ValueError, ArithmeticError):
            raise _engine_refusal("assertion-unmatched", _STOPPED) from None
        if failure["line"] not in lines or failure["line"] in failing:
            raise _engine_refusal("assertion-unmatched", _STOPPED)
        failing[failure["line"]] = found
    logger.info("%d balance checks fail (lines %s)", len(failing), sorted(failing))
    return replace(
        ledger,
        balance_checks=tuple(
            replace(check, calculated=failing[check.line][0], difference=failing[check.line][1])
            if check.line in failing
            else check
            for check in ledger.balance_checks
        ),
    )


def _closing_days(directives: _Directives) -> dict[str, date]:
    """The day each account or category is closed, for a `close` that follows its `open`.

    Any other `close` (an unknown account, a day before the `open`, a second one) is left for the
    engine's own findings, which refuse the journal at that line.
    """
    opened = {
        item.id: item.opened
        for item in [*directives.accounts, *directives.categories, *directives.equity_accounts]
    }
    closed: dict[str, date] = {}
    for account, day in directives.closes:
        if account in opened and day >= opened[account] and account not in closed:
            closed[account] = day
    return closed


def _source_index(
    spans: list[tuple[str, int, int]],
    others: list[Mapping[str, Any]],
    pragmas: list[_Pragma],
    filled: list[tuple[int, tuple[int, ...]]],
) -> SourceIndex:
    """First lines of an accepted journal's entries, as `beancount_journal.source_index` has."""
    return SourceIndex(
        tuple(sorted([line for _, line, _ in spans] + [pragma.line for pragma in pragmas])),
        tuple(sorted(line for kind, line, _ in spans if kind == "transaction")),
        {other["account"]: other["line"] for other in others if other["kind"] == "open"},
        frozenset(
            other["line"]
            for other in others
            if other["kind"] == "custom" and other["type"] == "budget"
        ),
        tuple(
            (pragma.option[0] if pragma.option else "", pragma.line)
            for pragma in pragmas
            if pragma.kind == "option"
        ),
        dict(filled),
        frozenset(other["line"] for other in others if other["kind"] == "balance"),
    )


class LedgermillReader:
    def __init__(self, *, today: Callable[[], date] = date.today) -> None:
        self.today = today

    def parse(self, text: str) -> Ledger:
        return self.read(text)[0]

    def read(self, text: str) -> tuple[Ledger, SourceIndex]:
        """The ledger, and where each entry of this text starts."""
        try:
            return self._parse(text)
        except ArithmeticError:
            raise arithmetic_error() from None

    def _parse(self, text: str) -> tuple[Ledger, SourceIndex]:
        if text.startswith(_BOM):
            raise syntax_error(1, 1)
        prepared = engine_text(text)
        loaded = textmoney_engine.load_text(prepared.text, rows=True)
        # The engine's positions count in its copy. What this module checks itself is the
        # journal as written.
        data = prepared.data
        original = data if prepared.text is text else text.encode("utf-8")
        parsed, errors = loaded.syntax_status(0)
        if not parsed:
            raise _syntax_refusal(loaded, text, original, prepared, errors)
        found = [f for f in loaded.findings() if f["severity"] == "error"]
        findings = [f for f in found if f["code"] != "assertion-failed"]
        failures = [f for f in found if f["code"] == "assertion-failed"]
        # What only the accounting pass or this module rejects is still a syntax fault, and comes
        # before any accounting rule.
        faults = [*_unread_faults(original), *_comment_faults(original)]
        for finding in findings:
            if finding["code"] == "parse-error" and (line := finding["line"]):
                logger.warning(
                    "The accounting engine refused the journal (parse-error, line %s)", line
                )
                column = finding["column"]
                faults.append(
                    (
                        line,
                        _original_column(prepared, original, line, column)
                        if column
                        else _indented_column(original, line),
                    )
                )
        if faults:
            raise syntax_error(*min(faults))
        rows = loaded.rows
        assert rows is not None, "a parsed journal has rows"
        pragmas = _pragmas(data)
        unused = {f["line"] for f in findings if f["code"] == "unused-pad"}
        directives, clocks = self._walk(data, rows, pragmas, unused)
        ledger = self._ledger(directives, clocks, rows)
        if failure := check_balances(ledger, self.today()):
            index, reason = failure
            if index >= len(rows["transactions"]):
                padding = ledger.transactions[index].padding
                assert padding is not None, "only a padding follows the written transactions"
                raise entry_error("Pad", padding.pad_line, reason)
            lines = sorted(
                (start, line) for kind, line, start in loaded.spans(0) if kind == "transaction"
            )
            raise entry_error("Transaction", lines[index][1], reason)
        for finding in findings:
            code, line = finding["code"], finding["line"] or None
            if code == "engine-panic":
                raise _engine_refusal(code, _STOPPED)
            if code == "currency-not-allowed" and line and (kind := _finding_directive(finding)):
                logger.warning(
                    "The accounting engine refused the journal (%s, line %s)", code, line
                )
                raise entry_error(kind, line, CURRENCY_NOT_ALLOWED)
            raise _engine_refusal(code, f"{finding['message'].rstrip('.')} ({code}).", line)
        ledger = _with_failures(ledger, failures)
        return ledger, _source_index(loaded.spans(0), rows["others"], pragmas, rows["filled"])

    @staticmethod
    def _walk(
        data: bytes, rows: Mapping[str, Any], pragmas: list[_Pragma], unused: set[int]
    ) -> tuple[_Directives, dict[int, time]]:
        """Apply, in file order, everything that can refuse the journal before it is built.

        `unused` holds the lines of the pads the engine found to add nothing.
        """
        # (directive start, rank, sequence, step). Within one transaction the calculations come
        # first, then the refused posting, then `time`.
        steps: list[tuple[int, int, int, Callable[[], None]]] = []
        directives = _Directives(data)
        clocks: dict[int, time] = {}

        def pragma(found: _Pragma) -> None:
            if currency := _check_pragma(found):
                directives.operating_currencies.append(currency)

        def expression(currency: str, position: tuple[int, int], source: str) -> None:
            directives.count_amount(currency, position, textmoney_engine.number(source))

        def clock(index: int, start: int, kind: str, value: str) -> None:
            try:
                clocks[index] = transaction_clock(value if kind == "string" else None)
            except LedgerError as exc:
                line = data.count(b"\n", 0, start) + 1
                raise entry_error("Transaction", line, str(exc)) from None

        def unused_pad(line: int) -> None:
            logger.warning("The accounting engine refused the journal (unused-pad, line %s)", line)
            raise entry_error("Pad", line, UNUSED_PAD_REASON)

        pad_lines = {other["line"] for other in rows["others"] if other["kind"] == "pad"}

        def refuse(line: int, code: str, detail: str) -> None:
            if code == "internal":
                raise _engine_refusal("internal", _STOPPED)
            if code == "missing":
                logger.warning(
                    "The accounting engine refused the journal (missing-amount, line %s)", line
                )
                raise entry_error("Transaction", line, _MISSING)
            reason = _POSTING
            if code == "currency":
                try:
                    journal_currency(detail)
                except LedgerError as exc:
                    reason = str(exc)
            raise entry_error("Pad" if line in pad_lines else "Transaction", line, reason)

        for found in pragmas:
            steps.append((found.start, 0, 0, lambda found=found: pragma(found)))
        for other in rows["others"]:
            steps.append((other["span"][0], 0, 0, lambda other=other: directives.add(other)))
            if other["kind"] == "pad" and other["line"] in unused:
                steps.append((other["span"][0], 0, 0, lambda line=other["line"]: unused_pad(line)))
        for currency, position, source in rows["expressions"]:
            steps.append(
                (
                    position[0],
                    0,
                    position[1],
                    lambda c=currency, p=position, s=source: expression(c, p, s),
                )
            )
        if rows["refusal"] is not None:
            start, line, code, detail = rows["refusal"]
            steps.append((start, 1, 0, lambda: refuse(line, code, detail)))
        for index, start, kind, value in rows["times"]:
            steps.append((start, 2, 0, lambda i=index, s=start, k=kind, v=value: clock(i, s, k, v)))
        for *_, step in sorted(steps, key=lambda item: item[:3]):
            step()
        return directives, clocks

    @staticmethod
    def _ledger(
        directives: _Directives, clocks: Mapping[int, time], rows: Mapping[str, Any]
    ) -> Ledger:
        for currency, position, counts in rows["places"]:
            for places, count in counts:
                directives.count(currency, position, places, count)
        locale, fiscal_year_end, invert_income = budget_settings(directives.budget_options)
        closed = _closing_days(directives)
        ledger = Ledger(
            tuple(replace(item, closed=closed.get(item.id)) for item in directives.accounts),
            tuple(replace(item, closed=closed.get(item.id)) for item in directives.categories),
            (),
            directives.equity_opened,
            tuple(dict.fromkeys(directives.operating_currencies)),
            directives.adjustments_opened,
            budgets=tuple(directives.budgets),
            balance_checks=tuple(directives.checks),
            equity_accounts=tuple(
                replace(item, closed=closed.get(item.id)) for item in directives.equity_accounts
            ),
            reserved_currencies=tuple(directives.reserved_currencies.items()),
            prices=tuple(directives.prices),
            currency_precisions=currency_precisions(
                {
                    currency: directives.places[currency]
                    for currency in sorted(directives.places, key=directives.first.__getitem__)
                },
                directives.precisions,
            ),
            budget_locale=locale,
            fiscal_year_end=fiscal_year_end,
            invert_income=invert_income,
        )
        known = {account.id for account in ledger.accounts}
        calculated = bool(rows["expressions"])
        transactions: list[Transaction] = []
        for index, row in enumerate(rows["transactions"]):
            identity, occurred, stamp, payee, narration, raw, links, tags, has_time = row
            if calculated:
                raw = [
                    (account, _number(number), currency, _number(total), quote, _number(unit))
                    for account, number, currency, total, quote, unit in raw
                ]
            postings = tuple([Posting(*posting) for posting in raw])
            if index in clocks:
                stamp = datetime.combine(occurred, clocks[index]).isoformat()
            kind = common_kind(postings, known)
            transaction = Transaction(
                identity,
                occurred,
                stamp,
                payee,
                narration,
                postings,
                kind or "external",
                links=links,
                tags=tags,
                has_time=has_time,
            )
            if kind is None:
                transaction = replace(
                    transaction, kind=infer_transaction_kind(transaction, ledger, known)
                )
            transactions.append(transaction)
        transactions = list(resolve_related_expenses(ledger, transactions))
        checks = {check.line: check for check in ledger.balance_checks}
        for pad_line, occurred, account, number, source, source_number, currency, at in rows[
            "paddings"
        ]:
            check = checks[at]
            transactions.append(
                Transaction(
                    f"pad-line-{pad_line}-{currency}",
                    occurred,
                    f"{occurred.isoformat()}T00:00:00",
                    "",
                    "",
                    (
                        Posting(account, number, currency),
                        Posting(source, source_number, currency),
                    ),
                    "padding",
                    padding=Padding(pad_line, at, check.date, check.amount),
                )
            )
        return replace(ledger, transactions=tuple(transactions))
