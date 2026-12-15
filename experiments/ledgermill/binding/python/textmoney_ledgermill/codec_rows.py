"""Variant E of issue #104: the Ledgermill codec on the binding's ready rows.

``LedgermillRowsCodec.parse`` returns exactly the ``Ledger`` of ``LedgermillCodec.parse`` (and so
of ``JournalCodec.parse``), but transactions come from the native rows: ordered, validated, with
exact ``Decimal`` numbers, dates, ids and decimal places computed in Rust. Python only builds the
domain objects. The few other directives (accounts, budgets, prices, options) go through the same
per-directive rules as the reference codec.

The rows cover only what they reproduce exactly. A journal with anything else (an arithmetic
expression, a refused construct, an engine error, a failed balance check) is converted by the
reference codec, which raises the original error. ``last_path`` says which path answered, so a
benchmark can never time the fast path while the reference path ran.
"""

import re
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from babel.core import Locale, UnknownLocaleError

from app.domain.budgets import Price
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
from app.infrastructure.beancount_journal import _infer_transaction_kind

from . import Loaded, decode_value, load_text, number
from .codec import (
    FILENAME,
    SAFE,
    Entry,
    LedgermillCodec,
    iso_date,
    parse_budget,
    pragma_entries,
    validate_entry,
)

FAST = "fast"


def quick_kind(postings: tuple[Posting, ...], accounts: set[str]) -> str | None:
    """The kind of the common two-posting expense, reimbursement or income; ``None`` otherwise.

    These are the first branches of the domain's ``_infer_transaction_kind`` with the account set
    built once. Everything else is left to that function itself.
    """
    if len(postings) != 2:
        return None
    first, second = postings
    first_ordinary = first.account in accounts
    if first_ordinary == (second.account in accounts):
        return None
    account, category = (first, second) if first_ordinary else (second, first)
    name = category.account
    if name.startswith("Expenses:"):
        if account.amount < 0 < category.amount:
            return "expense"
        if category.amount < 0 < account.amount:
            return "reimbursement"
    elif name.startswith("Income:") and category.amount < 0 < account.amount:
        return "income"
    return None


