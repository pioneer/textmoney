from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.domain.ledger import (
    EPOCH,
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
    money,
)


@pytest.mark.parametrize(
    "value",
    ["", "-1", "NaN", "Infinity", "1e2", "1,20", ".5", "1.001", "1000000000000", "0.123", "+1"],
)
def test_money_rejects_unsafe_or_ambiguous_input(value: str) -> None:
    with pytest.raises(LedgerError):
        money(value)


def test_money_exact_and_identifiers_explicit() -> None:
    assert money(" 0.10 ") + money("0.20") == Decimal("0.30")
    assert account_path("Bank:Daily", "Assets") == "Assets:Bank:Daily"
    assert account_path("Expenses:Food:Groceries", "Expenses") == "Expenses:Food:Groceries"
    assert currency_code("uah") == "UAH"
    assert display_name(" Готівка ") == "Готівка"
    for invalid in ("cash", "../Cash", "Cash\n", "Cash:lower", 'Cash"'):
        with pytest.raises(LedgerError):
            account_path(invalid if invalid != "Cash\n" else "Ca\nsh", "Assets")
    with pytest.raises(LedgerError):
        currency_code("US")
    with pytest.raises(LedgerError):
        display_name("private\npayload")


def funded_ledger() -> Ledger:
    opening = Transaction(
        "opening",
        EPOCH,
        "2026-01-01T00:00:00+00:00",
        "",
        "Opening",
        (
            Posting("Assets:Cash", Decimal("10"), "UAH"),
            Posting(EQUITY, Decimal("-10"), "UAH"),
        ),
        "opening",
    )
    return Ledger(
        (Account("Assets:Cash", "Cash", "UAH", EPOCH),),
        (Category("Expenses:Food", "Food", EPOCH),),
        (opening,),
        EPOCH,
    )


def test_expense_balances_and_negative_balance_warning() -> None:
    ledger = funded_ledger()
    expense = ledger.expense(
        "Assets:Cash",
        "Expenses:Food",
        Decimal("10"),
        "Shop",
        date.today(),
        datetime.now(UTC),
        "expense",
    )
    updated = Ledger(ledger.accounts, ledger.categories, (*ledger.transactions, expense), EPOCH)
    assert updated.balances() == {"Assets:Cash": Decimal("0")}
    overdraft = updated.expense(
        "Assets:Cash",
        "Expenses:Food",
        Decimal(".01"),
        "Shop",
        date.today(),
        datetime.now(UTC),
        "another",
    )
    assert replace(updated, transactions=(*updated.transactions, overdraft)).balance_warnings() == {
        "Assets:Cash"
    }
    with pytest.raises(LedgerError, match="explicitly"):
        ledger.expense(
            "Assets:Unknown",
            "Expenses:Food",
            Decimal("1"),
            "Shop",
            date.today(),
            datetime.now(UTC),
            "unknown",
        )


def test_backdated_expense_checks_full_chronological_balance() -> None:
    ledger = funded_ledger()
    later = Transaction(
        "later",
        date(2026, 1, 5),
        "2026-01-05T12:00:00+00:00",
        "",
        "",
        (
            Posting("Expenses:Food", Decimal("8"), "UAH"),
            Posting("Assets:Cash", Decimal("-8"), "UAH"),
        ),
        "expense",
    )
    ledger = Ledger(ledger.accounts, ledger.categories, (*ledger.transactions, later), EPOCH)
    backdated = ledger.expense(
        "Assets:Cash",
        "Expenses:Food",
        Decimal("3"),
        "Shop",
        date(2026, 1, 2),
        datetime.now(UTC),
        "backdated",
    )
    assert replace(ledger, transactions=(*ledger.transactions, backdated)).balance_warnings() == {
        "Assets:Cash"
    }


