from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.domain.ledger import Account, Ledger, Posting, Transaction
from app.domain.notification_duplicates import notification_duplicates


def _transaction(
    identifier: str,
    *,
    account: str,
    timestamp: str,
    has_time: bool,
) -> Transaction:
    return Transaction(
        identifier,
        date(2026, 11, 28),
        timestamp,
        "YouTube",
        "Subscription",
        (
            Posting(account, Decimal("-299"), "UAH"),
            Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
        ),
        "expense",
        has_time=has_time,
    )


def test_duplicates_require_date_amount_currency_and_rank_account_and_time() -> None:
    ledger = Ledger(
        accounts=(
            Account("Assets:Bank:Primary", "Primary UAH", "UAH", date(2020, 1, 1)),
            Account("Assets:Bank:Other", "Other UAH", "UAH", date(2020, 1, 1)),
        ),
        transactions=(
            _transaction(
                "other-account",
                account="Assets:Bank:Other",
                timestamp="2026-11-28T23:52:00",
                has_time=True,
            ),
            _transaction(
                "without-time",
                account="Assets:Bank:Primary",
                timestamp="2026-11-28T00:00:00",
                has_time=False,
            ),
            _transaction(
                "exact",
                account="Assets:Bank:Primary",
                timestamp="2026-11-28T23:52:00",
                has_time=True,
            ),
        ),
    )

    matches = notification_duplicates(
        ledger,
        {
            "date": "2026-11-28",
            "amount": "299.00",
            "currency": "UAH",
            "account": "Assets:Bank:Primary",
            "time": "23:52",
        },
    )

    assert [match.transaction.id for match in matches] == [
        "exact",
        "without-time",
        "other-account",
    ]
    assert matches[0].account_matches and matches[0].time_matches
    assert matches[1].transaction_time is None and matches[1].time_difference_minutes is None


_DAY = date(2026, 3, 10)
_LEDGER_ACCOUNTS = (
    Account("Assets:Cash", "Cash", "EUR", date(2020, 1, 1)),
    Account("Assets:Savings", "Savings", "EUR", date(2020, 1, 1)),
    Account("Assets:Travel", "Travel", "USD", date(2020, 1, 1)),
)


def _draft(amount: str, currency: str = "EUR", **extra: str) -> dict[str, object]:
    return {"date": _DAY.isoformat(), "amount": amount, "currency": currency, **extra}


def _entry(
    identifier: str, *postings: Posting, kind: str = "expense", days: int = 0, clock: str = ""
) -> Transaction:
    occurred = _DAY + timedelta(days=days)
    return Transaction(
        identifier,
        occurred,
        f"{occurred.isoformat()}T{clock or '00:00'}:00",
        "",
        "",
        postings,
        kind,
        has_time=bool(clock),
    )


def _purchase(identifier: str, *, days: int, clock: str = "") -> Transaction:
    return _entry(
        identifier,
        Posting("Assets:Cash", Decimal("-5"), "EUR"),
        Posting("Expenses:Food", Decimal("5"), "EUR"),
        days=days,
        clock=clock,
    )


def _matched_ids(transactions: tuple[Transaction, ...], draft: dict[str, object]) -> list[str]:
    ledger = Ledger(accounts=_LEDGER_ACCOUNTS, transactions=transactions)
    return [match.transaction.id for match in notification_duplicates(ledger, draft)]


def test_entries_within_a_day_match_with_same_day_first() -> None:
    ledger = Ledger(
        accounts=_LEDGER_ACCOUNTS,
        transactions=(
            _purchase("two-before", days=-2),
            _purchase("day-before", days=-1, clock="12:00"),
            _purchase("day-after", days=1),
            _purchase("same-day", days=0),
            _purchase("two-after", days=2),
        ),
    )

    # Matching account and time on another date do not outrank the same day.
    matches = notification_duplicates(ledger, _draft("5", account="Assets:Savings", time="12:00"))

    assert [(match.transaction.id, match.days_apart) for match in matches] == [
        ("same-day", 0),
        ("day-before", -1),
        ("day-after", 1),
    ]
    assert matches[1].time_matches is None and matches[1].time_difference_minutes is None


_SAME_CURRENCY = _entry(
    "transfer",
    Posting("Assets:Cash", Decimal("-101"), "EUR"),
    Posting("Assets:Savings", Decimal("100"), "EUR"),
    Posting("Expenses:Fees", Decimal("1"), "EUR"),
    kind="transfer",
    days=1,
)
_EXCHANGE = _entry(
    "exchange",
    Posting("Assets:Cash", Decimal("-90"), "EUR", Decimal("100"), "USD"),
    Posting("Assets:Travel", Decimal("100"), "USD"),
    Posting("Expenses:Fees", Decimal("2"), "EUR"),
    Posting("Assets:Cash", Decimal("-2"), "EUR"),
    kind="transfer",
)


@pytest.mark.parametrize(
    ("transaction", "amount", "currency", "side"),
    [
        (_SAME_CURRENCY, "101", "EUR", "Assets:Cash"),
        (_SAME_CURRENCY, "100", "EUR", "Assets:Savings"),
        (_EXCHANGE, "90", "EUR", "Assets:Cash"),
        (_EXCHANGE, "100", "USD", "Assets:Travel"),
    ],
)
def test_either_side_of_a_transfer_matches(
    transaction: Transaction, amount: str, currency: str, side: str
) -> None:
    ledger = Ledger(accounts=_LEDGER_ACCOUNTS, transactions=(transaction,))

    (match,) = notification_duplicates(ledger, _draft(amount, currency, account=side))

    assert (match.account, match.amount, match.currency) == (side, Decimal(amount), currency)
    assert match.account_matches is True
    assert match.transfer_accounts == (
        transaction.postings[0].account,
        transaction.postings[1].account,
    )


@pytest.mark.parametrize(("amount", "currency"), [("90", "USD"), ("92", "EUR"), ("2", "EUR")])
def test_transfer_totals_fees_and_crossed_currencies_do_not_match(
    amount: str, currency: str
) -> None:
    assert _matched_ids((_EXCHANGE,), _draft(amount, currency)) == []


@pytest.mark.parametrize("account", ["Assets:Cash", "Assets:Savings"])
def test_transfer_matching_on_both_sides_is_listed_once_for_the_suggested_account(
    account: str,
) -> None:
    transfer = _entry(
        "transfer",
        Posting("Assets:Cash", Decimal("-5"), "EUR"),
        Posting("Assets:Savings", Decimal("5"), "EUR"),
        kind="transfer",
    )
    ledger = Ledger(accounts=_LEDGER_ACCOUNTS, transactions=(transfer,))

    (match,) = notification_duplicates(ledger, _draft("5", account=account))

    assert match.account == account and match.account_matches is True


def test_entry_split_across_categories_does_not_match() -> None:
    split = _entry(
        "split",
        Posting("Assets:Cash", Decimal("-5"), "EUR"),
        Posting("Expenses:Food", Decimal("3"), "EUR"),
        Posting("Expenses:Home", Decimal("2"), "EUR"),
        kind="external",
    )

    assert _matched_ids((split,), _draft("5")) == []


@pytest.mark.parametrize(
    "draft",
    [None, {}, {"date": _DAY.isoformat()}, {"date": _DAY.isoformat(), "currency": "EUR"}],
)
def test_no_suggested_transaction_gives_no_matches(draft: dict[str, object] | None) -> None:
    ledger = Ledger(accounts=_LEDGER_ACCOUNTS, transactions=(_purchase("same-day", days=0),))

    assert notification_duplicates(ledger, draft) == ()
