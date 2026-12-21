"""Lossless reading, directive splicing and generation with the phone-tested parser."""

import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from autobean_refactor import models, printer
from autobean_refactor.parser import Parser
from lark.exceptions import UnexpectedInput

from app.domain.budgets import Budget, Price, interval_name
from app.domain.ledger import (
    ADJUSTMENTS,
    EQUITY,
    Account,
    Category,
    JournalRefused,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
    account_path,
    currency_code,
    display_name,
)
from app.infrastructure.journal_rules import (
    SourceIndex,
    arithmetic_error,
    budget_settings,
    check_balances,
    currency_precisions,
    entry_error,
    infer_transaction_kind,
    resolve_related_expenses,
    syntax_error,
    transaction_clock,
)


def render(model: models.RawModel) -> str:
    return printer.print_model(model, io.StringIO()).getvalue()


def append(source: str, addition: str) -> str:
    newline = "\r\n" if "\r\n" in source else "\n"
    return (
        source
        + (newline if source.endswith(("\n", "\r")) else newline * 2)
        + addition.replace("\r\n", "\n").replace("\n", newline).rstrip("\r\n")
        + newline
    )


def appended_line(source: str) -> int:
    """The line, counted from 1, where `append(source, addition)` puts the addition's first line.

    It must change together with `append`: one blank line follows a source that ends in a line
    break, and two line breaks follow one that does not.
    """
    return source.count("\n") + (1 if source.endswith(("\n", "\r")) else 2) + 1


# Tokens that only lay a directive out. Reformatting changes these and nothing else.
_LAYOUT = (models.Whitespace, models.Newline, models.Indent, models.DedentMark, models.Eol)
_COMMENTS = (models.BlockComment, models.InlineComment)
# Strings, comments and ignored heading lines are matched so that a date inside them is not.
_DATE_OUTSIDE_TEXT = re.compile(
    r'"(?:[^"\\]|\\.)*"'
    r"|;[^\n]*"
    r"|^[*#:!&%?][^\n]*"
    r"|(?P<date>(?P<year>\d{4})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2}))",
    re.MULTILINE | re.DOTALL,
)


def _impossible_date(text: str) -> tuple[int, int] | None:
    """Line and column of the first date that no calendar has; the parser names neither."""
    for match in _DATE_OUTSIDE_TEXT.finditer(text):
        if match["date"] is None:
            continue
        try:
            date(int(match["year"]), int(match["month"]), int(match["day"]))
        except ValueError:
            start = match.start()
            return text.count("\n", 0, start) + 1, start - text.rfind("\n", 0, start)
    return None


def _entry_line(entry: models.RawTreeModel) -> int:
    """The line, from 1, of an entry's own first line, not of the comments above it."""
    first = next(
        (token for token in entry.tokens if not isinstance(token, (*_LAYOUT, *_COMMENTS))),
        entry.first_token,
    )
    return entry.token_store.get_position(first).line + 1


def _syntax_refusal(text: str, error: Exception) -> JournalRefused:
    line = getattr(error, "line", None)
    column = getattr(error, "column", None)
    if not isinstance(line, int) or not isinstance(column, int):
        line = column = None
        if isinstance(error, UnexpectedInput):
            # No position means the text ended inside an entry.
            lines = text.split("\n")
            for number in range(len(lines), 0, -1):
                if lines[number - 1].strip():
                    line, column = number, len(lines[number - 1].rstrip("\r")) + 1
                    break
        elif position := _impossible_date(text):
            line, column = position
    return syntax_error(line, column)


def parse_transaction_text(parser: Parser, text: str) -> models.Transaction:
    """The one transaction `text` holds, and nothing around it.

    `text` is a transaction's own text with `"\\n"` line endings. Empty text, a syntax error (with
    the line counted in `text`) and anything but exactly that one transaction are refused. The
    text is never logged.
    """
    if not text.strip():
        raise LedgerError("source_empty")
    try:
        file = parser.parse(text, models.File)
    except (UnexpectedInput, ValueError) as exc:
        raise _syntax_refusal(text, exc) from None
    entries = [
        entry
        for entry in file.raw_directives
        if not isinstance(entry, (models.BlockComment, models.IgnoredLine))
    ]
    entry = entries[0] if len(entries) == 1 else None
    if (
        render(file) != text
        or len(file.raw_directives) != 1
        or not isinstance(entry, models.Transaction)
        or own_span(entry) != (0, len(text))
    ):
        raise LedgerError("source_one_transaction")
    return entry


