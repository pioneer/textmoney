from datetime import date
from decimal import Decimal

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
