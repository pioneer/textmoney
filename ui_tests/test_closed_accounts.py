"""#139: closed accounts and categories, driven through a real window in both layouts.

The journal is the synthetic one plus two accounts and two categories closed on the last day of
last month, which only the new engine opens. "Old card" has nothing left on it, "Stash" still
holds money, and each `close` line carries something a save must not touch.

Notification rules and review are Android only and are not covered here.
"""

from datetime import timedelta

import pytest

from app.domain.ledger import CLOSED_REASON
from app.localization import date_input, format_date
from app.ui.finance import (
    DEFAULT_ACCOUNT_KEY,
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from app.ui.transaction_source import TRANSACTION_SOURCE_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import BAKERY, BAKERY_AMOUNT, synthetic_journal, today
from ui_tests.test_in_place_saves import choose_action, retype, transaction_action
from ui_tests.test_main_flows import turn_on_beancount_features

pytestmark = pytest.mark.asyncio

MONTH = today().replace(day=1)
CLOSED = MONTH - timedelta(days=1)
USED = CLOSED - timedelta(days=1)
OPENED = today() - timedelta(days=40)
CAPTION = label("closed_label", date=format_date(CLOSED, "en"))

PURCHASE = "Synthetic old purchase"
GIG = "Synthetic old gig"
STASHED = "Synthetic stashed money"
NEW = "Synthetic coffee"

CLOSE_LINES = (
    f"{CLOSED} close Assets:Old-Card ; worn out\n",
    f"{CLOSED} close Assets:Stash\n",
    f'{CLOSED} close Expenses:Hobby\n  reason: "gave it up"\n',
    f"{CLOSED} close Income:Gig\n",
)
PURCHASE_ENTRY = (
    f'{USED} * "{PURCHASE}"\n'
    '  time: "08:00"\n'
    "  Expenses:Hobby 30.00 EUR\n"
    "  Assets:Old-Card -30.00 EUR\n"
)


def closed_journal() -> str:
    accounts = "".join(
        f'{OPENED} open {account}\n  name: "{name}"\n'
        for account, name in (
            ("Assets:Old-Card EUR", "Old card"),
            ("Assets:Stash EUR", "Stash"),
            ("Expenses:Hobby", "Old hobby"),
            ("Income:Gig", "Old gig"),
        )
    )
    entries = (
        f"\n{PURCHASE_ENTRY}\n"
        # Dated on the closing day itself, which still counts as open. It settles the card.
        f'{CLOSED} * "{GIG}"\n  time: "09:00"\n'
        "  Assets:Old-Card 30.00 EUR\n  Income:Gig -30.00 EUR\n\n"
        f'{USED} * "{STASHED}"\n'
        "  Assets:Stash 25.00 EUR\n  Equity:Opening-Balances -25.00 EUR\n\n"
    )
    return synthetic_journal() + "\n" + accounts + entries + "".join(CLOSE_LINES)


@pytest.fixture
def journal_text() -> str:
    return closed_journal()


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def assert_close_lines_kept(journal: str) -> None:
    for line in CLOSE_LINES:
        assert journal.count(line) == 1, line


async def assert_untouched(app: Driver, before: str) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()


async def assert_refused_save(app: Driver, before: str, reason: str) -> None:
    """The dialog explains the refusal, the editor stays for a correction, nothing is written."""
    await app.tap_text(label("crud_save"))
    await app.wait_for_text(label("action_failed"))
    await app.wait_for_text_containing(reason)
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))
    assert await app.count(label("crud_save")) == 1
    await assert_untouched(app, before)


async def save_edit(app: Driver, before: str) -> str:
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the save")
    await app.wait_for_gone(label("crud_save"))
    transactions(after)
    assert_close_lines_kept(after)
    return after


async def open_old_purchase(app: Driver) -> None:
    await transaction_action(app, PURCHASE, "crud_edit")
    await app.wait_for_text(label("crud_save"))


async def open_new_form(app: Driver) -> None:
    """Add a transaction from Budgets, whose screen names none of the closed items."""
    await app.navigate("budgets")
    await app.wait_for_text_containing(label("budget_planned"))
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))


