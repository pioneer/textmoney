"""Accounting rules and refusal texts shared by both journal readers, free of any parser."""

import re
from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field, replace
from datetime import date, time
from decimal import Decimal

from babel.core import Locale, UnknownLocaleError

from app.domain.ledger import (
    ADJUSTMENTS,
    EQUITY,
    JournalRefused,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
)

PRESERVED = "Original bytes preserved; saving blocked."
SYNTAX_REASON = "Unsupported or invalid Beancount syntax. Check the directive and its indentation."
_ENTRY_REASONS = {
    "budget_interval_error": (
        "Budget interval must be daily, weekly, monthly, quarterly or yearly."
    ),
    "budget_directive_error": "Budget needs an account, interval string and amount with currency.",
    "budget_amount_error": "Budget amount must be a finite decimal.",
    "exchange_invalid": (
        "Invalid exchange postings. Use one explicit positive conversion price "
        "and matching source, destination and optional fee amounts."
    ),
    "crud_transaction_readonly": (
        "Unsupported posting structure. Use explicit balanced movements between "
        "declared accounts; complex booking requires the official engine."
    ),
}


@dataclass(frozen=True)
class SourceIndex:
    """Where the entries of an accepted text start, recorded by the reader for `source_edits`.

    Lines count from 1 and end at `"\\n"` only, as both readers count them.
    """

    headers: tuple[int, ...]  # first line of every directive and `option` line, ascending
    transactions: tuple[int, ...]  # first lines of transactions, in file order
    declarations: Mapping[str, int]  # account -> first line of its `open`
    budgets: frozenset[int]  # first lines of `custom "budget"` directives
    options: tuple[tuple[str, int], ...]  # (key, line) of `option` lines, in file order
    # Position of a transaction in `transactions` -> for each of its postings, the position of the
    # written posting it comes from. Only transactions with a left-out amount have an entry; for
    # any other there is one written posting per posting, in order.
    filled: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    balances: frozenset[int] = frozenset()  # first lines of `balance` directives


def entry_error(kind: str, line: int, reason: str) -> JournalRefused:
    """The refusal of one directive; `kind` is its name, such as `Transaction`."""
    reason = _ENTRY_REASONS.get(reason, reason)
    return JournalRefused(
        f"Line {line} ({kind} directive): {reason} {PRESERVED}", reason=reason, line=line
    )


def syntax_error(line: int | None, column: int | None) -> JournalRefused:
    reason = SYNTAX_REASON
    message = (
        f"{reason} {PRESERVED}"
        if line is None
        else f"Line {line}, column {column}: {reason[0].lower()}{reason[1:]} {PRESERVED}"
    )
    return JournalRefused(message, reason=reason, line=line, column=column)


def arithmetic_error() -> JournalRefused:
    """An expression that cannot be evaluated where no directive can be named."""
    reason = "Invalid monetary expression."
    return JournalRefused(f"{reason} Saving blocked; journal preserved.", reason=reason)


def transaction_clock(value: object) -> time:
    """The time a `time` metadata value names; the error says why it names none."""
    if (
        not isinstance(value, str)
        or len(value) not in {5, 8}
        or value[2] != ":"
        or (len(value) == 8 and value[5] != ":")
    ):
        raise LedgerError('Transaction time must be a quoted "HH:MM" or "HH:MM:SS".')
    try:
        parsed = time.fromisoformat(value)
        if parsed.tzinfo is not None:
            raise ValueError("offset not allowed")
    except ValueError:
        raise LedgerError('Transaction time must be a valid local "HH:MM" or "HH:MM:SS".') from None
    return parsed


def common_kind(postings: tuple[Posting, ...], accounts: Set[str]) -> str | None:
    """The kind of a two-posting entry between an account and a category or equity account.

    `accounts` are the ledger's account ids, built once per journal. `None` for every other shape.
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
    elif name.startswith("Income:"):
        if category.amount < 0 < account.amount:
            return "income"
    elif name in (EQUITY, ADJUSTMENTS) and sum((first.amount, second.amount), Decimal(0)) == 0:
        return "opening" if name == EQUITY else "adjustment"
    return None


def infer_transaction_kind(transaction: Transaction, ledger: Ledger, accounts: Set[str]) -> str:
    """What a transaction is. `accounts` are the ledger's account ids, built once per journal."""
    if kind := common_kind(transaction.postings, accounts):
        return kind
    try:
        return ledger.cashflow_details(transaction).kind
    except LedgerError:
        try:
            ledger.transfer_details(transaction)
        except LedgerError:
            return "external"
        return "transfer"


def resolve_related_expenses(
    ledger: Ledger, transactions: list[Transaction]
) -> tuple[Transaction, ...]:
    """Point each reimbursement at the one expense it shares a link with."""
    linked_expenses: dict[str, list[Transaction]] = {}
    for transaction in transactions:
        if transaction.kind == "expense":
            for link in transaction.links:
                linked_expenses.setdefault(link, []).append(transaction)
    if not linked_expenses:
        return tuple(transactions)
    resolved: list[Transaction] = []
    for transaction in transactions:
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
    return tuple(resolved)


def budget_settings(options: Iterable[tuple[date, str, str]]) -> tuple[str | None, str, bool]:
    """Locale, fiscal year end and inverted income from the dated `fava-option` entries."""
    values = {key: value for _, key, value in sorted(options, key=lambda item: item[0])}
    locale = values.get("locale")
    fiscal_year_end = values.get("fiscal_year_end", "12-31")
    try:
        if locale is not None:
            Locale.parse(locale)
        month, day = map(int, fiscal_year_end.split("-"))
        if not re.fullmatch(r"\d{2}-\d{2}", fiscal_year_end):
            raise ValueError("Invalid fiscal year end")
        date(2001, (month - 1) % 12 + 1, day)
    except (ValueError, UnknownLocaleError) as exc:
        raise JournalRefused("budget_settings_error", reason="budget_settings_error") from exc
    invert_income = values.get("invert_income_liabilities_equity", "false").lower() == "true"
    return locale, fiscal_year_end, invert_income


def currency_precisions(
    places: Mapping[str, Mapping[int, int]], declared: Mapping[str, int]
) -> tuple[tuple[str, int], ...]:
    """Decimal places per currency: the declared ones, else the most common in the journal.

    `places` counts the amounts by their number of places, in first-seen order of currencies.
    """
    return tuple(
        (currency, declared.get(currency, max(counts, key=lambda n: (counts[n], n))))
        for currency, counts in places.items()
    ) + tuple((currency, value) for currency, value in declared.items() if currency not in places)


def check_balances(ledger: Ledger, today: date) -> tuple[int, str] | None:
    """The first transaction that makes `Ledger.balances` fail, and the full run's error text.

    Every transaction is checked on its own, so once a prefix fails all longer ones fail too.
    """
    try:
        ledger.balances(today=today)
    except LedgerError as exc:
        low, high = 1, len(ledger.transactions)
        if not high:
            raise
        while low < high:
            middle = (low + high) // 2
            try:
                replace(ledger, transactions=ledger.transactions[:middle]).balances(today=today)
            except LedgerError:
                high = middle
            else:
                low = middle + 1
        return low - 1, str(exc)
    return None
