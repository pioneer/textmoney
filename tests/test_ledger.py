from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from journal_fixtures import flat_balances

from app.domain.ledger import (
    ADJUSTMENTS,
    AMOUNT_DIGITS_REASON,
    CURRENCY_NOT_ALLOWED,
    EPOCH,
    EQUITY,
    Account,
    Category,
    EquityAccount,
    ExpenseLine,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
    account_path,
    beyond_cents,
    currency_code,
    display_name,
    journal_currency,
    money,
    posting_currency,
)
from app.domain.reporting import period_report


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


@pytest.mark.parametrize(
    "code",
    ["VT", "BRK.B", "VANGUARD", "A", "/ABC", "/1A", "X1", "A..B", "A'B", "/ES.Z", "A" * 30],
)
def test_journal_currency_takes_the_codes_beancount_takes(code: str) -> None:
    assert journal_currency(code) == code


@pytest.mark.parametrize("code", ["AB-", "EUR.", "EUR_", "", " ", "1A", "/", "/1", "A B", "É", "€"])
def test_journal_currency_refuses_the_codes_beancount_refuses(code: str) -> None:
    with pytest.raises(LedgerError, match="Beancount currency code"):
        journal_currency(code)


def test_journal_currency_upper_cases_and_trims_and_currency_code_keeps_three_letters() -> None:
    assert journal_currency(" brk.b ") == "BRK.B"
    assert journal_currency("eur") == "EUR"
    assert currency_code("eur") == "EUR"
    with pytest.raises(LedgerError):
        currency_code("VT")


def test_a_builder_posts_in_any_code_beancount_takes() -> None:
    account = Account("Assets:Broker", "Broker", ("VT",), date(2026, 1, 1))

    assert posting_currency(account, "vt") == "VT"
    assert posting_currency(account, None) == "VT"
    with pytest.raises(LedgerError):
        posting_currency(account, "EUR.")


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
        (Account("Assets:Cash", "Cash", ("UAH",), EPOCH),),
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
    assert flat_balances(updated.balances()) == {"Assets:Cash": Decimal("0")}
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
    assert flat_balances(ledger.balances())["Assets:Cash"] == Decimal("10")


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
    assert flat_balances(ledger.balances())["Assets:Cash"] == Decimal("0")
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
            Account("Assets:Other", "Other", ("UAH",), EPOCH),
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
            Account("Assets:Cash", "Cash", ("UAH",), EPOCH),
            Account("Assets:Other", "Other", ("UAH",), EPOCH),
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
            Account("Assets:Cash", "Cash", ("UAH",), EPOCH),
            Account("Assets:Other", "Other", ("UAH",), EPOCH),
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


# Accounts that declare no currency or several, and categories limited to some.
NOW = datetime(2026, 4, 1, 12, tzinfo=UTC)
DAY = date(2026, 4, 1)


def multi_ledger(*transactions: Transaction) -> Ledger:
    return Ledger(
        (
            Account("Assets:Bank", "Bank", ("EUR", "USD"), EPOCH),
            Account("Assets:Wallet", "Wallet", (), EPOCH),
            Account("Assets:Spare", "Spare", (), EPOCH),
            Account("Assets:Card", "Card", ("EUR",), EPOCH),
        ),
        (
            Category("Expenses:Food", "Food", EPOCH, currencies=("EUR",)),
            Category("Expenses:Gift", "Gift", EPOCH),
            Category("Expenses:Both", "Both", EPOCH, currencies=("USD", "EUR")),
            Category("Income:Pay", "Pay", EPOCH),
        ),
        transactions,
        EPOCH,
        ("EUR",),
    )


def posted(identifier: str, *postings: Posting, kind: str = "expense") -> Transaction:
    return Transaction(identifier, DAY, "2026-04-01T12:00:00", "", "", tuple(postings), kind)


