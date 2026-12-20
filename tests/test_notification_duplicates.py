from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app.domain.ledger import Account, Category, Ledger, Posting, Transaction
from app.domain.notification_duplicates import notification_duplicates
from app.infrastructure.beancount_journal import JournalCodec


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
            Account("Assets:Bank:Primary", "Primary UAH", ("UAH",), date(2020, 1, 1)),
            Account("Assets:Bank:Other", "Other UAH", ("UAH",), date(2020, 1, 1)),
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


def test_duplicates_look_at_each_currency_of_a_multi_currency_account() -> None:
    ledger = Ledger(
        accounts=(Account("Assets:Wallet", "Wallet", ("UAH", "USD"), date(2020, 1, 1)),),
        transactions=(
            _transaction(
                "uah", account="Assets:Wallet", timestamp="2026-11-28T12:00:00", has_time=True
            ),
        ),
    )
    draft = {
        "date": "2026-11-28",
        "amount": "299.00",
        "account": "Assets:Wallet",
        "time": "12:00",
    }

    assert [
        m.transaction.id for m in notification_duplicates(ledger, {**draft, "currency": "UAH"})
    ] == ["uah"]
    assert notification_duplicates(ledger, {**draft, "currency": "USD"}) == ()


_DAY = date(2026, 3, 10)
_LEDGER_ACCOUNTS = (
    Account("Assets:Cash", "Cash", ("EUR",), date(2020, 1, 1)),
    Account("Assets:Savings", "Savings", ("EUR",), date(2020, 1, 1)),
    Account("Assets:Travel", "Travel", ("USD",), date(2020, 1, 1)),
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
    assert matches[1].time_matches is False and matches[1].time_difference_minutes == 24 * 60


def test_time_gap_is_measured_across_midnight() -> None:
    ledger = Ledger(
        accounts=_LEDGER_ACCOUNTS,
        transactions=(
            _purchase("morning-before", days=-1, clock="08:00"),
            _purchase("just-before-midnight", days=-1, clock="23:58"),
            _entry(
                "unrelated-same-day",
                Posting("Assets:Savings", Decimal("-5"), "EUR"),
                Posting("Expenses:Food", Decimal("5"), "EUR"),
                clock="18:00",
            ),
        ),
    )

    matches = notification_duplicates(ledger, _draft("5", account="Assets:Cash", time="00:03"))

    # Same-day entries still come first; among the others the closer time leads.
    assert [(match.transaction.id, match.time_difference_minutes) for match in matches] == [
        ("unrelated-same-day", 18 * 60 - 3),
        ("just-before-midnight", 5),
        ("morning-before", 16 * 60 + 3),
    ]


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
        # Sent before the fee taken from the same account.
        (_SAME_CURRENCY, "100", "EUR", "Assets:Cash"),
        (_SAME_CURRENCY, "100", "EUR", "Assets:Savings"),
        (_EXCHANGE, "90", "EUR", "Assets:Cash"),
        # Debited with the fee, as an exchange is entered.
        (_EXCHANGE, "92", "EUR", "Assets:Cash"),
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


@pytest.mark.parametrize(("amount", "currency"), [("90", "USD"), ("2", "EUR"), ("102", "USD")])
def test_fees_alone_and_crossed_currencies_do_not_match(amount: str, currency: str) -> None:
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


def test_entry_split_across_categories_matches_its_total() -> None:
    split = _entry(
        "split",
        Posting("Expenses:Food", Decimal("3"), "EUR"),
        Posting("Expenses:Home", Decimal("2"), "EUR"),
        Posting("Assets:Cash", Decimal("-5"), "EUR"),
        kind="expense",
    )

    assert _matched_ids((split,), _draft("5")) == ["split"]
    assert _matched_ids((split,), _draft("3")) == []


@pytest.mark.parametrize("lines", [1, 2])
def test_a_refund_is_never_matched(lines: int) -> None:
    refund = _entry(
        "refund",
        Posting("Assets:Cash", Decimal("5"), "EUR"),
        *(
            (Posting("Expenses:Food", Decimal("-5"), "EUR"),)
            if lines == 1
            else (
                Posting("Expenses:Food", Decimal("-3"), "EUR"),
                Posting("Expenses:Home", Decimal("-2"), "EUR"),
            )
        ),
        kind="reimbursement",
    )

    assert _matched_ids((refund,), _draft("5")) == []
    assert _matched_ids((refund,), _draft("5", kind="income")) == []


@pytest.mark.parametrize(
    "draft",
    [None, {}, {"date": _DAY.isoformat()}, {"date": _DAY.isoformat(), "currency": "EUR"}],
)
def test_no_suggested_transaction_gives_no_matches(draft: dict[str, object] | None) -> None:
    ledger = Ledger(accounts=_LEDGER_ACCOUNTS, transactions=(_purchase("same-day", days=0),))

    assert notification_duplicates(ledger, draft) == ()


_TOP_UP = _entry(
    "top-up",
    Posting("Assets:Savings", Decimal("-5"), "EUR"),
    Posting("Assets:Cash", Decimal("5"), "EUR"),
    kind="transfer",
)
_REFUND = _entry(
    "refund",
    Posting("Assets:Cash", Decimal("5"), "EUR"),
    Posting("Income:Refunds", Decimal("-5"), "EUR"),
    kind="income",
)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        # The top-up left Savings; it never counts as money leaving Cash.
        ("expense", [("same-day", "Assets:Cash", True), ("top-up", "Assets:Savings", False)]),
        ("income", [("refund", "Assets:Cash", True), ("top-up", "Assets:Cash", True)]),
        # A suggestion of unknown kind is compared in either direction.
        (
            "",
            [
                ("refund", "Assets:Cash", True),
                ("same-day", "Assets:Cash", True),
                ("top-up", "Assets:Cash", True),
            ],
        ),
    ],
)
def test_money_leaving_and_arriving_match_only_each_other(
    kind: str, expected: list[tuple[str, str, bool]]
) -> None:
    ledger = Ledger(
        accounts=_LEDGER_ACCOUNTS,
        transactions=(_TOP_UP, _REFUND, _purchase("same-day", days=0)),
    )
    draft = _draft("5", account="Assets:Cash", **({"kind": kind} if kind else {}))

    matches = notification_duplicates(ledger, draft)

    assert (
        sorted((match.transaction.id, match.account, match.account_matches) for match in matches)
        == expected
    )


