"""#141: accounts with no currency or several, driven through a real window in both layouts.

The journal is the synthetic one plus an account with two currencies, two accounts that declare
none (one holding pounds, one empty) and two categories limited to one currency. Only the new
engine opens it.
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from app.ui.finance import (
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CURRENCY_KEY,
    TRANSACTION_DESCRIPTION_KEY,
    TRANSACTION_RECEIVED_KEY,
)
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import synthetic_journal, today

pytestmark = pytest.mark.asyncio

LUNCH = "Synthetic lunch"
NEW = "Synthetic purchase"
BANK_OPEN = "open Assets:Bank EUR,USD\n"
DECLARATIONS = (
    BANK_OPEN,
    "open Assets:Cash\n",
    "open Assets:Spare\n",
    "open Expenses:Travel EUR\n",
    "open Expenses:Books GBP\n",
)
# Every row of Accounts, in screen order: cards by currency, names inside a card.
ROWS = (
    ("Bank", "EUR"),
    ("Card", "EUR"),
    ("Wallet", "EUR"),
    ("Cash", "GBP"),
    ("Bank", "USD"),
    ("Spare", ""),
)


@pytest.fixture
def journal_text() -> str:
    day = today()
    opened = day - timedelta(days=40)
    accounts = "".join(
        f'{opened} open {declared}\n  name: "{name}"\n'
        for declared, name in (
            ("Assets:Bank EUR,USD", "Bank"),
            ("Assets:Cash", "Cash"),
            ("Assets:Spare", "Spare"),
            ("Expenses:Travel EUR", "Travel"),
            ("Expenses:Books GBP", "Books"),
        )
    )
    funds = "".join(
        f'\n{opened} * "{narration}"\n'
        f"  {account} {amount} {currency}\n"
        f"  Equity:Opening-Balances -{amount} {currency}\n"
        for narration, account, amount, currency in (
            ("Synthetic bank euros", "Assets:Bank", "700.00", "EUR"),
            ("Synthetic bank dollars", "Assets:Bank", "300.00", "USD"),
            ("Synthetic cash pounds", "Assets:Cash", "40.00", "GBP"),
        )
    )
    lunch = (
        f'\n{day} * "{LUNCH}"\n  time: "10:15"\n'
        "  Expenses:Food 12.00 USD\n  Assets:Bank -12.00 USD\n"
    )
    return synthetic_journal(day) + "\n" + accounts + funds + lunch


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def assert_declarations_kept(journal: str) -> None:
    for declaration in DECLARATIONS:
        assert journal.count(declaration) == 1, declaration


def added_postings(before: str, after: str) -> list[tuple[str, Decimal, str]]:
    """The postings of the one entry appended to `before`, as official Beancount reads them."""
    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    entries = transactions(after)
    assert len(entries) == len(transactions(before)) + 1
    added = next(entry for entry in entries if entry.narration == NEW)
    return sorted(added.postings)


def paid(category: str, account: str, amount: str, currency: str) -> list[tuple[str, Decimal, str]]:
    return sorted(
        [(category, Decimal(amount), currency), (account, -Decimal(amount), currency)],
    )


async def open_accounts(app: Driver) -> None:
    await app.navigate("accounts")
    await app.wait_for_text(label("no_currency_group"))


async def tap_row_action(app: Driver, name: str, currency: str, action: str) -> None:
    """Use one Accounts row's action: its own button on desktop, its tap menu on the phone."""
    if app.phone:
        listed = [code for row, code in ROWS if row == name]
        assert await app.count(name) == len(listed)
        await app.tap_text(name, index=listed.index(currency))
        await app.tap_option(label(action))
    else:
        await app.tap_tooltip(label(action), index=ROWS.index((name, currency)))


async def open_expense_form(app: Driver, account: str, amount: str = "3.00") -> None:
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    await app.tap_text(label("source_account"))
    await app.tap_option(account)


async def choose_category(app: Driver, name: str) -> None:
    await app.tap_text(label("expense_category"))
    await app.tap_option(name)


async def choose_currency(app: Driver, code: str) -> None:
    await app.wait_for_text(label("currency"))
    await app.tap_text(label("currency"))
    await app.tap_option(code)


async def has_field(app: Driver, key: str) -> bool:
    return (await app.tester.find_by_key(key)).count == 1


async def save_new_entry(app: Driver, before: str) -> str:
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: NEW in text, "the new transaction")
    await app.wait_for_gone(label("crud_save"))
    assert_declarations_kept(after)
    assert after.startswith(before.rstrip("\n"))
    return after


async def assert_untouched(app: Driver, before: str) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()