def test_an_account_takes_what_it_declares_and_anything_when_it_declares_nothing() -> None:
    bank, wallet, card = (
        multi_ledger().accounts[0],
        multi_ledger().accounts[1],
        multi_ledger().accounts[3],
    )

    assert bank.allows("USD") and not bank.allows("GBP")
    assert wallet.allows("GBP") and wallet.single_currency is None and bank.single_currency is None
    assert card.single_currency == "EUR" and not card.allows("USD")
    assert multi_ledger().categories[0].allows("EUR") and not multi_ledger().categories[0].allows(
        "USD"
    )
    assert multi_ledger().categories[1].allows("JPY")


def test_what_an_account_holds_is_declared_or_posted_in_order() -> None:
    ledger = multi_ledger(
        posted(
            "1",
            Posting("Assets:Wallet", Decimal("5"), "GBP"),
            Posting("Income:Pay", Decimal("-5"), "GBP"),
            kind="income",
        ),
        posted(
            "2",
            Posting("Assets:Wallet", Decimal("5"), "CHF"),
            Posting("Income:Pay", Decimal("-5"), "CHF"),
            kind="income",
        ),
        posted(
            "3",
            Posting("Assets:Wallet", Decimal("1"), "GBP"),
            Posting("Income:Pay", Decimal("-1"), "GBP"),
            kind="income",
        ),
    )

    assert ledger.account_currencies("Assets:Bank") == ("EUR", "USD")  # declared, even unused
    assert ledger.account_currencies("Assets:Wallet") == ("GBP", "CHF")
    assert ledger.account_currencies("Assets:Spare") == ()
    assert ledger.account_currencies("Assets:Missing") == ()


def test_known_currencies_start_with_the_operating_ones() -> None:
    ledger = replace(
        multi_ledger(
            posted(
                "1",
                Posting("Assets:Wallet", Decimal("5"), "GBP"),
                Posting("Income:Pay", Decimal("-5"), "GBP"),
                kind="income",
            )
        ),
        operating_currencies=("USD",),
    )

    assert ledger.known_currencies() == ("USD", "EUR", "GBP")


@pytest.mark.parametrize(
    ("account", "categories", "expected"),
    [
        ("Assets:Bank", (), ("EUR", "USD")),
        ("Assets:Bank", ("Expenses:Food",), ("EUR",)),
        ("Assets:Bank", ("Expenses:Both", "Expenses:Gift"), ("EUR", "USD")),
        ("Assets:Wallet", ("Expenses:Food",), ("EUR",)),
        ("Assets:Wallet", ("Expenses:Gift",), None),
        ("Assets:Wallet", (), None),
        ("Assets:Card", ("Expenses:Both",), ("EUR",)),
        ("Assets:Card", ("Expenses:Food", "Expenses:Both"), ("EUR",)),
    ],
)
def test_the_currency_choices_are_what_the_account_and_categories_all_take(
    account: str, categories: tuple[str, ...], expected: tuple[str, ...] | None
) -> None:
    choices = multi_ledger().currency_choices(account, categories)

    assert (choices if choices is None else tuple(sorted(choices))) == expected


def test_no_currency_suits_an_account_and_a_category_that_share_none() -> None:
    ledger = replace(
        multi_ledger(),
        categories=(Category("Expenses:Gbp", "Gbp", EPOCH, currencies=("GBP",)),),
    )

    assert ledger.currency_choices("Assets:Bank", ("Expenses:Gbp",)) == ()


def test_balances_are_kept_per_currency_and_seeded_with_zeros() -> None:
    ledger = multi_ledger(
        posted(
            "1",
            Posting("Assets:Bank", Decimal("10"), "EUR"),
            Posting("Income:Pay", Decimal("-10"), "EUR"),
            kind="income",
        ),
        posted(
            "2",
            Posting("Assets:Bank", Decimal("4"), "USD"),
            Posting("Income:Pay", Decimal("-4"), "USD"),
            kind="income",
        ),
        posted(
            "3",
            Posting("Assets:Wallet", Decimal("2"), "GBP"),
            Posting("Income:Pay", Decimal("-2"), "GBP"),
            kind="income",
        ),
    )

    balances = ledger.balances(today=DAY)

    assert balances["Assets:Bank"] == {"EUR": Decimal("10"), "USD": Decimal("4")}
    assert balances["Assets:Wallet"] == {"GBP": Decimal("2")}
    assert balances["Assets:Card"] == {"EUR": Decimal("0")}
    assert balances["Assets:Spare"] == {}