@pytest.mark.parametrize("amount", ["0", "-1", "NaN", "Infinity", "0.001"])
def test_expense_invalid_amounts_never_change_ledger(amount: str) -> None:
    ledger = funded_ledger()
    with pytest.raises(LedgerError):
        ledger.expense(
            "Assets:Cash",
            "Expenses:Food",
            Decimal(amount),
            "Shop",
            date.today(),
            datetime.now(UTC),
            "bad",
        )
    assert ledger.balances()["Assets:Cash"] == Decimal("10")


def test_same_day_order_uses_local_wall_time_without_offset_conversion() -> None:
    funding = Transaction(
        "fund",
        EPOCH,
        "2026-01-01T10:00:00+03:00",
        "",
        "",
        (
            Posting("Assets:Cash", Decimal("10"), "UAH"),
            Posting(EQUITY, Decimal("-10"), "UAH"),
        ),
        "opening",
    )
    spending = Transaction(
        "spend",
        EPOCH,
        "2026-01-01T08:00:00+00:00",
        "",
        "",
        (
            Posting("Assets:Cash", Decimal("-10"), "UAH"),
            Posting("Expenses:Food", Decimal("10"), "UAH"),
        ),
        "expense",
    )
    original = funded_ledger()
    ledger = Ledger(original.accounts, original.categories, (spending, funding), EPOCH)
    assert ledger.balances()["Assets:Cash"] == Decimal("0")
    assert ledger.balance_warnings() == {"Assets:Cash"}


def test_same_day_equal_times_keep_source_order_not_identifier_order() -> None:
    original = funded_ledger()
    funding = replace(original.transactions[0], id="a-funding", timestamp="1970-01-01T00:00:00")
    spending = Transaction(
        "z-spending",
        EPOCH,
        funding.timestamp,
        "",
        "",
        (
            Posting("Assets:Cash", Decimal("-10"), "UAH"),
            Posting("Expenses:Food", Decimal("10"), "UAH"),
        ),
        "expense",
    )
    ledger = replace(original, transactions=(spending, funding))
    assert ledger.balance_warnings() == {"Assets:Cash"}
    assert not replace(ledger, transactions=(funding, spending)).balance_warnings()


CLOSING = date(2026, 3, 1)


def closing_ledger() -> Ledger:
    ledger = funded_ledger()
    return replace(
        ledger,
        accounts=(
            *(replace(a, closed=CLOSING) for a in ledger.accounts),
            Account("Assets:Other", "Other", "UAH", EPOCH),
        ),
        categories=(
            *(replace(c, closed=CLOSING) for c in ledger.categories),
            Category("Expenses:Open", "Open", EPOCH),
            Category("Income:Pay", "Pay", EPOCH, closed=CLOSING),
        ),
    )


def check(ledger: Ledger, transaction: Transaction) -> None:
    replace(ledger, transactions=(*ledger.transactions, transaction)).balances(
        today=date(2026, 6, 1)
    )


def test_the_closing_day_is_open_and_the_next_day_is_not() -> None:
    ledger = closing_ledger()
    now = datetime(2026, 3, 1, 12, tzinfo=UTC)
    today = date(2026, 6, 1)

    on_the_day = ledger.expense(
        "Assets:Cash", "Expenses:Food", Decimal("1"), "Shop", CLOSING, now, "a", today=today
    )
    check(ledger, on_the_day)

    after = replace(on_the_day, id="b", date=date(2026, 3, 2))
    with pytest.raises(LedgerError, match="after its account/category was closed"):
        check(ledger, after)


def test_nothing_changes_for_an_item_that_was_never_closed() -> None:
    ledger = funded_ledger()
    expense = ledger.expense(
        "Assets:Cash",
        "Expenses:Food",
        Decimal("1"),
        "Shop",
        date(2030, 1, 1),
        datetime(2030, 1, 1, tzinfo=UTC),
        "a",
        today=date(2030, 1, 1),
    )

    replace(ledger, transactions=(*ledger.transactions, expense)).balances(today=date(2030, 1, 1))