class LedgermillRowsCodec(LedgermillCodec):
    """Drop-in for ``LedgermillCodec``, faster on regular journals, identical results."""

    def __init__(self, *, parallel: bool = True, **options: Any) -> None:
        super().__init__(**options)
        self.last_path = ""
        self.parallel = parallel

    def parse(self, text: str) -> Ledger:
        return self.convert(load_text(text, FILENAME, rows=True, parallel=self.parallel), text)

    def convert(self, loaded: Loaded, text: str) -> Ledger:
        reason = self._unavailable(loaded)
        if reason is None:
            try:
                ledger = self._fast(loaded, text)
            except Exception as exc:  # noqa: BLE001 - the reference codec answers, reason recorded
                reason = f"{type(exc).__name__}: {exc}"
            else:
                self.last_path = FAST
                return ledger
        self.last_path = f"reference ({reason})"
        return super().convert(loaded, text)

    @staticmethod
    def _unavailable(loaded: Loaded) -> str | None:
        if loaded.rows is None:
            return loaded.irregular or "rows not requested"
        if any(finding["severity"] == "error" for finding in loaded.findings()):
            return "the engine reported errors"
        return None

    def _fast(self, loaded: Loaded, text: str) -> Ledger:
        rows = loaded.rows
        assert rows is not None
        findings = loaded.findings()
        data = text.encode("utf-8")
        entries = [
            Entry(directive["kind"], directive["line"], directive["span"][0], directive)
            for directive in rows["others"]
        ]
        entries.extend(pragma_entries(data))
        entries.sort(key=lambda entry: entry.start)
        ledger = self._ledger_rows(entries, rows)
        today = self.today()
        ledger.balances(today=today)
        self.warnings = [finding for finding in findings if finding["severity"] != "error"]
        return ledger

    def _ledger_rows(self, entries: list[Entry], rows: dict[str, Any]) -> Ledger:
        accounts: list[Account] = []
        categories: list[Category] = []
        budgets = []
        prices: list[Price] = []
        fractional: dict[str, Counter[int]] = defaultdict(Counter)
        first: dict[str, tuple[int, int]] = {}
        precisions: dict[str, int] = {}
        budget_options: list[tuple[date, str, str]] = []
        equity_opened = None
        adjustments_opened = None
        operating_currencies: list[str] = []
        names: set[str] = set()
        for entry in entries:
            validate_entry(entry)
            data = entry.data
            kind = entry.kind
            if kind == "custom" and data["type"] == "budget":
                budgets.append(parse_budget(entry))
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
                precisions[data["currency"]] = int(str(decode_value(data["meta"]["precision"])))
            amounts: list[tuple[str, Decimal]] = []
            if kind in {"open", "note", "event", "price", "commodity", "custom", "document"}:
                amounts.extend(amount_values(data["meta"].values()))
            if kind == "custom":
                amounts.extend(amount_values(data["values"]))
            elif kind == "price":
                amounts.append((data["quote"], number(data["number"])))
            for sequence, (currency, quantity) in enumerate(amounts):
                exponent = quantity.as_tuple().exponent
                assert isinstance(exponent, int)
                first.setdefault(currency, (entry.start, sequence))
                fractional[currency][max(0, -exponent)] += 1
            if kind in SAFE:
                continue
            if kind == "option":
                if data["key"] == "operating_currency":
                    operating_currencies.append(currency_code(data["value"]))
            elif kind == "open":
                account = data["account"]
                if account in names:
                    raise LedgerError("Duplicate account declaration.")
                names.add(account)
                name = display_name(data["meta"].get("name", ("string", account))[1])
                active_value = data["meta"].get("textmoney-active", ("bool", "TRUE"))
                if active_value[0] != "bool":
                    raise LedgerError("textmoney-active metadata must be boolean.")
                active = decode_value(active_value)
                assert isinstance(active, bool)
                currencies = list(data["currencies"])
                opened = iso_date(data["date"])
                if account.startswith(("Assets:", "Liabilities:")):
                    account_path(account, account.split(":")[0])
                    if len(currencies) != 1:
                        raise LedgerError("Each ordinary account needs exactly one currency.")
                    accounts.append(
                        Account(account, name, currency_code(currencies[0]), opened, active)
                    )
                elif account.startswith(("Expenses:", "Income:")):
                    account_path(account, account.split(":")[0])
                    if currencies:
                        raise LedgerError("Categories must not restrict currencies.")
                    categories.append(Category(account, name, opened, active))
                elif account in {EQUITY, ADJUSTMENTS}:
                    if currencies:
                        raise LedgerError("Equity accounts must not restrict currencies.")
                    if account == EQUITY:
                        equity_opened = opened
                    else:
                        adjustments_opened = opened
                else:
                    raise LedgerError("Unsupported account type.")
            else:
                raise LedgerError("Unsupported directive.")
        # Decimal places counted in Rust for the transactions, merged in first-seen order.
        for currency, position, counts in rows["places"]:
            if currency not in first or position < first[currency]:
                first[currency] = position
            for places, count in counts:
                fractional[currency][places] += count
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
            (),
            equity_opened,
            tuple(dict.fromkeys(operating_currencies)),
            adjustments_opened,
            budgets=tuple(budgets),
            prices=tuple(prices),
            currency_precisions=tuple(
                (
                    currency,
                    precisions.get(
                        currency,
                        max(fractional[currency], key=lambda n: (fractional[currency][n], n)),
                    ),
                )
                for currency in sorted(fractional, key=first.__getitem__)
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
        return replace(ledger, transactions=self._transactions(ledger, rows["transactions"]))

    @staticmethod
    def _transactions(ledger: Ledger, rows: list[tuple[Any, ...]]) -> tuple[Transaction, ...]:
        known = {account.id for account in ledger.accounts}
        transactions: list[Transaction] = []
        append = transactions.append
        for identity, occurred, stamp, payee, narration, raw, links, tags, has_time in rows:
            postings = tuple([Posting(*posting) for posting in raw])
            kind = quick_kind(postings, known)
            if kind is None:
                provisional = Transaction(
                    identity,
                    occurred,
                    stamp,
                    payee,
                    narration,
                    postings,
                    "external",
                    links=links,
                    tags=tags,
                    has_time=has_time,
                )
                kind = _infer_transaction_kind(provisional, ledger)
            append(
                Transaction(
                    identity,
                    occurred,
                    stamp,
                    payee,
                    narration,
                    postings,
                    kind,
                    None,
                    "added",
                    links,
                    tags,
                    has_time,
                )
            )
        linked_expenses: dict[str, list[Transaction]] = {}
        for transaction in transactions:
            if transaction.kind == "expense":
                for link in transaction.links:
                    linked_expenses.setdefault(link, []).append(transaction)
        if linked_expenses:
            for index, transaction in enumerate(transactions):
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
                        transactions[index] = replace(transaction, related_expense=candidates.pop())
        return tuple(transactions)


def amount_values(values: Any) -> list[tuple[str, Decimal]]:
    return [
        (decoded[1], decoded[0])
        for value in values
        if value[0] == "amount" and isinstance(decoded := decode_value(value), tuple)
    ]
