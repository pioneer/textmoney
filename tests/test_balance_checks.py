"""Balance checks as plain domain rules. Synthetic data only."""

from datetime import date
from decimal import Decimal

import pytest

from app.domain.balance_checks import (
    BalanceCheck,
    RunningBalance,
    account_checks,
    balance_before,
    caption_check,
    failing_keys,
    on_day,
    passes,
    shown_difference,
    tolerance,
    written_amount,
)
from app.domain.ledger import Ledger, LedgerError, Posting, Transaction

D = Decimal


def move(day: date, *postings: Posting, identifier: str = "") -> Transaction:
    return Transaction(
        identifier or f"t-{day}-{len(postings)}",
        day,
        f"{day}T00:00:00",
        "",
        "",
        postings,
        "external",
    )


def ledger(*transactions: Transaction, checks: tuple[BalanceCheck, ...] = ()) -> Ledger:
    return Ledger(transactions=transactions, balance_checks=checks)


def check(
    line: int,
    day: date,
    amount: str = "0",
    *,
    account: str = "Assets:Wallet",
    calculated: str | None = None,
    tolerance: str | None = None,
) -> BalanceCheck:
    return BalanceCheck(
        f"balance-line-{line}",
        account,
        day,
        D(amount),
        "EUR",
        None if tolerance is None else D(tolerance),
        None if calculated is None else D(calculated),
        None if calculated is None else D(calculated) - D(amount),
    )


HISTORY = ledger(
    move(
        date(2026, 1, 2),
        Posting("Assets:Wallet", D("100.00"), "EUR"),
        Posting("Equity:Opening-Balances", D("-100.00"), "EUR"),
    ),
    move(
        date(2026, 1, 5),
        Posting("Assets:Wallet:Coins", D("5.50"), "EUR"),
        Posting("Assets:Wallet", D("-20.00"), "EUR"),
        Posting("Expenses:Food", D("14.50"), "EUR"),
    ),
    move(
        date(2026, 1, 5),
        Posting("Assets:Wallet", D("10"), "USD"),
        Posting("Income:Pay", D("-10"), "USD"),
    ),
    move(
        date(2026, 1, 9),
        Posting("Assets:Walletx", D("1000"), "EUR"),
        Posting("Income:Pay", D("-1000"), "EUR"),
    ),
)


def test_balance_before_excludes_the_day_itself() -> None:
    wallet = "Assets:Wallet"
    assert balance_before(HISTORY, wallet, "EUR", date(2026, 1, 2)) == 0
    assert balance_before(HISTORY, wallet, "EUR", date(2026, 1, 3)) == D("100.00")
    assert balance_before(HISTORY, wallet, "EUR", date(2026, 1, 5)) == D("100.00")
    assert balance_before(HISTORY, wallet, "EUR", date(2026, 1, 6)) == D("85.50")


def test_balance_before_counts_sub_accounts_not_look_alikes_or_other_currencies() -> None:
    assert balance_before(HISTORY, "Assets:Wallet", "EUR", date(2027, 1, 1)) == D("85.50")
    assert balance_before(HISTORY, "Assets:Wallet:Coins", "EUR", date(2027, 1, 1)) == D("5.50")
    assert balance_before(HISTORY, "Assets:Wallet", "USD", date(2027, 1, 1)) == D("10")
    assert balance_before(HISTORY, "Assets:Walletx", "EUR", date(2027, 1, 1)) == D("1000")


def test_balance_before_counts_a_priced_posting_by_its_units() -> None:
    priced = Posting("Assets:Wallet", D("-10"), "USD", total_price=D("9"), price_currency="EUR")
    other = ledger(move(date(2026, 1, 1), priced, Posting("Assets:Euro", D("9"), "EUR")))
    assert balance_before(other, "Assets:Wallet", "USD", date(2026, 2, 1)) == D("-10")
    assert balance_before(other, "Assets:Wallet", "EUR", date(2026, 2, 1)) == 0


def test_balance_before_sums_without_rounding_to_the_context() -> None:
    big = D("1" + "0" * 30)
    precise = D("1" + "0" * 30 + ".01")
    other = ledger(
        move(date(2026, 1, 1), Posting("Assets:Wallet", precise, "EUR")),
        move(date(2026, 1, 2), Posting("Assets:Wallet", -big, "EUR")),
    )
    assert balance_before(other, "Assets:Wallet", "EUR", date(2026, 2, 1)) == D("0.01")


def test_running_balance_agrees_with_balance_before_for_every_day() -> None:
    running = RunningBalance(HISTORY, "Assets:Wallet", "EUR")
    day = date(2025, 12, 28)
    while day < date(2026, 1, 20):
        assert running.before(day) == balance_before(HISTORY, "Assets:Wallet", "EUR", day)
        day = date.fromordinal(day.toordinal() + 1)
    assert RunningBalance(Ledger(), "Assets:Wallet", "EUR").before(date(2026, 1, 1)) == 0


