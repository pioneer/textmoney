"""#132: edits and deletions change only their own entries, driven through a real window.

The journal is decorated with everything a save must leave alone (a heading, comments, uneven
spacing, the user's own metadata) and the new engine is on. Each test compares the whole file,
so a save that rewrites anything else fails. The speed the ticket asks for is measured on a
phone and is not checked here.
"""

from datetime import timedelta

import pytest

from app.localization import date_input
from app.ui.finance import NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import today

pytestmark = pytest.mark.asyncio

PHARMACY = "Synthetic pharmacy"
BAKERY = "Synthetic bakery"
OPENED = today() - timedelta(days=40)
SPENT = today() - timedelta(days=2)
MONTH = today().replace(day=1)

WALLET = f'{OPENED} open Assets:Wallet EUR ; cash in hand\n  name: "Wallet"\n  branch: "kept-1"\n'
CARD = f'{OPENED} open Assets:Card EUR\n  name: "Card"\n'
FOOD = f'{OPENED} open Expenses:Food\n  name: "Groceries"\n'
TRANSPORT = f'{OPENED} open Expenses:Transport\n  name: "Transport"\n'
FOOD_BUDGET = f'{MONTH} custom "budget" Expenses:Food "monthly" 1000.00 EUR\n'
OPENING = (
    f'{OPENED} * "Opening balances"\n'
    "  Assets:Wallet 1500.00 EUR\n"
    "  Equity:Opening-Balances -1500.00 EUR\n"
)
PHARMACY_ENTRY = (
    f'{SPENT} * "{PHARMACY}" #synthetic ^ref-1 ; first\n'
    '  time: "08:15"\n'
    '  receipt: "SYN-7"\n'
    "  Expenses:Food    30.00 EUR ; inside the entry\n"
    "  Assets:Wallet   -30.00 EUR\n"
)
BAKERY_ENTRY = (
    f'{SPENT} * "{BAKERY}"\n'
    '  time: "09:30"\n'
    "  Expenses:Food 120.00 EUR\n"
    "  Assets:Wallet -120.00 EUR\n"
)


def decorated_journal() -> str:
    return "".join(
        [
            'option "title" "Synthetic books"\n',
            'option "operating_currency" "EUR"\n',
            "\n* Accounts\n\n",
            WALLET,
            CARD,
            f"{OPENED} open Equity:Opening-Balances\n",
            FOOD,
            # Named by a budget but by no transaction.
            f'{OPENED} open Expenses:Leisure\n  name: "Leisure"\n',
            TRANSPORT,
            f'{OPENED} open Income:Salary\n  name: "Salary"\n',
            "\n; A comment above the budgets\n",
            FOOD_BUDGET,
            f'{MONTH} custom "budget" Expenses:Leisure "monthly" 200.00 EUR\n',
            "\n* Transactions\n\n",
            OPENING,
            "\n; A comment above the pharmacy\n",
            PHARMACY_ENTRY,
            "\n\n",
            BAKERY_ENTRY,
            "; the last line\n",
        ]
    )


@pytest.fixture
def newline() -> str:
    return "\n"


@pytest.fixture
def journal_text(newline: str) -> str:
    return decorated_journal().replace("\n", newline)


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


line_endings = pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])


def changed(text: str, old: str, new: str) -> str:
    """`text` with its one occurrence of `old` replaced; the journal may use CRLF."""
    if "\r\n" in text:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    assert text.count(old) == 1, old
    return text.replace(old, new)


def backups(app: Driver) -> list[bytes]:
    return [path.read_bytes() for path in sorted(app.folder.glob("backups/*"))]


async def opened(app: Driver) -> str:
    """Wait for Home, make sure the new engine reads the journal, and return the file."""
    await app.wait_for_text(BAKERY)
    assert app.view._new_engine_used()
    return app.journal_text()


async def saved(app: Driver, before: str) -> str:
    """Wait for a save to reach the file and close its dialog; check it as Beancount would."""
    after = await app.wait_for_journal(lambda text: text != before, "the save")
    await app.wait_for_gone(label("crud_cancel"))
    transactions(after)
    # One save, one backup of what was there.
    assert backups(app) == [before.encode()]
    return after


async def nothing_written(app: Driver, before: str) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    assert backups(app) == []


async def choose_action(app: Driver, row: str, action: str, *, index: int) -> None:
    """Edit or delete a row: its menu on the phone, its icon button (the `index`-th) otherwise."""
    await app.wait_for_text(row)
    if app.phone:
        await app.tap_text(row)
        await app.tap_option(label(action))
    else:
        await app.tap_tooltip(label(action), index=index)