@pytest.mark.parametrize(
    "postings",
    [
        (
            Posting("Expenses:Food", Decimal("1"), "USD"),
            Posting("Assets:Bank", Decimal("-1"), "USD"),
        ),
        (
            Posting("Expenses:Gift", Decimal("1"), "GBP"),
            Posting("Assets:Bank", Decimal("-1"), "GBP"),
        ),
        (
            Posting("Expenses:Gift", Decimal("1"), "USD"),
            Posting("Assets:Card", Decimal("-1"), "USD"),
        ),
    ],
)
def test_a_posting_in_a_currency_the_account_or_category_does_not_take_is_refused(
    postings: tuple[Posting, ...],
) -> None:
    ledger = multi_ledger(posted("1", *postings))

    with pytest.raises(LedgerError, match="does not take this currency"):
        ledger.balances(today=DAY)


def test_negative_balances_are_warned_about_per_currency() -> None:
    ledger = multi_ledger(
        posted(
            "1",
            Posting("Assets:Bank", Decimal("10"), "EUR"),
            Posting("Income:Pay", Decimal("-10"), "EUR"),
            kind="income",
        ),
        posted(
            "2",
            Posting("Expenses:Gift", Decimal("3"), "USD"),
            Posting("Assets:Bank", Decimal("-3"), "USD"),
        ),
    )

    assert ledger.balance_warnings(today=DAY) == {"Assets:Bank"}


def test_builders_post_in_the_currency_asked_for_on_an_account_of_several() -> None:
    ledger = multi_ledger()

    expense = ledger.expense(
        "Assets:Bank", "Expenses:Both", Decimal("2"), "", DAY, NOW, "1", today=DAY, currency="usd"
    )
    income = ledger.incoming(
        "Assets:Wallet",
        "Income:Pay",
        Decimal("2"),
        "",
        DAY,
        NOW,
        "2",
        "income",
        today=DAY,
        currency="CHF",
    )
    refund = ledger.reimbursement_lines(
        "Assets:Bank",
        (ExpenseLine("Expenses:Both", Decimal("2")),),
        "",
        DAY,
        NOW,
        "3",
        today=DAY,
        currency="EUR",
    )

    assert {p.currency for p in expense.postings} == {"USD"}
    assert {p.currency for p in income.postings} == {"CHF"}
    assert {p.currency for p in refund.postings} == {"EUR"}


def test_builders_keep_the_only_currency_of_a_one_currency_account() -> None:
    expense = multi_ledger().expense(
        "Assets:Card", "Expenses:Food", Decimal("2"), "", DAY, NOW, "1", today=DAY
    )

    assert {p.currency for p in expense.postings} == {"EUR"}


@pytest.mark.parametrize("account", ["Assets:Bank", "Assets:Wallet", "Assets:Spare"])
def test_builders_need_a_currency_on_an_account_that_has_not_exactly_one(account: str) -> None:
    ledger = multi_ledger()

    with pytest.raises(LedgerError, match="form_currency_required"):
        ledger.expense(account, "Expenses:Gift", Decimal("2"), "", DAY, NOW, "1", today=DAY)
    with pytest.raises(LedgerError, match="form_currency_required"):
        ledger.incoming(account, "Income:Pay", Decimal("2"), "", DAY, NOW, "2", "income", today=DAY)


def test_a_builder_refuses_a_currency_the_account_or_category_does_not_take() -> None:
    ledger = multi_ledger()

    for account, category, currency in (
        ("Assets:Bank", "Expenses:Gift", "GBP"),
        ("Assets:Bank", "Expenses:Food", "USD"),
        ("Assets:Card", "Expenses:Gift", "USD"),
    ):
        with pytest.raises(LedgerError, match="does not take this currency"):
            ledger.expense(
                account, category, Decimal("2"), "", DAY, NOW, "1", today=DAY, currency=currency
            )
    with pytest.raises(LedgerError, match="Beancount currency code"):
        ledger.expense(
            "Assets:Wallet",
            "Expenses:Gift",
            Decimal("2"),
            "",
            DAY,
            NOW,
            "1",
            today=DAY,
            currency="CH-",
        )


