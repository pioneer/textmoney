"""Currency-safe summaries derived from the validated ledger."""

from calendar import monthrange
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Any

from app.domain.ledger import ZERO, Ledger, LedgerError, Posting, Transaction


@dataclass(frozen=True)
class CategoryReport:
    identifier: str
    name: str
    amounts: tuple[tuple[str, Decimal], ...]
    children: tuple["CategoryReport", ...] = ()
    active: bool = True
    closed: date | None = None

    def amount(self, currency: str) -> Decimal:
        return dict(self.amounts).get(currency, ZERO)


def categories_by_amount(
    categories: tuple[CategoryReport, ...], currency: str
) -> tuple[CategoryReport, ...]:
    """Largest ``currency`` amount first at every level; equal amounts by name, then identifier."""
    return tuple(
        replace(item, children=categories_by_amount(item.children, currency))
        for item in sorted(
            categories,
            key=lambda item: (-item.amount(currency), item.name.casefold(), item.identifier),
        )
    )


@dataclass(frozen=True)
class CurrencyReport:
    currency: str
    income: Decimal
    expenses: Decimal

    @property
    def net(self) -> Decimal:
        with localcontext() as context:
            context.prec = 50
            return self.income - self.expenses


@dataclass(frozen=True)
class PeriodReport:
    currencies: tuple[CurrencyReport, ...]
    income_categories: tuple[CategoryReport, ...]
    expense_categories: tuple[CategoryReport, ...]
    unassigned_income: tuple[tuple[str, Decimal], ...]
    unassigned_expenses: tuple[tuple[str, Decimal], ...]


@dataclass(frozen=True)
class AccountBalance:
    identifier: str
    name: str
    currency: str
    opening: Decimal
    change: Decimal
    closed: date | None = None

    @property
    def closing(self) -> Decimal:
        with localcontext() as context:
            context.prec = 50
            return self.opening + self.change


def account_balances(ledger: Ledger, start: date, end: date) -> tuple[AccountBalance, ...]:
    """Per-account balance before ``start``, inclusive change, and balance after ``end``."""
    if end < start:
        raise LedgerError("report_date_range")
    accounts = {account.id: account for account in ledger.accounts if account.opened <= end}
    opening: dict[tuple[str, str], Decimal] = {}
    change: dict[tuple[str, str], Decimal] = {}
    with localcontext() as context:
        context.prec = 50
        for transaction in ledger.transactions:
            if transaction.date > end:
                continue
            target = opening if transaction.date < start else change
            for posting in transaction.postings:
                if posting.account in accounts:
                    key = (posting.account, posting.currency)
                    target[key] = target.get(key, ZERO) + posting.amount
    rows = []
    for account in sorted(accounts.values(), key=lambda item: (item.name, item.id)):
        visible = account.active and (account.closed is None or account.closed >= start)
        for currency in ledger.account_currencies(account.id):
            key = (account.id, currency)
            if opening.get(key, ZERO) or change.get(key, ZERO) or visible:
                rows.append(
                    AccountBalance(
                        account.id,
                        account.name,
                        currency,
                        opening.get(key, ZERO),
                        change.get(key, ZERO),
                        account.closed,
                    )
                )
    return tuple(rows)