async def assert_offered(
    app: Driver, field: str, offered: tuple[str, ...], withheld: tuple[str, ...]
) -> None:
    """Open a dropdown, look through its entries and pick the first one that must be there."""
    await app.tap_text(label(field))
    await app.pump(500)
    for name in offered:
        assert await app.count(name), f"{field} does not offer {name!r}"
    for name in withheld:
        assert await app.count(name) == 0, f"{field} offers {name!r}"
    await app.tap_option(offered[0])


# What the screens show


async def test_home_leaves_out_the_settled_account_and_marks_the_other(app: Driver) -> None:
    before = app.journal_text()
    # Official Beancount reads it without errors; the figures below are its balances.
    transactions(before)
    await app.wait_for_text("Stash")
    await app.wait_for_text(CAPTION)
    await app.wait_for_text(money("25.00", "EUR"))
    await app.wait_for_text(money("1380.00", "EUR"))
    # One caption, on Stash: the settled card has no place on Home.
    assert await app.count(CAPTION) == 1
    assert await app.count("Old card") == 0
    # Looking, through a journal poll, writes nothing.
    await app.pump(6000)
    assert app.journal_bytes() == before.encode()


@pytest.mark.parametrize(
    ("screen", "names"),
    [("accounts", ("Old card", "Stash")), ("categories", ("Old hobby", "Old gig"))],
    ids=["accounts", "categories"],
)
async def test_closed_items_stay_listed_and_marked(
    app: Driver, screen: str, names: tuple[str, str]
) -> None:
    before = app.journal_text()
    await app.navigate(screen)
    for name in names:
        await app.wait_for_text(name)
    await app.wait_for_text(CAPTION)
    assert await app.count(CAPTION) == 2
    assert await app.count(label("crud_inactive_label")) == 0
    await assert_untouched(app, before)


