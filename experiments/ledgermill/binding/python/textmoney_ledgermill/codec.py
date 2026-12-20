"""Variant C of issue #104: Ledgermill through the binding, converted to TextMoney's ``Ledger``.

``LedgermillCodec.parse`` is a drop-in candidate for ``JournalCodec.parse``: same input, same
``Ledger``, same refusals of what TextMoney's domain cannot represent. It duplicates the
conversion rules of ``app.infrastructure.beancount_journal`` on purpose, so the production
codec stays untouched while the experiment runs; a migration would share one implementation.

Ledgermill adds full Beancount validation on top: any error finding blocks the journal, so a
balance TextMoney shows is never computed from a ledger the engine rejects.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from babel.core import Locale, UnknownLocaleError

from app.domain.budgets import Budget, Price, interval_name
from app.domain.ledger import (
    ADJUSTMENTS,
    EQUITY,
    Account,
    Category,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
    account_path,
    currency_code,
    display_name,
)
from app.infrastructure.journal_rules import infer_transaction_kind

from . import Loaded, decode_value, load_text, number

FILENAME = "textmoney.beancount"
PRAGMA = re.compile(rb"^(option|include|plugin)\b[^\n]*", re.MULTILINE)
OPTION = re.compile(r'^option\s+"([^"]*)"\s+"([^"]*)"')
# autobean-refactor class names, so refusals read exactly as the current codec's.
MODEL_NAMES = {
    "open": "Open",
    "close": "Close",
    "transaction": "Transaction",
    "price": "Price",
    "balance": "Balance",
    "pad": "Pad",
    "commodity": "Commodity",
    "note": "Note",
    "event": "Event",
    "query": "Query",
    "custom": "Custom",
    "document": "Document",
    "option": "Option",
    "include": "Include",
    "plugin": "Plugin",
}
SAFE = {"note", "event", "price", "commodity", "custom", "document"}
BUDGET_REASONS = {
    "budget_interval_error": "Budget interval must be daily, weekly, monthly, quarterly or yearly.",
    "budget_directive_error": "Budget needs an account, interval string and amount with currency.",
    "budget_amount_error": "Budget amount must be a finite decimal.",
}


@dataclass(frozen=True)
class Entry:
    """One directive or pragma line, in file order."""

    kind: str
    line: int
    start: int
    data: Mapping[str, Any]


def iso_date(text: str) -> date:
    """A directive date. The engine accepts dates such as ``0000-01-01`` that ``datetime`` cannot
    represent (found by fuzzing); that is a refusal like any other, not a stray ``ValueError``."""
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise LedgerError("Unsupported date; use the official engine.") from exc


def entry_error(entry: Entry, reason: str) -> LedgerError:
    reason = BUDGET_REASONS.get(reason, reason)
    return LedgerError(
        f"Line {entry.line} ({MODEL_NAMES[entry.kind]} directive): {reason} "
        "Original bytes preserved; saving blocked."
    )


def pragma_entries(data: bytes) -> list[Entry]:
    """`option`, `include` and `plugin` lines: the syntax pass reads only some of them."""
    entries = []
    for match in PRAGMA.finditer(data):
        text = match.group(0).decode("utf-8")
        line = data.count(b"\n", 0, match.start()) + 1
        option = OPTION.match(text)
        values: dict[str, Any] = {"text": text}
        if option:
            values["key"], values["value"] = option.groups()
        entries.append(Entry(match.group(1).decode(), line, match.start(), values))
    return entries


def ordered_entries(loaded: Loaded, data: bytes) -> list[Entry]:
    syntax = loaded.syntax(0)
    if not syntax["ok"]:
        _, start, _, line = syntax["errors"][0]
        column = start - (data.rfind(b"\n", 0, start) + 1) + 1
        raise LedgerError(
            f"Line {line}, column {column}: unsupported or invalid Beancount syntax. "
            "Check the directive and its indentation. "
            "Original bytes preserved; saving blocked."
        )
    entries = [
        Entry(directive["kind"], directive["line"], directive["span"][0], directive)
        for directive in syntax["directives"]
    ]
    entries.extend(pragma_entries(data))
    entries.sort(key=lambda entry: entry.start)
    return entries


def identity_line(data: bytes, start: int, line: int) -> int:
    """The line TextMoney's transaction id names: autobean starts a directive at the column-0
    comment lines directly above it (no blank line between), so the id counts from there."""
    while line > 1:
        end = data.rfind(b"\n", 0, start)
        if end < 0:
            break
        previous = data.rfind(b"\n", 0, end) + 1
        if not data[previous:end].rstrip(b"\r").startswith(b";"):
            break
        start, line = previous, line - 1
    return line


def amount_values(values: Any) -> list[tuple[str, Decimal]]:
    return [
        (decoded[1], decoded[0])
        for value in values
        if value[0] == "amount" and isinstance(decoded := decode_value(value), tuple)
    ]


def parse_budget(entry: Entry) -> Budget:
    values = [decode_value(value) for value in entry.data["values"]]
    kinds = [value[0] for value in entry.data["values"]]
    if (
        len(values) < 3
        or kinds[0] not in {"account", "string"}
        or kinds[1] != "string"
        or kinds[2] != "amount"
    ):
        raise LedgerError("budget_directive_error")
    account, interval, amount = values[:3]
    assert isinstance(account, str) and isinstance(interval, str) and isinstance(amount, tuple)
    budgeted, currency = amount
    if not budgeted.is_finite():
        raise LedgerError("budget_amount_error")
    return Budget(
        f"budget-line-{entry.line}",
        account,
        iso_date(entry.data["date"]),
        interval_name(interval),
        budgeted,
        currency,
    )


def refuse_links(entry: Entry) -> None:
    """Beancount's grammar has no link as a metadata or ``custom`` value; Ledgermill reads one."""
    data = entry.data
    values = [*data["meta"].values(), *data.get("values", [])]
    for posting in data.get("postings", []):
        values.extend(posting["meta"].values())
    if any(kind == "link" for kind, _ in values):
        raise LedgerError("A link is not a valid metadata value.")