@pytest.mark.parametrize(
    ("amount", "written", "calculated", "expected"),
    [
        ("88.10", None, "88.09", True),
        ("88.10", None, "88.11", True),
        ("88.10", None, "88.08", False),
        ("88", None, "88.10", False),
        ("88", None, "88", True),
        ("88.10", "0.10", "88.20", True),
        ("88.10", "0.10", "88.21", False),
        ("88.10", "-0.10", "88.20", True),
        ("88.10", "0", "88.09", False),
    ],
)
def test_tolerance_follows_beancount(
    amount: str, written: str | None, calculated: str, expected: bool
) -> None:
    given = None if written is None else D(written)
    assert passes(D(amount), given, D(calculated)) is expected


def test_tolerance_is_one_unit_of_the_last_written_decimal_place() -> None:
    assert tolerance(D("1.250"), None) == D("0.001")
    assert tolerance(D("5"), None) == 0
    assert tolerance(D("5"), D("0.5")) == D("0.5")


@pytest.mark.parametrize(
    ("text", "liability", "places", "expected"),
    [
        ("187.6", False, 2, "187.60"),
        ("187", False, 2, "187.00"),
        ("187.60", False, 2, "187.60"),
        ("-12.5", False, 2, "-12.50"),
        ("520", True, 2, "-520.00"),
        ("-30", True, 2, "30.00"),
        ("12.5", False, 0, "12.5"),
        ("12", False, 0, "12"),
        ("12", False, 3, "12.00"),
        ("0", True, 2, "0.00"),
        ("-0", False, 2, "0.00"),
        (" 5.5 ", False, 2, "5.50"),
        ("999999999999.99", False, 2, "999999999999.99"),
    ],
)
def test_written_amount(text: str, liability: bool, places: int, expected: str) -> None:
    value = written_amount(text, liability=liability, places=places)
    assert str(value) == expected


@pytest.mark.parametrize(
    "text",
    ["", "-", "abc", "1.234", "1,5", "--1", "+1", "1e3", "1000000000000", "1.", ".5", "- 1"],
)
def test_written_amount_refuses_what_money_refuses(text: str) -> None:
    with pytest.raises(LedgerError, match="balance_check_amount"):
        written_amount(text, liability=False, places=2)


def test_shown_difference_is_actual_minus_calculated_in_the_terms_of_the_field() -> None:
    assert shown_difference(D("100"), D("90"), liability=False) == D("10")
    assert shown_difference(D("-100"), D("-90"), liability=False) == D("-10")
    # Debt: the journal holds -520 for a debt of 520; the user says it is 500.
    assert shown_difference(D("-500"), D("-520"), liability=True) == D("-20")
    assert shown_difference(D("-520"), D("-500"), liability=True) == D("20")


def test_a_failed_check_shows_its_difference_in_the_terms_of_its_account() -> None:
    asset = check(3, date(2026, 2, 1), "100", calculated="90")
    debt = check(4, date(2026, 2, 1), "-500", account="Liabilities:Card", calculated="-520")
    assert asset.shown_difference == D("10")
    assert debt.shown_difference == D("-20")
    assert check(5, date(2026, 2, 1), "1").shown_difference is None
    assert not check(5, date(2026, 2, 1), "1").failed
    assert asset.failed
    assert asset.end_of == date(2026, 1, 31)
    assert asset.line == 3


def test_account_checks_are_newest_first_and_exact() -> None:
    items = (
        check(7, date(2026, 3, 1)),
        check(3, date(2026, 5, 1)),
        check(9, date(2026, 3, 1)),
        check(4, date(2026, 6, 1), account="Assets:Wallet:Coins"),
        check(5, date(2026, 6, 1), account="Assets:Other"),
    )
    found = account_checks(ledger(checks=items), "Assets:Wallet")
    assert [item.id for item in found] == ["balance-line-3", "balance-line-9", "balance-line-7"]
    assert account_checks(ledger(checks=items), "Assets:None") == ()


def test_caption_prefers_the_latest_failing_check() -> None:
    newest = check(9, date(2026, 6, 1))
    older_failing = check(5, date(2026, 5, 1), "10", calculated="9")
    oldest_failing = check(2, date(2026, 4, 1), "10", calculated="9")
    assert caption_check((newest, older_failing, oldest_failing)) is older_failing
    assert caption_check((newest, check(1, date(2026, 1, 1)))) is newest
    assert caption_check(()) is None


def test_failing_keys_ignore_lines_and_passing_checks() -> None:
    first = check(2, date(2026, 4, 1), "10", calculated="9", tolerance="0.5")
    moved = check(20, date(2026, 4, 1), "10", calculated="8", tolerance="0.5")
    assert failing_keys(ledger(checks=(first, check(3, date(2026, 4, 2))))) == {first.key}
    assert failing_keys(ledger(checks=(moved,))) == {first.key}
    assert first.key != check(2, date(2026, 4, 1), "10", calculated="9").key


def test_on_day_matches_account_currency_and_written_day() -> None:
    one = check(2, date(2026, 4, 1))
    items = (
        one,
        check(3, date(2026, 4, 2)),
        check(4, date(2026, 4, 1), account="Assets:Other"),
    )
    assert on_day(ledger(checks=items), "Assets:Wallet", "EUR", date(2026, 4, 1)) == (one,)
    assert on_day(ledger(checks=items), "Assets:Wallet", "USD", date(2026, 4, 1)) == ()