def transfer_between(source: str, destination: str, **kwargs: object) -> Transaction:
    return multi_ledger().transfer(
        source,
        destination,
        Decimal("10"),
        Decimal("0"),
        "Expenses:Gift",
        "added",
        DAY,
        NOW,
        "1",
        today=DAY,
        **kwargs,  # type: ignore[arg-type]
    )


def test_a_transfer_goes_to_the_source_currency_when_the_destination_takes_it() -> None:
    moved = transfer_between("Assets:Bank", "Assets:Wallet", currency="EUR")

    assert [(p.account, p.currency) for p in moved.postings] == [
        ("Assets:Bank", "EUR"),
        ("Assets:Wallet", "EUR"),
    ]


def test_a_transfer_between_two_currencies_of_flexible_accounts_is_an_exchange() -> None:
    moved = transfer_between(
        "Assets:Bank",
        "Assets:Wallet",
        currency="USD",
        destination_currency="GBP",
        destination_amount=Decimal("8"),
    )

    assert moved.postings[0].total_price == Decimal("8")
    assert (moved.postings[0].currency, moved.postings[1].currency) == ("USD", "GBP")


def test_a_transfer_into_an_account_that_cannot_take_the_currency_is_an_exchange() -> None:
    moved = transfer_between(
        "Assets:Bank", "Assets:Card", currency="USD", destination_amount=Decimal("9")
    )

    assert moved.postings[1].currency == "EUR"


def test_a_transfer_needs_a_destination_currency_the_destination_cannot_infer() -> None:
    # Spare takes anything, so the paid currency is the default; Bank takes EUR and USD, not GBP.
    assert (
        transfer_between("Assets:Wallet", "Assets:Spare", currency="GBP").postings[1].currency
        == "GBP"
    )
    with pytest.raises(LedgerError, match="form_currency_required"):
        transfer_between(
            "Assets:Wallet", "Assets:Bank", currency="GBP", destination_amount=Decimal("1")
        )


def equity_ledger(*transactions: Transaction) -> Ledger:
    return replace(
        multi_ledger(*transactions),
        equity_opened=EPOCH,
        adjustments_opened=EPOCH,
        equity_accounts=(
            EquityAccount("Equity:Retained", "Retained", date(2026, 2, 1), closed=CLOSING),
            EquityAccount("Equity:Transfers", "Transfers", EPOCH, ("EUR",)),
        ),
        reserved_currencies=((ADJUSTMENTS, ("EUR",)),),
    )


@pytest.mark.parametrize(
    ("identifier", "currency", "expected"),
    [
        (EQUITY, "USD", True),  # declares nothing
        (ADJUSTMENTS, "EUR", True),
        (ADJUSTMENTS, "USD", False),
        ("Equity:Transfers", "EUR", True),
        ("Equity:Transfers", "USD", False),
        ("Equity:Retained", "USD", True),
        ("Equity:Unknown", "USD", True),
    ],
)
def test_an_equity_account_takes_what_it_declares(
    identifier: str, currency: str, expected: bool
) -> None:
    assert equity_ledger().equity_allows(identifier, currency) is expected


def test_postings_on_other_equity_accounts_change_balances_but_never_list_them() -> None:
    ledger = equity_ledger(
        posted(
            "1",
            Posting("Assets:Card", Decimal("5"), "EUR"),
            Posting("Equity:Transfers", Decimal("-5"), "EUR"),
            kind="external",
        )
    )

    balances = ledger.balances(today=date(2026, 6, 1))

    assert balances["Assets:Card"] == {"EUR": Decimal("5")}
    assert not any(key.startswith("Equity:") for key in balances)