def _imported(values: dict[str, str]) -> Ledger:
    """A journal holding a transfer made by the app from a suggestion with these values."""
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=_LEDGER_ACCOUNTS, categories=(Category("Expenses:Fees", "Fees", opened),)
    )
    received = values.get("destination_amount")
    transfer = ledger.transfer(
        "Assets:Cash",
        values["destination"],
        Decimal(values["amount"]),
        Decimal(values["fee"]),
        "Expenses:Fees",
        values.get("fee_mode", "added"),
        _DAY,
        datetime(2026, 3, 10, 9, 0),
        "imported",
        today=_DAY,
        destination_amount=Decimal(received) if received is not None else None,
        fee_currency=values.get("fee_currency"),
    )
    # Saving writes the time, so the entry read back has one.
    return replace(ledger, transactions=(replace(transfer, has_time=True),))


@pytest.mark.parametrize(
    "values",
    [
        {"destination": "Assets:Savings", "amount": "100", "fee": "1", "fee_mode": "added"},
        {"destination": "Assets:Savings", "amount": "100", "fee": "1", "fee_mode": "deducted"},
        {
            "destination": "Assets:Travel",
            "amount": "92",
            "fee": "2",
            "fee_currency": "EUR",
            "destination_amount": "100",
        },
        {
            "destination": "Assets:Travel",
            "amount": "90",
            "fee": "1",
            "fee_currency": "USD",
            "destination_amount": "99",
        },
    ],
    ids=["fee-added", "fee-deducted", "exchange-fee-sent", "exchange-fee-received"],
)
def test_the_same_transfer_suggested_again_matches_its_import(values: dict[str, str]) -> None:
    draft = {
        **_draft(values["amount"], account="Assets:Cash", kind="transfer", time="09:00"),
        **{key: value for key, value in values.items() if key != "amount"},
    }

    (match,) = notification_duplicates(_imported(values), draft)

    assert match.account == "Assets:Cash" and match.account_matches is True
    assert match.time_matches is True


def test_a_transfer_suggestion_finds_the_receipt_entered_from_the_other_bank() -> None:
    receipt = _entry(
        "receipt",
        Posting("Assets:Travel", Decimal("100"), "USD"),
        Posting("Income:Transfers", Decimal("-100"), "USD"),
        kind="income",
    )
    draft = _draft(
        "92",
        account="Assets:Cash",
        kind="transfer",
        destination="Assets:Travel",
        destination_amount="100.00",
    )

    (match,) = notification_duplicates(
        Ledger(accounts=_LEDGER_ACCOUNTS, transactions=(receipt,)), draft
    )

    assert (match.account, match.currency, match.account_matches) == (
        "Assets:Travel",
        "USD",
        True,
    )


def test_transfers_read_from_a_journal_match_on_either_side() -> None:
    ledger = JournalCodec(today=lambda: _DAY).parse(
        "2020-01-01 open Assets:Cash EUR\n"
        "2020-01-01 open Assets:Savings EUR\n"
        "2020-01-01 open Assets:Travel USD\n"
        "\n"
        '2026-03-09 * "Top up"\n'
        '  time: "23:58"\n'
        "  Assets:Savings  -5 EUR\n"
        "  Assets:Cash  5 EUR\n"
        "\n"
        '2026-03-10 * "Buy dollars"\n'
        "  Assets:Cash  -90 EUR @@ 100 USD\n"
        "  Assets:Travel  100 USD\n"
    )

    arrived = notification_duplicates(
        ledger, _draft("5", account="Assets:Cash", kind="income", time="00:03")
    )
    exchanged = notification_duplicates(ledger, _draft("100", "USD", account="Assets:Travel"))

    assert [(match.days_apart, match.time_difference_minutes) for match in arrived] == [(-1, 5)]
    assert [match.transfer_accounts for match in exchanged] == [("Assets:Cash", "Assets:Travel")]


def test_a_padding_is_never_offered_as_a_match() -> None:
    padding = _entry(
        "pad-line-3-EUR",
        Posting("Assets:Cash", Decimal("5"), "EUR"),
        Posting("Equity:Opening-Balances", Decimal("-5"), "EUR"),
        kind="padding",
    )

    assert _matched_ids((padding,), _draft("5")) == []
    assert _matched_ids((padding, _purchase("real", days=0)), _draft("5")) == ["real"]