def parse_transactions_text(parser: Parser, text: str) -> tuple[models.Transaction, ...]:
    """The transactions `text` holds, and nothing but comments around and between them.

    `text` has `"\\n"` line endings and no blank lines around it. Empty text or text with no
    transaction (`paste_empty`), a syntax error (with the line counted in `text`) and any other
    directive (`paste_only_transactions` at that directive's first line) are refused. The text is
    never logged.
    """
    if not text.strip():
        raise LedgerError("paste_empty")
    try:
        file = parser.parse(text, models.File)
    except (UnexpectedInput, ValueError) as exc:
        raise _syntax_refusal(text, exc) from None
    if render(file) != text:
        raise LedgerError("paste_only_transactions")
    found: list[models.Transaction] = []
    for entry in file.raw_directives:
        if isinstance(entry, models.Transaction):
            found.append(entry)
        elif not isinstance(entry, (models.BlockComment, models.IgnoredLine)):
            raise entry_error(type(entry).__name__, _entry_line(entry), "paste_only_transactions")
    if not found:
        raise LedgerError("paste_empty")
    return tuple(found)


def transaction_fingerprint(entry: models.Transaction) -> str:
    """A transaction's content, unchanged by whitespace but by any edit to it.

    Comments inside the directive count. The comment block above it, and one
    that is not indented, belong to the surrounding file and do not.
    """
    content: list[str] = []
    started = False
    for token in entry.tokens:
        started = started or isinstance(token, models.Date)
        if not started or isinstance(token, _LAYOUT) or not token.raw_text.strip():
            continue
        if isinstance(token, models.BlockComment):
            content.extend(
                line.strip() for line in token.raw_text.splitlines() if line[:1] in (" ", "\t")
            )
            continue
        content.append(token.raw_text.rstrip())
    encoded = json.dumps(content, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class JournalCodec:
    def __init__(self, *, today: Callable[[], date] = date.today) -> None:
        self.parser = Parser()
        self.today = today

    def appended_transaction(self, before: str, after: str) -> tuple[str, date] | None:
        """Identify the one transaction a save appended, or nothing when unsure."""
        if not before or after == before or not after.startswith(before):
            return None
        addition = self.parser.parse(after[len(before) :], models.File)
        entries = [
            entry for entry in addition.raw_directives if isinstance(entry, models.Transaction)
        ]
        if len(entries) != 1:
            return None
        return transaction_fingerprint(entries[0]), entries[0].date

    def fingerprints(self, source: str) -> dict[str, tuple[str, ...]]:
        """Source identifiers of an already validated journal's transactions."""
        found: dict[str, tuple[str, ...]] = {}
        document = self.parser.parse(source, models.File)
        entries = (
            entry for entry in document.raw_directives if isinstance(entry, models.Transaction)
        )
        lines = transaction_lines(document)
        for index, entry in enumerate(entries):
            fingerprint = transaction_fingerprint(entry)
            found[fingerprint] = (
                *found.get(fingerprint, ()),
                transaction_identity(entry, index, lines[id(entry.first_token)]),
            )
        return found

    def parse(self, text: str) -> Ledger:
        return self.read(text)[0]

    def read(self, text: str) -> tuple[Ledger, SourceIndex]:
        """The ledger, and where each entry of this text starts."""
        try:
            ledger, file = self._parse(text)
        except ArithmeticError:
            raise arithmetic_error() from None
        return ledger, source_index(file)

    def _parse(self, text: str) -> tuple[Ledger, models.File]:
        try:
            file = self.parser.parse(text, models.File)
        except (UnexpectedInput, ValueError) as exc:
            raise _syntax_refusal(text, exc) from None
        accounts: list[Account] = []
        categories: list[Category] = []
        transactions: list[Transaction] = []
        budgets: list[Budget] = []
        prices: list[Price] = []
        fractional: dict[str, Counter[int]] = defaultdict(Counter)
        precisions: dict[str, int] = {}
        budget_options: list[tuple[date, str, str]] = []
        transaction_entries: list[models.Transaction] = []
        equity_opened = None
        adjustments_opened = None
        operating_currencies: list[str] = []
        names: set[str] = set()
        safe = (
            models.Note,
            models.Event,
            models.Price,
            models.Commodity,
            models.Custom,
            models.Document,
            models.IgnoredLine,
        )
        lines = transaction_lines(file)
        for entry in file.raw_directives:
            try:
                self._validate_entry(entry)
            except LedgerError as exc:
                raise self._entry_error(entry, str(exc)) from None
            except ArithmeticError:
                raise self._entry_error(entry, "Invalid monetary expression.") from None
            if isinstance(entry, models.Custom) and entry.type == "budget":
                try:
                    budgets.append(parse_budget(entry))
                except LedgerError as exc:
                    raise self._entry_error(entry, str(exc)) from None
            if isinstance(entry, models.Custom) and entry.type == "fava-option":
                values = list(entry.values)
                if len(values) >= 2 and isinstance(values[0], str) and isinstance(values[1], str):
                    budget_options.append((entry.date, values[0].replace("-", "_"), values[1]))
            if isinstance(entry, models.Price):
                prices.append(
                    Price(entry.date, entry.currency, entry.amount.number, entry.amount.currency)
                )
            if isinstance(entry, models.Commodity) and "precision" in entry.meta:
                try:
                    precisions[entry.currency] = int(str(entry.meta["precision"]))
                except ValueError:
                    raise self._entry_error(entry, "Invalid commodity display precision.") from None
            amounts: list[tuple[str, Decimal]] = []
            if isinstance(
                entry,
                (
                    models.Open,
                    models.Transaction,
                    models.Note,
                    models.Event,
                    models.Price,
                    models.Commodity,
                    models.Custom,
                    models.Document,
                ),
            ):
                amounts.extend(
                    (value.currency, value.number)
                    for value in entry.meta.values()
                    if isinstance(value, models.Amount)
                )
            if isinstance(entry, models.Custom):
                amounts.extend(
                    (value.currency, value.number)
                    for value in entry.values
                    if isinstance(value, models.Amount)
                )
            elif isinstance(entry, models.Price):
                amounts.append((entry.amount.currency, entry.amount.number))
            elif isinstance(entry, models.Transaction):
                for posting in entry.postings:
                    if isinstance(posting, models.Posting):
                        amounts.extend(
                            (value.currency, value.number)
                            for value in posting.meta.values()
                            if isinstance(value, models.Amount)
                        )
                        if posting.currency is not None and posting.number is not None:
                            amounts.append((posting.currency, posting.number))
                        if posting.price is not None and (
                            posting.price.currency is not None and posting.price.number is not None
                        ):
                            amounts.append((posting.price.currency, posting.price.number))
            for currency, number in amounts:
                fractional[currency][max(0, -int(number.as_tuple().exponent))] += 1
            if isinstance(entry, safe):
                continue
            if isinstance(entry, models.Option):
                if entry.key not in {"title", "operating_currency"}:
                    raise self._entry_error(entry, "Unsupported accounting option.")
                if entry.key == "operating_currency":
                    operating_currencies.append(currency_code(entry.value))
            elif isinstance(entry, models.Open):
                if entry.account in names:
                    raise self._entry_error(entry, "Duplicate account declaration.")
                names.add(entry.account)
                if entry.booking is not None:
                    raise self._entry_error(entry, "Lot booking requires the official engine.")
                name = entry.meta.get("name", entry.account)
                if not isinstance(name, str):
                    raise self._entry_error(entry, "Account name metadata must be a string.")
                name = display_name(name)
                active = entry.meta.get("textmoney-active", True)
                if not isinstance(active, bool):
                    raise self._entry_error(entry, "textmoney-active metadata must be boolean.")
                currencies = list(entry.currencies)
                if entry.account.startswith(("Assets:", "Liabilities:")):
                    account_path(entry.account, entry.account.split(":")[0])
                    if len(currencies) != 1:
                        raise self._entry_error(
                            entry, "Each ordinary account needs exactly one declared currency."
                        )
                    accounts.append(
                        Account(
                            entry.account,
                            name,
                            (currency_code(currencies[0]),),
                            entry.date,
                            active,
                        )
                    )
                elif entry.account.startswith(("Expenses:", "Income:")):
                    account_path(entry.account, entry.account.split(":")[0])
                    if currencies:
                        raise self._entry_error(
                            entry, "Expense category declarations must not restrict currencies."
                        )
                    categories.append(Category(entry.account, name, entry.date, active))
                elif entry.account in {EQUITY, ADJUSTMENTS}:
                    if currencies:
                        raise self._entry_error(
                            entry, "Opening-balance equity must not restrict currencies."
                        )
                    if entry.account == EQUITY:
                        equity_opened = entry.date
                    else:
                        adjustments_opened = entry.date
                else:
                    raise self._entry_error(
                        entry, "This account type requires unsupported accounting semantics."
                    )
            elif isinstance(entry, models.Transaction):
                postings: list[Posting] = []
                for posting in entry.postings:
                    if isinstance(posting, models.BlockComment):
                        continue
                    posting_currency = posting.currency
                    if (
                        posting.number is None
                        or posting_currency is None
                        or posting.cost is not None
                        or (
                            posting.price is not None
                            and not isinstance(posting.price, (models.TotalPrice, models.UnitPrice))
                        )
                    ):
                        raise self._entry_error(
                            entry, "Posting inference and costs require the official engine."
                        )
                    price = posting.price
                    price_currency = price.currency if price else None
                    if price is not None and (price.number is None or price_currency is None):
                        raise self._entry_error(
                            entry, "Exchange prices need explicit amounts and currencies."
                        )
                    total_price = (
                        price.number if isinstance(price, models.TotalPrice) and price else None
                    )
                    unit_price = (
                        price.number if isinstance(price, models.UnitPrice) and price else None
                    )
                    postings.append(
                        Posting(
                            posting.account,
                            posting.number,
                            currency_code(posting_currency),
                            total_price,
                            currency_code(price_currency) if price_currency else None,
                            unit_price,
                        )
                    )
                try:
                    parsed = transaction_clock(entry.meta.get("time", "00:00"))
                except LedgerError as exc:
                    raise self._entry_error(entry, str(exc)) from None
                transactions.append(
                    Transaction(
                        transaction_identity(
                            entry, len(transactions), lines[id(entry.first_token)]
                        ),
                        entry.date,
                        datetime.combine(entry.date, parsed).isoformat(),
                        entry.payee or "",
                        entry.narration or "",
                        tuple(postings),
                        "external",
                        links=tuple(entry.links),
                        tags=tuple(entry.tags),
                        has_time="time" in entry.meta,
                    )
                )
                transaction_entries.append(entry)
            else:
                raise self._entry_error(
                    entry, "This directive requires unsupported accounting semantics."
                )
        locale, fiscal_year_end, invert_income = budget_settings(budget_options)
        ledger = Ledger(
            tuple(accounts),
            tuple(categories),
            tuple(transactions),
            equity_opened,
            tuple(dict.fromkeys(operating_currencies)),
            adjustments_opened,
            budgets=tuple(budgets),
            prices=tuple(prices),
            currency_precisions=currency_precisions(fractional, precisions),
            budget_locale=locale,
            fiscal_year_end=fiscal_year_end,
            invert_income=invert_income,
            mvp_limits=True,
        )
        known = {account.id for account in ledger.accounts}
        inferred = [
            replace(transaction, kind=infer_transaction_kind(transaction, ledger, known))
            for transaction in ledger.transactions
        ]
        ledger = replace(ledger, transactions=resolve_related_expenses(ledger, inferred))
        if failure := check_balances(ledger, self.today()):
            index, reason = failure
            raise self._entry_error(transaction_entries[index], reason)
        return ledger, file

    @staticmethod
    def _entry_error(entry: models.RawTreeModel, reason: str) -> LedgerError:
        return entry_error(type(entry).__name__, _entry_line(entry), reason)

    @staticmethod
    def _validate_entry(entry: models.RawTreeModel) -> None:
        if isinstance(entry, models.Option):
            if entry.key not in {"title", "operating_currency"}:
                raise LedgerError("Unsupported accounting option; use the official engine.")
            if entry.key == "operating_currency":
                currency_code(entry.value)
        if isinstance(entry, models.Open):
            if entry.booking is not None:
                raise LedgerError("Lot booking requires the official engine.")
            name = entry.meta.get("name", entry.account)
            if not isinstance(name, str):
                raise LedgerError("Account name metadata must be a string.")
            display_name(name)
            for currency in entry.currencies:
                currency_code(currency)
            if entry.account.startswith(("Assets:", "Liabilities:", "Expenses:", "Income:")):
                account_path(entry.account, entry.account.split(":")[0])
        if isinstance(entry, models.Transaction):
            for posting in entry.postings:
                if isinstance(posting, models.BlockComment):
                    continue
                if posting.number is None or posting.currency is None or posting.cost is not None:
                    raise LedgerError(
                        "Posting inference and cost lots require the official engine."
                    )
                currency_code(posting.currency)
                if posting.price is not None:
                    if posting.price.number is None or posting.price.currency is None:
                        raise LedgerError("Exchange prices need explicit amounts and currencies.")
                    currency_code(posting.price.currency)
        if isinstance(
            entry, (models.Include, models.Close, models.Balance, models.Pad, models.Plugin)
        ):
            raise LedgerError("Unsupported accounting semantics; use the official engine.")

    def document(self, source: str) -> models.File:
        self.parse(source)
        document = self.parser.parse(source, models.File)
        if render(document) != source:
            raise LedgerError("crud_lossless")
        return document


def parse_budget(entry: models.Custom) -> Budget:
    values = list(entry.values)
    if (
        len(values) < 3
        or not isinstance(values[0], (models.Account, str))
        or not isinstance(values[1], str)
        or not isinstance(values[2], models.Amount)
    ):
        raise LedgerError("budget_directive_error")
    account, interval, amount = values[:3]
    assert isinstance(account, (models.Account, str))
    assert isinstance(interval, str)
    assert isinstance(amount, models.Amount)
    interval = interval_name(interval)
    if not amount.number.is_finite():
        raise LedgerError("budget_amount_error")
    line = entry.token_store.get_position(entry.raw_date.first_token).line + 1
    return Budget(
        f"budget-line-{line}",
        account.value if isinstance(account, models.Account) else account,
        entry.date,
        interval,
        amount.number,
        amount.currency,
    )


def budget_text(budget: Budget) -> str:
    return render(
        models.Custom.from_value(
            budget.date,
            "budget",
            [
                models.Account.from_value(budget.account),
                budget.interval,
                models.Amount.from_value(budget.amount, budget.currency),
            ],
        )
    )


def balance_text(day: date, account: str, amount: Decimal, currency: str) -> str:
    """A `balance` line as the app writes it: the amount as given, with no tolerance."""
    return render(models.Balance.from_value(day, account, amount, None, currency))


def own_span(entry: models.RawTreeModel) -> tuple[int, int]:
    """Where an entry's own text lies inside `render(entry)`.

    The entry's tokens also hold the column-0 `;` comments directly above and below it. The own
    text begins at its date line and ends with its last line that is not such a comment.
    """
    start: int | None = None
    end = offset = 0
    for token in entry.tokens:
        length = len(token.raw_text)
        offset += length
        if isinstance(token, _LAYOUT) or not length:
            continue
        if isinstance(token, models.BlockComment):
            if start is None or token.raw_text[:1] not in (" ", "\t"):
                # A comment above the date line, or a column-0 one: the entry's neighbour's.
                continue
        elif start is None:
            start = offset - length
        end = offset
    return (0 if start is None else start), end


def entry_text(entry: models.RawTreeModel) -> str:
    """The entry's own text, as `own_span` bounds it, with `"\\n"` line endings."""
    start, end = own_span(entry)
    return render(entry)[start:end].replace("\r\n", "\n")


def replace_directive(
    source: str,
    entry: models.RawTreeModel,
    change: Callable[[], None] | None,
    *,
    newline: str | None = None,
    text: str | None = None,
) -> str:
    """Splice only the selected directive; all other bytes remain untouched.

    `newline` is the journal's line ending when `source` is only a part of it. With `text`, the
    entry's own text (`own_span`) is replaced by it, written with that line ending, and nothing
    else of the directive changes; `change` is then not used.
    """
    before = render(entry)
    position = entry.token_store.get_position(entry.first_token)
    lines = source.splitlines(keepends=True)
    start = sum(len(line) for line in lines[: position.line]) + position.column
    if source[start : start + len(before)] != before:
        raise LedgerError("crud_lossless")
    if text is not None:
        newline = newline or ("\r\n" if "\r\n" in source else "\n")
        first, last = own_span(entry)
        written = text.replace("\r\n", "\n").replace("\n", newline)
        return source[: start + first] + written + source[start + last :]
    if change is None:
        # Comments outlive the entry. Their raw text keeps the entry's indentation, and an
        # indented line with no directive above it is a syntax error in Beancount.
        newline = newline or ("\r\n" if "\r\n" in source else "\n")
        after = newline.join(
            token.raw_text.lstrip()
            for token in entry.tokens
            if isinstance(token, (models.BlockComment, models.InlineComment))
        )
    else:
        change()
        after = render(entry)
    return source[:start] + after + source[start + len(before) :]


def transaction_identity(entry: models.Transaction, index: int, line: int) -> str:
    """Source position, meaningful only with the unchanged draft baseline.

    `line` is the entry's zero-based first line, from `transaction_lines`.
    """
    return f"source-{index}-line-{line + 1}"


def transaction_lines(file: models.File) -> dict[int, int]:
    """Zero-based first lines of all transactions, keyed by `id()` of their first token.

    One walk over the tokens: `TokenStore.get_position` sums every earlier token,
    so calling it per transaction makes loading quadratic in the journal size.
    """
    wanted = {
        id(entry.first_token)
        for entry in file.raw_directives
        if isinstance(entry, models.Transaction)
    }
    lines: dict[int, int] = {}
    line = 0
    for token in file.token_store:
        if id(token) in wanted:
            lines[id(token)] = line
        line += token.size.line
    return lines


def source_index(file: models.File) -> SourceIndex:
    """First lines of an accepted journal's entries, in one walk over the tokens."""
    entries: list[tuple[models.RawTreeModel, int]] = []
    for entry in file.raw_directives:
        if isinstance(entry, (models.BlockComment, models.IgnoredLine)):
            continue
        first = next(t for t in entry.tokens if not isinstance(t, (*_LAYOUT, *_COMMENTS)))
        entries.append((entry, id(first)))
    wanted = {first for _entry, first in entries}
    lines: dict[int, int] = {}
    line = 1
    for token in file.token_store:
        if id(token) in wanted:
            lines[id(token)] = line
        line += token.size.line
    headers: list[int] = []
    transactions: list[int] = []
    declarations: dict[str, int] = {}
    budgets: set[int] = set()
    options: list[tuple[str, int]] = []
    for entry, first in entries:
        line = lines[first]
        headers.append(line)
        if isinstance(entry, models.Transaction):
            transactions.append(line)
        elif isinstance(entry, models.Open):
            declarations[entry.account] = line
        elif isinstance(entry, models.Custom) and entry.type == "budget":
            budgets.add(line)
        elif isinstance(entry, models.Option):
            options.append((entry.key, line))
    return SourceIndex(
        tuple(headers), tuple(transactions), declarations, frozenset(budgets), tuple(options)
    )


def transaction_time(timestamp: str) -> str:
    clock = datetime.fromisoformat(timestamp).time()
    return clock.isoformat(timespec="seconds" if clock.second else "minutes")


def open_account(account: Account) -> str:
    return render(
        models.Open.from_value(
            account.opened,
            account.id,
            list(account.currencies),
            meta={"name": account.name},
        )
    )


def open_category(category: Category) -> str:
    return render(
        models.Open.from_value(
            category.opened,
            category.id,
            list(category.currencies),
            meta={"name": category.name},
        )
    )


def transaction_text(transaction: Transaction) -> str:
    exchange = any(p.total_price is not None for p in transaction.postings)
    return render(
        models.Transaction.from_value(
            transaction.date,
            transaction.payee or None,
            transaction.narration,
            [
                models.Posting.from_value(
                    p.account,
                    p.amount.quantize(Decimal(".01")) if exchange else p.amount,
                    p.currency,
                    price=models.TotalPrice.from_value(
                        p.total_price.quantize(Decimal(".01")), p.price_currency
                    )
                    if p.total_price is not None
                    else None,
                )
                for p in transaction.postings
            ],
            meta={"time": transaction_time(transaction.timestamp)},
            links=transaction.links,
            tags=transaction.tags,
        )
    )


def equity_declaration(opened: date) -> str:
    return render(models.Open.from_value(opened, EQUITY, []))