async def transaction_action(app: Driver, narration: str, action: str) -> None:
    await app.wait_for_text(narration)
    if app.phone:
        await app.tap_text(narration)
    else:
        await app.tap_tooltip(f"Actions for {narration}")
    await app.tap_option(label(action))


async def retype(app: Driver, current: str, value: str) -> None:
    """Replace the text of a field without a key; the topmost match is the dialog's."""
    await app.pump(500)
    finder = await app.tester.find_by_text(current)
    assert finder.count, f"No field shows {current!r}."
    await app.tester.enter_text(finder.at(finder.count - 1), value)
    await app.pump()


# Accounts and categories in the order their rows are shown.
ACCOUNT_ROWS = {"Assets:Card": 0, "Assets:Wallet": 1}
CATEGORY_ROWS = {"Expenses:Food": 0, "Expenses:Leisure": 1, "Expenses:Transport": 2}


async def account_action(app: Driver, identifier: str, name: str, action: str) -> None:
    await app.navigate("accounts")
    await choose_action(app, name, action, index=ACCOUNT_ROWS[identifier])
    await app.wait_for_text(identifier)


async def category_action(app: Driver, identifier: str, name: str, action: str) -> None:
    await app.navigate("categories")
    await choose_action(app, name, action, index=CATEGORY_ROWS[identifier])
    await app.wait_for_text(identifier)


# Transactions


@line_endings
async def test_deleting_a_transaction_leaves_the_rest_of_the_file_alone(app: Driver) -> None:
    before = await opened(app)
    await transaction_action(app, PHARMACY, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_delete"))

    after = await saved(app, before)
    # Comments are the user's, so the entry's own stay where it was, as does the one above.
    assert after == changed(before, PHARMACY_ENTRY, "; first\n; inside the entry\n")
    await app.wait_for_gone(PHARMACY)
    await app.wait_for_text(BAKERY)


async def test_cancelling_a_deletion_writes_nothing(app: Driver) -> None:
    before = await opened(app)
    await transaction_action(app, PHARMACY, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_cancel"))

    await app.wait_for_gone(label("crud_confirm_body"))
    await nothing_written(app, before)


@line_endings
async def test_editing_a_transaction_changes_only_its_amounts(app: Driver) -> None:
    before = await opened(app)
    await transaction_action(app, PHARMACY, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "35.00")
    await app.tap_text(label("crud_save"))

    after = await saved(app, before)
    # Tags, links, comments, the user's metadata and the uneven spacing all stay.
    assert after == changed(before, PHARMACY_ENTRY, PHARMACY_ENTRY.replace("30.00", "35.00"))
    await app.wait_for_text(money("-35.00", "EUR"))


async def test_a_change_made_elsewhere_keeps_the_form_and_the_other_change(app: Driver) -> None:
    before = await opened(app)
    await transaction_action(app, PHARMACY, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "35.00")
    outside = before + "; written by another app\n"
    app.journal.write_text(outside, encoding="utf-8", newline="")
    await app.tap_text(label("crud_save"))

    await app.wait_for_text(label("conflict_title"))
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("conflict_title"))
    # The form is still there with what was typed, and only the other app's change is in the file.
    await app.wait_for_text("35.00")
    assert await app.count(label("crud_save")) == 1
    await nothing_written(app, outside)


# Accounts


async def test_an_account_and_its_opening_balance_are_saved_together(app: Driver) -> None:
    before = await opened(app)
    await account_action(app, "Assets:Wallet", "Wallet", "crud_edit")
    await retype(app, "Wallet", "Cash")
    await retype(app, "1500.00", "1600.00")
    await app.tap_text(label("crud_save"))

    after = await saved(app, before)
    expected = changed(before, WALLET, WALLET.replace('name: "Wallet"', 'name: "Cash"'))
    assert after == changed(expected, OPENING, OPENING.replace("1500.00", "1600.00"))
    await app.wait_for_text("Cash")


async def test_deleting_an_unused_account_removes_only_its_declaration(app: Driver) -> None:
    before = await opened(app)
    await account_action(app, "Assets:Card", "Card", "crud_delete")
    await app.tap_text(label("crud_delete"))

    after = await saved(app, before)
    assert after == changed(before, CARD, "\n")
    await app.wait_for_gone("Card")


# Categories


async def test_renaming_a_category_changes_only_its_name(app: Driver) -> None:
    before = await opened(app)
    await category_action(app, "Expenses:Food", "Groceries", "crud_edit")
    await retype(app, "Groceries", "Food shopping")
    await app.tap_text(label("crud_save"))

    after = await saved(app, before)
    assert after == changed(before, FOOD, FOOD.replace("Groceries", "Food shopping"))
    await app.wait_for_text("Food shopping")


async def test_deleting_an_unused_category_removes_only_its_declaration(app: Driver) -> None:
    before = await opened(app)
    await category_action(app, "Expenses:Transport", "Transport", "crud_delete")
    await app.tap_text(label("crud_delete"))

    after = await saved(app, before)
    assert after == changed(before, TRANSPORT, "\n")
    await app.wait_for_gone("Transport")


async def test_a_category_a_budget_names_cannot_be_deleted(app: Driver) -> None:
    before = await opened(app)
    await category_action(app, "Expenses:Leisure", "Leisure", "crud_delete")
    await app.tap_text(label("crud_delete"))

    await app.wait_for_text(label("action_failed"))
    await app.wait_for_text_containing(label("crud_referenced"))
    await app.tap_text(label("keep_editing"))
    await app.tap_text(label("crud_cancel"))
    await nothing_written(app, before)


async def test_a_change_that_would_break_the_journal_is_refused(app: Driver) -> None:
    before = await opened(app)
    await category_action(app, "Expenses:Food", "Groceries", "crud_edit")
    # The category would start after the transactions that already use it.
    await retype(app, date_input(OPENED, "en"), date_input(today() - timedelta(days=1), "en"))
    await app.tap_text(label("crud_save"))

    await app.wait_for_text(label("action_failed"))
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))
    # The editor stays open for a correction.
    assert await app.count(label("crud_save")) == 1
    await nothing_written(app, before)
    await app.tap_text(label("crud_cancel"))