async def test_reports_keep_the_history_of_closed_items(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("reports")
    await app.wait_for_text(label("report_balances"))
    # This month only Stash is still shown: it holds money. The settled card is history.
    await app.wait_for_text(CAPTION)
    assert await app.count(CAPTION) == 1
    assert await app.count("Old card") == 0

    await app.tap_tooltip(label("budget_previous"))
    await app.wait_for_text("Old hobby")
    await app.wait_for_text("Old gig")
    await app.wait_for_text("Old card")

    async def all_marked() -> bool:
        # Two categories and two accounts.
        return await app.count(CAPTION) == 4

    await app.wait_until(all_marked, "every closed item of last month to be marked")
    await assert_untouched(app, before)


async def test_the_transactions_of_a_closed_account_can_be_listed(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("accounts")
    await app.wait_for_text("Old card")
    if app.phone:
        await app.tap_text("Old card")
        await app.tap_option(label("show_operations"))
    else:
        # Rows are sorted by name: Card, Old card, Stash, Wallet.
        await app.tap_tooltip(label("show_operations"), index=1)
    await app.wait_for_text(PURCHASE)
    await app.wait_for_text(GIG)
    await app.wait_for_gone(BAKERY)
    await assert_untouched(app, before)


@pytest.mark.parametrize(
    ("screen", "name", "identifier", "index"),
    [
        ("accounts", "Old card", "Assets:Old-Card", 1),
        # Expenses come first: Groceries, Old hobby, Transport.
        ("categories", "Old hobby", "Expenses:Hobby", 1),
    ],
    ids=["account", "category"],
)
async def test_the_editor_of_a_closed_item_says_when_it_was_closed(
    app: Driver, screen: str, name: str, identifier: str, index: int
) -> None:
    before = app.journal_text()
    await app.navigate(screen)
    await app.wait_for_text(CAPTION)
    listed = await app.count(CAPTION)
    await choose_action(app, name, "crud_edit", index=index)
    await app.wait_for_text(identifier)

    async def marked_in_the_editor() -> bool:
        return await app.count(CAPTION) == listed + 1

    await app.wait_until(marked_in_the_editor, "the closing day in the editor")
    # Active stays a setting of its own.
    assert await app.count(label("crud_active")) == 1
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


# What is offered for new entries


async def test_new_expenses_and_income_do_not_offer_closed_items(app: Driver) -> None:
    before = app.journal_text()
    withheld_accounts = ("Old card (EUR)", "Stash (EUR)")
    await open_new_form(app)
    await assert_offered(app, "source_account", ("Wallet (EUR)", "Card (EUR)"), withheld_accounts)
    await assert_offered(app, "expense_category", ("Groceries", "Transport"), ("Old hobby",))

    await app.tap_text("+")
    await app.wait_for_text(label("income_category"))
    await assert_offered(app, "income_category", ("Salary",), ("Old gig",))
    await assert_offered(
        app, "destination_account", ("Wallet (EUR)", "Card (EUR)"), withheld_accounts
    )
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


async def test_new_transfers_do_not_offer_closed_accounts(app: Driver) -> None:
    before = app.journal_text()
    await open_new_form(app)
    await app.tap_text("↔")
    await app.wait_for_text(label("destination_account"))
    await assert_offered(
        app, "source_account", ("Wallet (EUR)",), ("Old card (EUR)", "Stash (EUR)")
    )
    await assert_offered(
        app, "destination_account", ("Card (EUR)",), ("Old card (EUR)", "Stash (EUR)")
    )
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


async def test_a_new_category_cannot_be_put_under_a_closed_one(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("categories")
    await app.wait_for_text("Old hobby")
    # The list shows the closed category once; an open menu would show it again.
    listed = await app.count("Old hobby")
    await app.tap_text(label("create_category"))
    await app.wait_for_text(label("category_form_title"))
    await app.tap_text(label("code_suggestion_parent"))
    await app.pump(500)
    assert await app.count(label("category_parent_none"))
    assert await app.count("Groceries") > 1
    assert await app.count("Old hobby") == listed
    await app.tap_option(label("category_parent_none"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("category_form_title"))
    await assert_untouched(app, before)


@pytest.mark.parametrize(
    "extra_preferences",
    [{NEW_ENGINE_KEY: "on", DEFAULT_ACCOUNT_KEY: "Assets:Old-Card"}],
    ids=["closed-default"],
)
async def test_a_closed_default_account_is_unavailable(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("settings")
    await app.wait_for_text(label("default_account"))
    unavailable = label("default_account_unavailable_choice", identifier="Old card (EUR)")
    await app.wait_for_text(unavailable)
    await assert_untouched(app, before)


# Editing what already uses a closed item


async def test_an_old_transaction_keeps_its_closed_account_and_category(app: Driver) -> None:
    before = app.journal_text()
    await open_old_purchase(app)
    await app.wait_for_text("Old card (EUR)")
    await app.wait_for_text("Old hobby")
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic old purchase, noted")
    after = await save_edit(app, before)
    assert after == before.replace(f'"{PURCHASE}"', '"Synthetic old purchase, noted"')


async def test_an_old_transaction_can_move_to_the_closing_day(app: Driver) -> None:
    before = app.journal_text()
    await open_old_purchase(app)
    await retype(app, date_input(USED, "en"), date_input(CLOSED, "en"))
    after = await save_edit(app, before)
    assert after == before.replace(f'{USED} * "{PURCHASE}"', f'{CLOSED} * "{PURCHASE}"')


async def test_a_date_after_the_closing_day_is_refused(app: Driver) -> None:
    before = app.journal_text()
    await open_old_purchase(app)
    await retype(app, date_input(USED, "en"), date_input(MONTH, "en"))
    await assert_refused_save(app, before, label("error_after_close"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


async def test_deleting_an_old_transaction_keeps_the_close_lines(app: Driver) -> None:
    before = app.journal_text()
    await transaction_action(app, PURCHASE, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_delete"))
    after = await app.wait_for_journal(lambda text: PURCHASE not in text, "the deletion")
    await app.wait_for_gone(label("crud_cancel"))
    transactions(after)
    assert_close_lines_kept(after)
    # Only the entry's own lines go; the line break that ended it stays.
    assert after == before.replace(PURCHASE_ENTRY, "\n")


async def test_new_and_edited_entries_leave_the_close_lines_alone(app: Driver) -> None:
    before = app.journal_text()
    await transaction_action(app, BAKERY, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "130.00")
    edited = await save_edit(app, before)
    assert edited == before.replace(BAKERY_AMOUNT, "130.00")

    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "4.00")
    await assert_offered(app, "source_account", ("Wallet (EUR)",), ())
    await assert_offered(app, "expense_category", ("Groceries",), ())
    added = await save_edit(app, edited)
    assert added.startswith(edited.rstrip("\n")), "existing lines were changed"
    assert len(transactions(added)) == len(transactions(edited)) + 1


async def test_an_opening_balance_cannot_move_past_the_closing_day(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("accounts")
    await choose_action(app, "Stash", "crud_edit", index=2)
    await app.wait_for_text("Assets:Stash")
    await retype(app, date_input(USED, "en"), date_input(MONTH, "en"))
    await assert_refused_save(app, before, label("error_after_close"))


async def test_a_category_cannot_become_available_after_it_closed(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("categories")
    await choose_action(app, "Old hobby", "crud_edit", index=1)
    await app.wait_for_text("Expenses:Hobby")
    await retype(app, date_input(OPENED, "en"), date_input(MONTH, "en"))
    await assert_refused_save(app, before, label("crud_opened_after_close"))


# The same rules for entries written as Beancount text


def late_purchase() -> str:
    return f'{MONTH} * "{NEW}"\n  Expenses:Food 4.00 EUR\n  Assets:Old-Card -4.00 EUR'


async def test_pasted_text_dated_after_the_closing_day_is_refused(app: Driver) -> None:
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    before = app.journal_text()
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))
    await app.enter_text(TRANSACTION_SOURCE_KEY, late_purchase())
    await app.tap_text(label("paste_add"))
    await app.wait_for_text_containing(CLOSED_REASON)
    assert await app.count(label("paste_add")) == 1
    await assert_untouched(app, before)


async def test_a_text_edit_past_the_closing_day_is_refused(app: Driver) -> None:
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(PURCHASE)
    before = app.journal_text()
    await open_old_purchase(app)
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))
    moved = PURCHASE_ENTRY.replace(str(USED), str(MONTH)).rstrip("\n")
    await app.enter_text(TRANSACTION_SOURCE_KEY, moved)
    await app.tap_text(label("crud_save"))
    await app.wait_for_text_containing(CLOSED_REASON)
    assert await app.count(label("crud_save")) == 1
    await assert_untouched(app, before)


# Journals that stay refused


def late_entry_journal() -> str:
    return closed_journal() + "\n" + late_purchase() + "\n"


def closed_equity_journal(account: str) -> str:
    journal = closed_journal()
    if account not in journal:
        journal += f"{OPENED} open {account}\n"
    return journal + f"{CLOSED} close {account}\n"


def line_of(text: str, wanted: str) -> int:
    lines = text.split("\n")
    return max(number for number, line in enumerate(lines, 1) if line == wanted)


RESERVED = "TextMoney records opening balances and balance adjustments in this account"
REFUSED = {
    "transaction-after-close": (late_entry_journal(), f'{MONTH} * "{NEW}"', CLOSED_REASON),
    **{
        identifier: (
            closed_equity_journal(account),
            f"{CLOSED} close {account}",
            RESERVED,
        )
        for identifier, account in (
            ("opening-balances", "Equity:Opening-Balances"),
            ("balance-adjustments", "Equity:Balance-Adjustments"),
        )
    },
}


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize(
    ("journal_text", "faulty", "reason"), list(REFUSED.values()), ids=list(REFUSED)
)
async def test_a_refused_journal_names_the_line_and_the_reason(
    app: Driver, journal_text: str, faulty: str, reason: str
) -> None:
    await app.wait_for_text_containing(reason)
    await app.wait_for_text_containing(f"Line {line_of(journal_text, faulty)}")
    await app.wait_for_text(faulty)
    await assert_untouched(app, journal_text)


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize("extra_preferences", [{NEW_ENGINE_KEY: "off"}], ids=["established"])
async def test_the_established_engine_still_refuses_close(app: Driver) -> None:
    await app.wait_for_text_containing(f"Line {line_of(closed_journal(), CLOSE_LINES[0][:-1])}")
    await assert_untouched(app, closed_journal())