@pytest.mark.parametrize(
    ("posting", "reason"),
    [
        (Posting("Equity:Transfers", Decimal("-5"), "USD"), CURRENCY_NOT_ALLOWED),
        (Posting(ADJUSTMENTS, Decimal("-5"), "USD"), CURRENCY_NOT_ALLOWED),
        (Posting("Equity:Retained", Decimal("-5"), "EUR"), "after its account/category was closed"),
        (Posting("Equity:Unknown", Decimal("-5"), "EUR"), "undeclared account"),
    ],
)
def test_a_posting_an_equity_account_refuses_is_refused(posting: Posting, reason: str) -> None:
    other = Posting("Assets:Wallet", -posting.amount, posting.currency)
    ledger = equity_ledger(posted("1", other, posting, kind="external"))

    with pytest.raises(LedgerError, match=reason):
        ledger.balances(today=date(2026, 6, 1))


def test_an_equity_posting_before_the_account_opens_is_refused() -> None:
    early = replace(
        posted(
            "1",
            Posting("Assets:Wallet", Decimal("5"), "EUR"),
            Posting("Equity:Retained", Decimal("-5"), "EUR"),
            kind="external",
        ),
        date=date(2026, 1, 15),
    )

    with pytest.raises(LedgerError, match="predates"):
        equity_ledger(early).balances(today=date(2026, 6, 1))


def test_the_balance_adjustment_currency_narrows_the_choices() -> None:
    ledger = equity_ledger()

    assert ledger.currency_choices("Assets:Wallet", (ADJUSTMENTS,)) == ("EUR",)
    assert ledger.currency_choices("Assets:Bank", (ADJUSTMENTS,)) == ("EUR",)
    assert (
        replace(ledger, reserved_currencies=()).currency_choices("Assets:Wallet", (ADJUSTMENTS,))
        is None
    )


def test_a_balance_adjustment_in_a_currency_the_account_does_not_declare_is_refused() -> None:
    ledger = equity_ledger()
    day = datetime(2026, 4, 1, 12, tzinfo=UTC)

    ledger.incoming(
        "Assets:Wallet",
        ADJUSTMENTS,
        Decimal("1"),
        "",
        DAY,
        day,
        "a",
        "adjustment",
        today=date(2026, 6, 1),
        currency="EUR",
    )
    with pytest.raises(LedgerError, match=CURRENCY_NOT_ALLOWED):
        ledger.incoming(
            "Assets:Wallet",
            ADJUSTMENTS,
            Decimal("1"),
            "",
            DAY,
            day,
            "b",
            "adjustment",
            today=date(2026, 6, 1),
            currency="USD",
        )


def test_a_closing_entry_counts_its_category_line_and_never_the_equity_line() -> None:
    closing = posted(
        "1",
        Posting("Income:Pay", Decimal("100"), "EUR"),
        Posting("Equity:Transfers", Decimal("-100"), "EUR"),
        kind="external",
    )
    salary = posted(
        "2",
        Posting("Assets:Card", Decimal("300"), "EUR"),
        Posting("Income:Pay", Decimal("-300"), "EUR"),
        kind="income",
    )
    ledger = equity_ledger(salary, closing)

    totals = ledger.period_totals(DAY, DAY)
    report = period_report(ledger, DAY, DAY)

    assert totals == {"income": {"EUR": Decimal("200")}, "expenses": {}}
    assert [(c.currency, c.income, c.expenses) for c in report.currencies] == [
        ("EUR", Decimal("200"), Decimal("0"))
    ]


@pytest.mark.parametrize("value", ["1.125", "1.500", "0.00012345", "-0.001"])
def test_an_amount_with_more_than_two_decimals_is_beyond_cents(value: str) -> None:
    assert beyond_cents(Decimal(value))


@pytest.mark.parametrize("value", ["1.50", "3", "-0.01", "0", "1E+3", "0.00"])
def test_an_amount_of_two_decimals_or_fewer_is_not_beyond_cents(value: str) -> None:
    assert not beyond_cents(Decimal(value))


def spending(amount: str, day: date, currency: str = "UAH") -> Transaction:
    return Transaction(
        f"spent-{day}-{amount}",
        day,
        f"{day}T10:00:00+00:00",
        "",
        "Shop",
        (
            Posting("Expenses:Food", Decimal(amount), currency),
            Posting("Assets:Cash", -Decimal(amount), currency),
        ),
        "expense",
    )