# Budgets


async def budget_action(app: Driver, action: str) -> None:
    """Choose an action on the Groceries budget, the first card of the Budgets screen."""
    await app.navigate("budgets")
    await app.wait_for_text_containing(label("budget_planned"))
    if app.phone:
        await app.tap_text("Groceries")
        await app.tap_option(label(action))
    elif action == "budget_change":
        await app.tap_text(label(action), index=0)
    else:
        await app.tap_tooltip(label(action), index=0)


async def test_editing_a_budget_changes_only_its_line(app: Driver) -> None:
    before = await opened(app)
    await budget_action(app, "crud_edit")
    await retype(app, "1000.00", "900.00")
    await app.tap_text(label("crud_save"))

    after = await saved(app, before)
    assert after == changed(before, FOOD_BUDGET, FOOD_BUDGET.replace("1000.00", "900.00"))
    await app.wait_for_text(f"{label('budget_planned')}: 900.00 EUR")


async def test_changing_a_budget_from_a_date_only_adds_a_line(app: Driver) -> None:
    before = await opened(app)
    await budget_action(app, "budget_change")
    await retype(app, "1000.00", "900.00")
    await app.tap_text(label("crud_save"))

    after = await saved(app, before)
    assert after.startswith(before), "existing lines were changed"
    added = after.removeprefix(before)
    assert added.strip() == FOOD_BUDGET.strip().replace("1000.00", "900.00")


async def test_deleting_a_budget_removes_only_its_line(app: Driver) -> None:
    before = await opened(app)
    await budget_action(app, "crud_delete")
    await app.wait_for_text(label("budget_delete_help"))
    await app.tap_option(label("crud_delete"))

    after = await saved(app, before)
    assert after == changed(before, FOOD_BUDGET, "")


# Display currencies


# How far down Settings the Save button of the display currencies is on screen.
CURRENCY_SAVE_OFFSET = {"desktop": 1000, "phone": 1200}


async def set_display_currencies(app: Driver, value: str) -> None:
    """Type into the field in Settings and press its Save button."""
    await app.navigate("settings")
    await app.wait_for_text(label("beancount_setting"))
    await retype(app, "EUR", value)
    # The tester cannot scroll to a control and this section has no scroll key.
    await app.view.body.scroll_to(offset=CURRENCY_SAVE_OFFSET[app.layout], duration=0)
    await app.pump(500)
    # Settings has several Save buttons: time zone, then these currencies.
    await app.tap_text(label("crud_save"), index=1)


async def test_display_currencies_change_only_their_option_lines(app: Driver) -> None:
    before = await opened(app)
    await set_display_currencies(app, "USD EUR")

    after = await app.wait_for_journal(lambda text: text != before, "the display currencies")
    expected = changed(
        before,
        'option "operating_currency" "EUR"\n',
        'option "operating_currency" "USD"\n',
    )
    assert after.startswith(expected), "existing lines were changed"
    assert after.removeprefix(expected).strip() == 'option "operating_currency" "EUR"'
    transactions(after)
    assert backups(app) == [before.encode()]


async def test_no_display_currency_is_refused(app: Driver) -> None:
    before = await opened(app)
    await set_display_currencies(app, "")

    await app.wait_for_text(label("action_failed"))
    await app.tap_text(label("keep_editing"))
    await nothing_written(app, before)