def validate_entry(entry: Entry) -> None:
    """The per-directive refusals of ``JournalCodec._validate_entry``."""
    data = entry.data
    if entry.kind not in {"option", "include", "plugin"}:
        refuse_links(entry)
    if entry.kind == "option":
        if data.get("key") not in {"title", "operating_currency"}:
            raise LedgerError("Unsupported accounting option; use the official engine.")
        if data["key"] == "operating_currency":
            currency_code(data["value"])
    if entry.kind == "open":
        if data["booking"] is not None:
            raise LedgerError("Lot booking requires the official engine.")
        name = data["meta"].get("name", ("string", data["account"]))
        if name[0] != "string":
            raise LedgerError("Account name metadata must be a string.")
        display_name(name[1])
        for currency in data["currencies"]:
            currency_code(currency)
        if data["account"].startswith(("Assets:", "Liabilities:", "Expenses:", "Income:")):
            account_path(data["account"], data["account"].split(":")[0])
    if entry.kind == "transaction":
        for posting in data["postings"]:
            if posting["number"] is None or posting["currency"] is None or posting["cost"]:
                raise LedgerError("Posting inference and cost lots require the official engine.")
            currency_code(posting["currency"])
            price = posting["price"]
            if price is not None:
                if price[1] is None or price[2] is None:
                    raise LedgerError("Exchange prices need explicit amounts and currencies.")
                currency_code(price[2])
    if entry.kind in {"include", "close", "balance", "pad", "plugin"}:
        raise LedgerError("Unsupported accounting semantics; use the official engine.")


def transaction_clock(entry: Entry) -> tuple[time, bool]:
    meta = entry.data["meta"]
    kind, clock = meta.get("time", ("string", "00:00"))
    if (
        kind != "string"
        or len(clock) not in {5, 8}
        or clock[2] != ":"
        or (len(clock) == 8 and clock[5] != ":")
    ):
        raise entry_error(entry, 'Transaction time must be a quoted "HH:MM" or "HH:MM:SS".')
    try:
        parsed = time.fromisoformat(clock)
        if parsed.tzinfo is not None:
            raise ValueError("offset not allowed")
    except ValueError:
        raise entry_error(
            entry, 'Transaction time must be a valid local "HH:MM" or "HH:MM:SS".'
        ) from None
    return parsed, "time" in meta