def with_transactions(ledger: Ledger, *added: Transaction, **fields: object) -> Ledger:
    return replace(ledger, transactions=(*ledger.transactions, *added), **fields)  # type: ignore[arg-type]


TODAY = date(2026, 6, 1)


def test_an_amount_with_more_decimals_counts_exactly() -> None:
    ledger = with_transactions(funded_ledger(), spending("0.125", date(2026, 5, 1)))

    assert ledger.balances(today=TODAY)["Assets:Cash"]["UAH"] == Decimal("9.875")


def test_the_established_reader_keeps_refusing_amounts_beyond_cents() -> None:
    ledger = with_transactions(
        funded_ledger(), spending("0.125", date(2026, 5, 1)), mvp_limits=True
    )

    with pytest.raises(LedgerError, match="at most 2 decimals"):
        ledger.balances(today=TODAY)


@pytest.mark.parametrize("amount", ["1000000000000", "-1000000000000", "NaN", "Infinity"])
def test_an_amount_over_twelve_integer_digits_is_refused(amount: str) -> None:
    ledger = with_transactions(funded_ledger(), spending(amount, date(2026, 5, 1)))

    with pytest.raises(LedgerError) as raised:
        ledger.balances(today=TODAY)

    assert str(raised.value) == AMOUNT_DIGITS_REASON


def test_a_transaction_after_today_is_checked_but_not_counted() -> None:
    ledger = with_transactions(funded_ledger(), spending("4", date(2026, 7, 1)))
    negative: set[str] = set()

    assert ledger.balances(today=TODAY, negative_assets=negative)["Assets:Cash"]["UAH"] == 10
    assert negative == set()
    assert ledger.balances(today=date(2026, 7, 1))["Assets:Cash"]["UAH"] == 6
    # Counted on its day, it overdraws the account then and not before.
    overdrawn = with_transactions(ledger, spending("40", date(2026, 7, 2)))
    assert overdrawn.balance_warnings(today=TODAY) == set()
    assert overdrawn.balance_warnings(today=date(2026, 7, 2)) == {"Assets:Cash"}


def test_a_transaction_after_today_is_still_validated() -> None:
    late = spending("1", date(2026, 7, 1))
    unknown = replace(
        late, postings=(Posting("Expenses:Nope", Decimal("1"), "UAH"), late.postings[1])
    )

    with pytest.raises(LedgerError, match="undeclared"):
        with_transactions(funded_ledger(), unknown).balances(today=TODAY)
    with pytest.raises(LedgerError, match="at least two"):
        with_transactions(funded_ledger(), replace(late, postings=late.postings[:1])).balances(
            today=TODAY
        )


def test_the_established_reader_keeps_refusing_transactions_after_today() -> None:
    ledger = with_transactions(funded_ledger(), spending("4", date(2026, 7, 1)), mvp_limits=True)

    with pytest.raises(LedgerError, match="Future-dated"):
        ledger.balances(today=TODAY)


def test_a_builder_works_on_a_ledger_that_holds_a_later_transaction() -> None:
    ledger = with_transactions(funded_ledger(), spending("4", date(2026, 7, 1)))

    added = ledger.expense(
        "Assets:Cash",
        "Expenses:Food",
        Decimal("1"),
        "Shop",
        date(2026, 5, 1),
        datetime(2026, 5, 1, 10, tzinfo=UTC),
        "later",
        today=TODAY,
    )

    assert added.date == date(2026, 5, 1)


def test_reports_count_a_transaction_after_today_for_a_period_that_includes_its_date() -> None:
    ledger = with_transactions(funded_ledger(), spending("4", date(2026, 7, 1)))

    july = ledger.period_totals(date(2026, 7, 1), date(2026, 7, 31))
    june = ledger.period_totals(date(2026, 6, 1), date(2026, 6, 30))

    assert july["expenses"] == {"UAH": Decimal("4")}
    assert june["expenses"] == {}