def shift_month(day: date, offset: int) -> date:
    index = day.year * 12 + day.month - 1 + offset
    try:
        return date(index // 12, index % 12 + 1, 1)
    except ValueError as exc:
        raise LedgerError("report_date_range") from exc


def period_bounds(preset: str, today: date) -> tuple[date, date]:
    if preset == "month":
        return today.replace(day=1), today.replace(day=monthrange(today.year, today.month)[1])
    if preset == "current_month":
        return today.replace(day=1), today
    if preset == "previous_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if preset == "current_year":
        return date(today.year, 1, 1), today
    raise LedgerError("report_date_range")


def currency_totals(
    ledger: Ledger,
    start: date,
    end: date,
    *,
    transactions: Iterable[Transaction] | None = None,
    postings: Callable[[Posting], bool] | None = None,
) -> tuple[CurrencyReport, ...]:
    options: dict[str, Any] = {}
    if transactions is not None:
        options["transactions"] = transactions
    if postings is not None:
        options["postings"] = postings
    totals = ledger.period_totals(start, end, **options)
    return tuple(
        CurrencyReport(
            currency,
            totals["income"].get(currency, ZERO),
            totals["expenses"].get(currency, ZERO),
        )
        for currency in sorted(set(totals["income"]) | set(totals["expenses"]))
    )


def category_posting_matches(
    posting: Posting,
    categories: set[str] | frozenset[str],
    currency: str,
    root: str,
    category: str | None,
) -> bool:
    return (
        (not currency or posting.currency == currency)
        and posting.account.startswith(root + ":")
        and (
            posting.account not in categories
            if category is None
            else posting.account in categories
            and (posting.account == category or posting.account.startswith(category + ":"))
        )
    )


def category_transactions(
    ledger: Ledger,
    start: date,
    end: date,
    currency: str,
    root: str,
    category: str | None,
) -> tuple[Transaction, ...]:
    """Return transactions contributing to a category subtotal or unassigned total."""
    if end < start:
        raise LedgerError("report_date_range")
    categories = {item.id for item in ledger.categories}
    return tuple(
        transaction
        for transaction in ledger.transactions
        if start <= transaction.date <= end
        and any(
            category_posting_matches(posting, categories, currency, root, category)
            for posting in transaction.postings
        )
    )


def period_report(
    ledger: Ledger,
    start: date,
    end: date,
    *,
    transactions: Iterable[Transaction] | None = None,
    postings: Callable[[Posting], bool] | None = None,
) -> PeriodReport:
    """Aggregate category postings once; never combine different currencies."""
    if end < start:
        raise LedgerError("report_date_range")

    categories = {category.id: category for category in ledger.categories}
    amounts: dict[str, dict[str, dict[str, Decimal]]] = {
        "Income": defaultdict(dict),
        "Expenses": defaultdict(dict),
    }
    unassigned: dict[str, dict[str, Decimal]] = {
        "Income": {},
        "Expenses": {},
    }
    totals: dict[str, dict[str, Decimal]] = {"Income": {}, "Expenses": {}}
    with localcontext() as context:
        context.prec = 50
        for transaction in ledger.transactions if transactions is None else transactions:
            if not start <= transaction.date <= end:
                continue
            for posting in transaction.postings:
                if postings is not None and not postings(posting):
                    continue
                root = (
                    "Income"
                    if posting.account.startswith("Income:")
                    else "Expenses"
                    if posting.account.startswith("Expenses:")
                    else None
                )
                if root is None:
                    continue
                value = -posting.amount if root == "Income" else posting.amount
                totals[root][posting.currency] = totals[root].get(posting.currency, ZERO) + value
                if posting.account in categories:
                    current = amounts[root][posting.account]
                    current[posting.currency] = current.get(posting.currency, ZERO) + value
                else:
                    unassigned[root][posting.currency] = (
                        unassigned[root].get(posting.currency, ZERO) + value
                    )

    def category_roots(root: str) -> tuple[CategoryReport, ...]:
        children: dict[str, set[str]] = defaultdict(set)
        direct: dict[str, dict[str, Decimal]] = {
            identifier: dict(values) for identifier, values in amounts[root].items()
        }
        identifiers = set(categories)
        identifiers.update(direct)
        for identifier in identifiers:
            if not identifier.startswith(root + ":"):
                continue
            parts = identifier.split(":")
            for length in range(2, len(parts) + 1):
                children[":".join(parts[: length - 1])].add(":".join(parts[:length]))

        def build(identifier: str) -> CategoryReport | None:
            descendants = tuple(
                item
                for child in sorted(children.get(identifier, ()))
                if (item := build(child)) is not None
            )
            own = direct.get(identifier, {})
            combined = dict(own)
            with localcontext() as context:
                context.prec = 50
                for child in descendants:
                    for currency, value in child.amounts:
                        combined[currency] = combined.get(currency, ZERO) + value
            if not combined and not descendants:
                return None
            category = categories.get(identifier)
            return CategoryReport(
                identifier,
                category.name if category else identifier.rsplit(":", 1)[-1],
                tuple(sorted(combined.items())),
                descendants,
                category.active if category else True,
                category.closed if category else None,
            )

        top_level = sorted(
            identifier
            for identifier in identifiers
            if identifier.startswith(root + ":") and ":" not in identifier[len(root) + 1 :]
        )
        return tuple(item for identifier in top_level if (item := build(identifier)) is not None)

    return PeriodReport(
        tuple(
            CurrencyReport(
                currency,
                totals["Income"].get(currency, ZERO),
                totals["Expenses"].get(currency, ZERO),
            )
            for currency in sorted(set(totals["Income"]) | set(totals["Expenses"]))
        ),
        category_roots("Income"),
        category_roots("Expenses"),
        tuple(sorted(unassigned["Income"].items())),
        tuple(sorted(unassigned["Expenses"].items())),
    )