class LedgermillCodec:
    """Parse a TextMoney journal with Ledgermill; same result as ``JournalCodec.parse``."""

    def __init__(self, *, today: Callable[[], date] = date.today, name: str = FILENAME) -> None:
        """``name`` is the journal's file name, reported in findings. It never changes how the
        text is read: the binding reads every file as Beancount, whatever its extension."""
        self.today = today
        self.name = name
        self.warnings: list[Mapping[str, Any]] = []

    def parse(self, text: str) -> Ledger:
        return self.convert(load_text(text, self.name), text)

    def convert(self, loaded: Loaded, text: str) -> Ledger:
        data = text.encode("utf-8")
        entries = ordered_entries(loaded, data)
        findings = loaded.findings()
        self.warnings = [finding for finding in findings if finding["severity"] != "error"]
        ledger, transaction_entries = self._ledger(entries, data)
        refused = [finding for finding in findings if finding["severity"] == "error"]
        if refused:
            first = refused[0]
            raise LedgerError(
                f"Line {first['line']}: the accounting engine rejected the journal "
                f"({first['code']}: {first['message']}) "
                "Original bytes preserved; saving blocked."
            )
        try:
            ledger.balances(today=self.today())
        except LedgerError as exc:
            for index, entry in enumerate(transaction_entries):
                try:
                    replace(ledger, transactions=ledger.transactions[: index + 1]).balances(
                        today=self.today()
                    )
                except LedgerError:
                    raise entry_error(entry, str(exc)) from None
            raise
        return ledger

    def _ledger(self, entries: list[Entry], source: bytes) -> tuple[Ledger, list[Entry]]:
        accounts: list[Account] = []
        categories: list[Category] = []
        transactions: list[Transaction] = []
        budgets: list[Budget] = []
        prices: list[Price] = []
        fractional: dict[str, Counter[int]] = defaultdict(Counter)
        precisions: dict[str, int] = {}
        budget_options: list[tuple[date, str, str]] = []
        transaction_entries: list[Entry] = []
        equity_opened = None
        adjustments_opened = None
        operating_currencies: list[str] = []
        names: set[str] = set()
        current: Entry | None = None
        try:
            for entry in entries:
                current = entry
                try:
                    validate_entry(entry)
                except LedgerError as exc:
                    raise entry_error(entry, str(exc)) from None
                except ArithmeticError:
                    raise entry_error(entry, "Invalid monetary expression.") from None
                data = entry.data
                kind = entry.kind
                if kind == "custom" and data["type"] == "budget":
                    try:
                        budgets.append(parse_budget(entry))
                    except LedgerError as exc:
                        raise entry_error(entry, str(exc)) from None
                if kind == "custom" and data["type"] == "fava-option":
                    values = data["values"]
                    if len(values) >= 2 and values[0][0] == "string" and values[1][0] == "string":
                        budget_options.append(
                            (
                                iso_date(data["date"]),
                                values[0][1].replace("-", "_"),
                                values[1][1],
                            )
                        )
                if kind == "price":
                    prices.append(
                        Price(
                            iso_date(data["date"]),
                            data["currency"],
                            number(data["number"]),
                            data["quote"],
                        )
                    )
                if kind == "commodity" and "precision" in data["meta"]:
                    try:
                        precisions[data["currency"]] = int(
                            str(decode_value(data["meta"]["precision"]))
                        )
                    except ValueError:
                        raise entry_error(entry, "Invalid commodity display precision.") from None
                amounts: list[tuple[str, Decimal]] = []
                if kind in {
                    "open",
                    "transaction",
                    "note",
                    "event",
                    "price",
                    "commodity",
                    "custom",
                } | {"document"}:
                    amounts.extend(amount_values(data["meta"].values()))
                if kind == "custom":
                    amounts.extend(amount_values(data["values"]))
                elif kind == "price":
                    amounts.append((data["quote"], number(data["number"])))
                elif kind == "transaction":
                    for posting in data["postings"]:
                        amounts.extend(amount_values(posting["meta"].values()))
                        if posting["currency"] is not None and posting["number"] is not None:
                            amounts.append((posting["currency"], number(posting["number"])))
                        price = posting["price"]
                        if price is not None and price[1] is not None and price[2] is not None:
                            amounts.append((price[2], number(price[1])))
                for currency, quantity in amounts:
                    exponent = quantity.as_tuple().exponent
                    assert isinstance(exponent, int)
                    fractional[currency][max(0, -exponent)] += 1
                if kind in SAFE:
                    continue
                if kind == "option":
                    if data["key"] == "operating_currency":
                        operating_currencies.append(currency_code(data["value"]))
                elif kind == "open":
                    account = data["account"]
                    if account in names:
                        raise entry_error(entry, "Duplicate account declaration.")
                    names.add(account)
                    name = display_name(data["meta"].get("name", ("string", account))[1])
                    active_value = data["meta"].get("textmoney-active", ("bool", "TRUE"))
                    if active_value[0] != "bool":
                        raise entry_error(entry, "textmoney-active metadata must be boolean.")
                    active = decode_value(active_value)
                    assert isinstance(active, bool)
                    currencies = list(data["currencies"])
                    opened = iso_date(data["date"])
                    if account.startswith(("Assets:", "Liabilities:")):
                        account_path(account, account.split(":")[0])
                        if len(currencies) != 1:
                            raise entry_error(
                                entry, "Each ordinary account needs exactly one declared currency."
                            )
                        accounts.append(
                            Account(account, name, (currency_code(currencies[0]),), opened, active)
                        )
                    elif account.startswith(("Expenses:", "Income:")):
                        account_path(account, account.split(":")[0])
                        if currencies:
                            raise entry_error(
                                entry, "Expense category declarations must not restrict currencies."
                            )
                        categories.append(Category(account, name, opened, active))
                    elif account in {EQUITY, ADJUSTMENTS}:
                        if currencies:
                            raise entry_error(
                                entry, "Opening-balance equity must not restrict currencies."
                            )
                        if account == EQUITY:
                            equity_opened = opened
                        else:
                            adjustments_opened = opened
                    else:
                        raise entry_error(
                            entry, "This account type requires unsupported accounting semantics."
                        )
                elif kind == "transaction":
                    postings = []
                    for posting in data["postings"]:
                        price = posting["price"]
                        rate = number(price[1]) if price is not None else None
                        postings.append(
                            Posting(
                                posting["account"],
                                number(posting["number"]),
                                currency_code(posting["currency"]),
                                rate if price is not None and price[0] == "total" else None,
                                currency_code(price[2]) if price is not None else None,
                                rate if price is not None and price[0] == "unit" else None,
                            )
                        )
                    clock, has_time = transaction_clock(entry)
                    occurred = iso_date(data["date"])
                    line = identity_line(source, entry.start, entry.line)
                    transactions.append(
                        Transaction(
                            f"source-{len(transactions)}-line-{line}",
                            occurred,
                            datetime.combine(occurred, clock).isoformat(),
                            data["payee"] or "",
                            data["narration"] or "",
                            tuple(postings),
                            "external",
                            links=tuple(data["links"]),
                            tags=tuple(data["tags"]),
                            has_time=has_time,
                        )
                    )
                    transaction_entries.append(entry)
                else:
                    raise entry_error(
                        entry, "This directive requires unsupported accounting semantics."
                    )
        except ArithmeticError:
            # `current` is the directive being converted: a nested or oversized expression ends
            # here, as a refusal that names it, never as an exception of its own.
            assert current is not None
            raise entry_error(current, "Invalid monetary expression.") from None
        options = {key: value for _, key, value in sorted(budget_options, key=lambda item: item[0])}
        locale = options.get("locale")
        fiscal_year_end = options.get("fiscal_year_end", "12-31")
        try:
            if locale is not None:
                Locale.parse(locale)
            month, day = map(int, fiscal_year_end.split("-"))
            if not re.fullmatch(r"\d{2}-\d{2}", fiscal_year_end):
                raise ValueError("Invalid fiscal year end")
            date(2001, (month - 1) % 12 + 1, day)
        except (ValueError, UnknownLocaleError) as exc:
            raise LedgerError("budget_settings_error") from exc
        ledger = Ledger(
            tuple(accounts),
            tuple(categories),
            tuple(transactions),
            equity_opened,
            tuple(dict.fromkeys(operating_currencies)),
            adjustments_opened,
            budgets=tuple(budgets),
            prices=tuple(prices),
            currency_precisions=tuple(
                (currency, precisions.get(currency, max(counts, key=lambda n: (counts[n], n))))
                for currency, counts in fractional.items()
            )
            + tuple(
                (currency, value)
                for currency, value in precisions.items()
                if currency not in fractional
            ),
            budget_locale=locale,
            fiscal_year_end=fiscal_year_end,
            invert_income=options.get("invert_income_liabilities_equity", "false").lower()
            == "true",
        )
        return self._resolve_kinds(ledger), transaction_entries

    @staticmethod
    def _resolve_kinds(ledger: Ledger) -> Ledger:
        known = {account.id for account in ledger.accounts}
        inferred = tuple(
            replace(transaction, kind=infer_transaction_kind(transaction, ledger, known))
            for transaction in ledger.transactions
        )
        linked_expenses: dict[str, list[Transaction]] = {}
        for transaction in inferred:
            if transaction.kind == "expense":
                for link in transaction.links:
                    linked_expenses.setdefault(link, []).append(transaction)
        resolved = []
        for transaction in inferred:
            if transaction.kind == "reimbursement":
                candidates = {
                    expense.id
                    for link in transaction.links
                    for expense in linked_expenses.get(link, [])
                    if expense.date <= transaction.date
                    and any(
                        debit.account == credit.account and debit.currency == credit.currency
                        for debit in ledger.cashflow_details(expense).visible_lines
                        for credit in transaction.postings
                    )
                }
                if len(candidates) == 1:
                    transaction = replace(transaction, related_expense=candidates.pop())
            resolved.append(transaction)
        return replace(ledger, transactions=tuple(resolved))