def test_usable_and_closed_by() -> None:
    ledger = closing_ledger()
    account = ledger.accounts[0]

    assert not account.closed_by(CLOSING) and account.closed_by(date(2026, 3, 2))
    assert account.usable(CLOSING) and not account.usable(date(2026, 3, 2))
    assert not replace(account, active=False).usable(CLOSING)
    assert ledger.accounts[1].usable(date(2099, 1, 1))
    assert ledger.category_usable("Expenses:Food", CLOSING)
    assert not ledger.category_usable("Expenses:Food", date(2026, 3, 2))
    assert not ledger.category_usable("Expenses:Missing", CLOSING)


def test_a_closed_parent_does_not_close_its_child() -> None:
    ledger = replace(
        funded_ledger(),
        categories=(
            Category("Expenses:Food", "Food", EPOCH, closed=CLOSING),
            Category("Expenses:Food:Lunch", "Lunch", EPOCH),
        ),
    )
    later = date(2026, 4, 1)

    assert not ledger.category_usable("Expenses:Food", later)
    assert ledger.category_usable("Expenses:Food:Lunch", later)
    # An inactive parent still hides its children: closing is separate from Active.
    hidden = replace(
        ledger, categories=(Category("Expenses:Food", "Food", EPOCH, False), *ledger.categories[1:])
    )
    assert not hidden.category_usable("Expenses:Food:Lunch", later)


@pytest.mark.parametrize("closed", ["Assets:Cash", "Expenses:Food", "Assets:Other", "Income:Pay"])
def test_each_builder_refuses_a_date_after_a_closing(closed: str) -> None:
    base = replace(
        funded_ledger(),
        accounts=(
            Account("Assets:Cash", "Cash", "UAH", EPOCH),
            Account("Assets:Other", "Other", "UAH", EPOCH),
        ),
        categories=(
            Category("Expenses:Food", "Food", EPOCH),
            Category("Income:Pay", "Pay", EPOCH),
        ),
    )
    ledger = replace(
        base,
        accounts=tuple(replace(a, closed=CLOSING) if a.id == closed else a for a in base.accounts),
        categories=tuple(
            replace(c, closed=CLOSING) if c.id == closed else c for c in base.categories
        ),
    )
    now = datetime(2026, 4, 1, 12, tzinfo=UTC)
    day = date(2026, 4, 1)
    built = [
        lambda: ledger.expense(
            "Assets:Cash", "Expenses:Food", Decimal("1"), "S", day, now, "1", today=day
        ),
        lambda: ledger.incoming(
            "Assets:Cash", "Income:Pay", Decimal("1"), "S", day, now, "2", "income", today=day
        ),
        lambda: ledger.transfer(
            "Assets:Cash",
            "Assets:Other",
            Decimal("1"),
            Decimal("0"),
            "Expenses:Food",
            "added",
            day,
            now,
            "3",
            today=day,
        ),
    ]
    touched = {
        "Assets:Cash": (0, 1, 2),
        "Expenses:Food": (0,),
        "Assets:Other": (2,),
        "Income:Pay": (1,),
    }[closed]
    for index in touched:
        with pytest.raises(LedgerError) as raised:
            check(ledger, built[index]())
        assert "closed" in str(raised.value)
    for index in set(range(3)) - set(touched):
        check(ledger, built[index]())


def test_a_fee_category_closed_before_the_date_is_refused() -> None:
    ledger = replace(
        funded_ledger(),
        accounts=(
            Account("Assets:Cash", "Cash", "UAH", EPOCH),
            Account("Assets:Other", "Other", "UAH", EPOCH),
        ),
        categories=(Category("Expenses:Fees", "Fees", EPOCH, closed=CLOSING),),
    )
    now = datetime(2026, 4, 1, 12, tzinfo=UTC)
    day = date(2026, 4, 1)

    with pytest.raises(LedgerError, match="closed"):
        ledger.transfer(
            "Assets:Cash",
            "Assets:Other",
            Decimal("2"),
            Decimal("1"),
            "Expenses:Fees",
            "added",
            day,
            now,
            "x",
            today=day,
        )