async def test_home_shows_each_currency_apart_and_writes_nothing(app: Driver) -> None:
    before = app.journal_text()
    # Bank appears once with its euros and once with its dollars.
    await app.wait_for_text(money("700.00", "EUR"))
    await app.wait_for_text(money("288.00", "USD"))
    await app.wait_for_text(money("40.00", "GBP"))
    for currency in ("EUR", "USD", "GBP"):
        await app.wait_for_text(label("currency_group", currency=currency))
    assert await app.count("Bank") == 2
    # Nothing is posted to Spare and it declares nothing, so Home has no place for it.
    assert await app.count("Spare") == 0
    await assert_untouched(app, before)


async def test_accounts_list_each_currency_and_end_with_no_currency_yet(app: Driver) -> None:
    before = app.journal_text()
    await open_accounts(app)
    for currency in ("EUR", "USD", "GBP"):
        await app.wait_for_text(label("currency_group", currency=currency))
    assert await app.count("Bank") == 2
    assert await app.count("Spare") == 1
    await app.wait_for_text(money("700.00", "EUR"))
    await app.wait_for_text(money("288.00", "USD"))
    await assert_untouched(app, before)


@pytest.mark.parametrize("currency", ["EUR", "USD"])
async def test_a_row_shows_the_transactions_of_its_own_currency(app: Driver, currency: str) -> None:
    before = app.journal_text()
    await open_accounts(app)
    await tap_row_action(app, "Bank", currency, "show_operations")
    # An opening entry is titled by its route, so the amounts tell the two apart.
    shown, hidden = ("700.00", "300.00") if currency == "EUR" else ("300.00", "700.00")

    async def only_that_currency() -> bool:
        return (
            await app.count_containing(shown) == 1
            and await app.count_containing(hidden) == 0
            and await app.count(LUNCH) == (1 if currency == "USD" else 0)
        )

    await app.wait_until(only_that_currency, f"only the {currency} transactions of Bank")
    await assert_untouched(app, before)


async def test_a_row_checks_the_balance_of_its_own_currency(app: Driver) -> None:
    before = app.journal_text()
    await open_accounts(app)
    await tap_row_action(app, "Bank", "USD", "balance_check_action")
    await app.wait_for_text(label("balance_check_calculated", amount=money("288.00", "USD")))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("balance_check_save"))
    await assert_untouched(app, before)


@pytest.mark.parametrize("currency", ["EUR", "USD"])
async def test_an_expense_is_saved_in_the_chosen_currency(app: Driver, currency: str) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Bank (EUR, USD)")
    await choose_category(app, "Groceries")
    await choose_currency(app, currency)
    after = await save_new_entry(app, before)
    assert added_postings(before, after) == paid("Expenses:Food", "Assets:Bank", "3.00", currency)


async def test_cancelling_after_choosing_a_currency_writes_nothing(app: Driver) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Bank (EUR, USD)")
    await choose_category(app, "Groceries")
    await choose_currency(app, "USD")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


async def test_an_account_with_one_currency_has_no_currency_menu(app: Driver) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Card (EUR)")
    assert not await has_field(app, TRANSACTION_CURRENCY_KEY)
    await choose_category(app, "Groceries")
    after = await save_new_entry(app, before)
    assert added_postings(before, after) == paid("Expenses:Food", "Assets:Card", "3.00", "EUR")


async def test_a_typed_code_is_saved_for_an_account_that_takes_any_currency(app: Driver) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Cash (GBP)")
    await choose_category(app, "Groceries")
    await app.enter_text(TRANSACTION_CURRENCY_KEY, "chf")
    after = await save_new_entry(app, before)
    assert added_postings(before, after) == paid("Expenses:Food", "Assets:Cash", "3.00", "CHF")


async def test_a_typed_code_that_is_no_currency_is_refused(app: Driver) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Cash (GBP)")
    await choose_category(app, "Groceries")
    await app.enter_text(TRANSACTION_CURRENCY_KEY, "CH-")
    await app.tap_text(label("crud_save"))
    await app.wait_for_text(label("action_failed"))
    await assert_untouched(app, before)
    # The form is still there with what was typed.
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))
    assert await app.count(label("crud_save")) == 1


async def test_a_limited_category_moves_the_choice_to_its_currency(app: Driver) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Bank (EUR, USD)")
    await choose_currency(app, "USD")
    # Travel declares euros only.
    await choose_category(app, "Travel")
    after = await save_new_entry(app, before)
    assert added_postings(before, after) == paid("Expenses:Travel", "Assets:Bank", "3.00", "EUR")


async def test_a_category_sharing_no_currency_with_the_account_is_explained(app: Driver) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Bank (EUR, USD)")
    await choose_category(app, "Books")
    await app.wait_for_text(label("form_currency_none"))
    await app.tap_text(label("crud_save"))
    await app.wait_for_text(label("action_failed"))
    await assert_untouched(app, before)


async def test_a_category_that_does_not_take_the_accounts_currency_is_refused(
    app: Driver,
) -> None:
    before = app.journal_text()
    await open_expense_form(app, "Card (EUR)")
    await choose_category(app, "Books")
    await app.tap_text(label("crud_save"))
    await app.wait_for_text_containing(label("error_currency_mismatch"))
    await assert_untouched(app, before)


async def test_a_transfer_to_an_account_with_no_declared_currency_can_exchange(
    app: Driver,
) -> None:
    before = app.journal_text()
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.tap_text("↔")
    await app.tap_text(label("source_account"))
    await app.tap_option("Bank (EUR, USD)")
    await app.tap_text(label("destination_account"))
    await app.tap_option("Cash (GBP)")

    # Both sides have a menu now; the second follows the paid currency until it is picked.
    async def two_menus() -> bool:
        return await app.count(label("currency")) == 2

    await app.wait_until(two_menus, "a currency menu for each side")
    assert not await has_field(app, TRANSACTION_RECEIVED_KEY)

    await app.tap_text(label("currency"), index=1)
    await app.tap_option("GBP")
    await app.wait_until(
        lambda: has_field(app, TRANSACTION_RECEIVED_KEY), "the received amount of an exchange"
    )
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "10.00")
    await app.enter_text(TRANSACTION_RECEIVED_KEY, "8.50")
    after = await save_new_entry(app, before)
    assert added_postings(before, after) == sorted(
        [
            ("Assets:Bank", Decimal("-10.00"), "EUR"),
            ("Assets:Cash", Decimal("8.50"), "GBP"),
        ]
    )


async def open_lunch_editor(app: Driver) -> None:
    await app.wait_for_text(LUNCH)
    if app.phone:
        await app.tap_text(LUNCH)
    else:
        await app.tap_tooltip(f"Actions for {LUNCH}")
    await app.tap_option(label("crud_edit"))
    await app.wait_for_text(label("crud_save"))


async def test_editing_keeps_the_currency_of_the_transaction(app: Driver) -> None:
    before = app.journal_text()
    await open_lunch_editor(app)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "14.00")
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the edited expense")
    await app.wait_for_gone(label("crud_save"))
    assert after == before.replace("12.00 USD", "14.00 USD")
    assert_declarations_kept(after)
    transactions(after)
    await app.wait_for_text(money("286.00", "USD"))


async def test_editing_can_move_the_transaction_to_another_currency(app: Driver) -> None:
    before = app.journal_text()
    await open_lunch_editor(app)
    await choose_currency(app, "EUR")
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the edited currency")
    await app.wait_for_gone(label("crud_save"))
    assert after == before.replace("12.00 USD", "12.00 EUR")
    assert_declarations_kept(after)
    transactions(after)
    await app.wait_for_text(money("688.00", "EUR"))


async def test_editing_an_account_keeps_its_declared_currencies(app: Driver) -> None:
    before = app.journal_text()
    await open_accounts(app)
    await tap_row_action(app, "Bank", "EUR", "crud_edit")
    await app.wait_for_text(label("account_currencies", currencies="EUR, USD"))
    await app.tap_text(label("crud_active"))
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the edited account")
    await app.wait_for_gone(label("crud_save"))

    assert_declarations_kept(after)
    # One metadata line was added under the account; nothing else moved.
    lines = after.split("\n")
    added = [line for line in lines if "textmoney-active" in line]
    assert len(added) == 1
    lines.remove(added[0])
    assert "\n".join(lines) == before
    transactions(after)


async def test_the_editor_of_an_account_with_no_currency_says_so(app: Driver) -> None:
    before = app.journal_text()
    await open_accounts(app)
    await tap_row_action(app, "Spare", "", "crud_edit")
    await app.wait_for_text(label("account_any_currency"))
    await app.wait_for_text(label("crud_opening_several"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


async def test_a_currency_the_category_does_not_declare_closes_the_journal(app: Driver) -> None:
    await app.wait_for_text(LUNCH)
    broken = (
        app.journal_text()
        + f'\n{today()} * "Synthetic wrong currency"\n'
        + "  Expenses:Travel 1.00 USD\n  Assets:Bank -1.00 USD\n"
    )
    app.journal.write_text(broken, encoding="utf-8", newline="")
    # The journal poll notices the change and shows the refused file instead of figures.
    await app.wait_for_text_containing(label("error_currency_mismatch"), timeout=30)
    await app.wait_for_gone(money("288.00", "USD"))
    assert app.journal_bytes() == broken.encode()
