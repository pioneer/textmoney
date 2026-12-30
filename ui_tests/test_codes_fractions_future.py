"""#143: other currency codes, small fractions, later dates, saved queries and options.

The journal has all of them at once, and only the new engine opens it. Official Beancount is
the oracle for the balances, and each save is compared with the whole file.
"""

from datetime import date, timedelta
from decimal import Decimal

import flet as ft
import pytest

from app.localization import format_date
from app.ui.finance import (
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import today
from ui_tests.test_in_place_saves import choose_action, retype
from ui_tests.test_new_engine import set_new_engine, wait_for_refused_view

pytestmark = pytest.mark.asyncio

DAY = today()
TOMORROW = DAY + timedelta(days=1)
# Both later entries with a category are in next month, whatever day the test runs on.
NEXT_MONTH = (DAY.replace(day=1) + timedelta(days=32)).replace(day=1)
NEXT_EARLY = NEXT_MONTH.replace(day=10)
NEXT_LATE = NEXT_MONTH.replace(day=20)
OPENED = DAY - timedelta(days=70)

BAKERY = "Synthetic bakery"
CRUMBS = "Synthetic crumbs"
TOP_UP = "Synthetic later top up"
BUS = "Synthetic later bus"
FEAST = "Synthetic later feast"
NEW = "Synthetic share fee"

# The transactions that are not openings, newest first, as the lists show them.
ROWS = (FEAST, BUS, TOP_UP, CRUMBS, BAKERY)

OPTIONS = (
    'option "title" "Synthetic journal"\n'
    'option "operating_currency" "EUR"\n'
    'option "operating_currency" "BTC"\n'
    'option "render_commas" "TRUE"\n'
    'option "booking_method" "FIFO"\n'
    'option "long_string_maxlines" "64"\n'
)
QUERY = f'{OPENED} query "cash" "SELECT account, sum(position)"\n'
# What no save may rewrite.
KEPT = (OPTIONS, QUERY, "  Assets:Coins 0.00012345 BTC\n", "  Expenses:Food 1.125 EUR\n")


def entry(day: date, narration: str, *lines: str, time: str = "09:00") -> str:
    posted = "".join(f"  {line}\n" for line in lines)
    return f'{day} * "{narration}"\n  time: "{time}"\n{posted}'


def opening(account: str, amount: str, currency: str) -> str:
    return (
        f'{OPENED} * "Opening {account.split(":")[1]} {currency}"\n'
        f"  {account} {amount} {currency}\n"
        f"  Equity:Opening-Balances -{amount} {currency}\n"
    )


ACCOUNTS = "".join(
    f'{OPENED} open {declared}\n  name: "{name}"\n'
    for declared, name in (
        ("Assets:Wallet EUR", "Wallet"),
        ("Assets:Card EUR", "Card"),
        ("Assets:Coins BTC", "Coins"),
        ("Assets:Broker VT,BRK.B,VANGUARD", "Broker"),
        ("Expenses:Food", "Groceries"),
        ("Expenses:Transport", "Transport"),
    )
)
JOURNAL = "\n".join(
    [
        OPTIONS,
        ACCOUNTS + f"{OPENED} open Equity:Opening-Balances\n",
        QUERY,
        opening("Assets:Wallet", "1500.00", "EUR"),
        opening("Assets:Coins", "0.00012345", "BTC"),
        opening("Assets:Broker", "10", "VT"),
        opening("Assets:Broker", "4", "BRK.B"),
        opening("Assets:Broker", "2", "VANGUARD"),
        entry(DAY, BAKERY, "Expenses:Food 120.00 EUR", "Assets:Wallet -120.00 EUR", time="00:00"),
        entry(DAY, CRUMBS, "Expenses:Food 1.125 EUR", "Assets:Wallet -1.125 EUR", time="00:01"),
        entry(TOMORROW, TOP_UP, "Assets:Card 50.00 EUR", "Assets:Wallet -50.00 EUR"),
        entry(NEXT_EARLY, BUS, "Expenses:Transport 1.00 EUR", "Assets:Wallet -1.00 EUR"),
        entry(NEXT_LATE, FEAST, "Expenses:Food 2.00 EUR", "Assets:Wallet -2.00 EUR"),
    ]
)

# Beancount's balances of what is dated today or earlier;
# `test_balances_match_beancount_and_nothing_is_written` holds these to it.
BALANCES = {
    ("Assets:Wallet", "EUR"): Decimal("1378.875"),
    ("Assets:Coins", "BTC"): Decimal("0.00012345"),
    ("Assets:Broker", "VT"): Decimal("10"),
    ("Assets:Broker", "BRK.B"): Decimal("4"),
    ("Assets:Broker", "VANGUARD"): Decimal("2"),
}
WALLET = money("1378.875", "EUR")
# Accounts rows in screen order: the two display currencies come first.
FIRST_ACCOUNT_ROWS = ("Card", "Wallet", "Coins")


@pytest.fixture
def journal_text() -> str:
    return JOURNAL


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def balances(journal: str) -> dict[tuple[str, str], Decimal]:
    """Each asset account's balance per currency today; any error in the journal fails."""
    totals: dict[tuple[str, str], Decimal] = {}
    for transaction in transactions(journal):
        if transaction.date > DAY.isoformat():
            continue
        for account, number, currency in transaction.postings:
            if account.startswith("Assets:"):
                key = (account, currency)
                totals[key] = totals.get(key, Decimal()) + number
    return {key: total for key, total in totals.items() if total}


def assert_kept(journal: str) -> None:
    for block in KEPT:
        assert journal.count(block) == 1, block


def upcoming(day: date) -> str:
    return label("upcoming_day", date=format_date(day, "en"))


async def assert_untouched(app: Driver, before: str = JOURNAL) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    assert not list(app.folder.glob("backups/*"))


async def opened(app: Driver) -> None:
    await app.wait_for_text(WALLET)
    assert app.view._new_engine_used()


async def row_action(app: Driver, narration: str, action: str) -> None:
    """Edit or delete on the Transactions screen: the row's menu on the phone, its own button
    in the wide window.
    """
    await app.navigate("transactions")
    await app.wait_for_text(narration)
    if app.phone:
        await app.tap_text(narration)
        await app.tap_option(label(action))
    else:
        await app.tap_tooltip(label(action), index=ROWS.index(narration))


async def open_share_expense(app: Driver, amount: str) -> None:
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    await app.tap_text(label("source_account"))
    await app.tap_option("Broker (VT, BRK.B, VANGUARD)")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")


# What the screens show


async def test_balances_match_beancount_and_nothing_is_written(app: Driver) -> None:
    assert balances(JOURNAL) == BALANCES

    await opened(app)
    for (_account, currency), total in BALANCES.items():
        await app.wait_for_text(money(str(total), currency))

    await app.navigate("accounts")
    for (_account, currency), total in BALANCES.items():
        await app.wait_for_text(money(str(total), currency))
        await app.wait_for_text(label("currency_group", currency=currency))

    # The journal poll runs every five seconds; looking must never write.
    await app.pump(6000)
    await assert_untouched(app)


@pytest.mark.parametrize("screen", ["home", "transactions"])
async def test_days_after_today_are_listed_as_upcoming(app: Driver, screen: str) -> None:
    await opened(app)
    await app.navigate(screen)
    for day in (TOMORROW, NEXT_EARLY, NEXT_LATE):
        await app.wait_for_text(upcoming(day))
        assert await app.count(format_date(day, "en")) == 0
    await app.wait_for_text(format_date(DAY, "en"))
    assert await app.count(upcoming(DAY)) == 0
    # Amounts keep every decimal they were written with.
    await app.wait_for_text(money("-1.125", "EUR"))
    await assert_untouched(app)


async def test_reports_for_next_month_count_the_later_transactions(app: Driver) -> None:
    await opened(app)
    await app.navigate("reports")
    await app.wait_for_text(label("report_balances"))
    await app.tap_tooltip(label("budget_next"))

    await app.wait_for_text(money("3.00", "EUR"))
    # A percentage is a quotient, so it alone is rounded.
    await app.wait_for_text_containing("66.67%")
    await app.wait_for_text_containing("33.33%")
    await assert_untouched(app)


@pytest.mark.parametrize(
    ("narration", "posting"),
    [
        (CRUMBS, f"Groceries: {money('1.125', 'EUR')}"),
        (BUS, f"Transport: {money('1.00', 'EUR')}"),
    ],
    ids=["three-decimals", "later-date"],
)
async def test_a_transaction_the_form_cannot_hold_opens_details_only(
    app: Driver, narration: str, posting: str
) -> None:
    await opened(app)
    await row_action(app, narration, "details" if app.phone else "crud_edit")
    await app.wait_for_text(label("crud_transaction_readonly"))
    await app.wait_for_text(posting)
    assert await app.count(label("crud_save")) == 0
    await app.pump(500)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_transaction_readonly"))
    await assert_untouched(app)


# Saving


async def test_an_expense_in_a_share_code_is_saved_and_edited(app: Driver) -> None:
    await opened(app)
    await open_share_expense(app, "1.00")
    await app.tap_text(label("currency"))
    await app.tap_option("BRK.B")
    await app.tap_text(label("crud_save"))

    added = await app.wait_for_journal(lambda text: NEW in text, "the new expense")
    await app.wait_for_gone(label("crud_save"))
    assert added.startswith(JOURNAL.rstrip("\n")), "existing lines were changed"
    assert_kept(added)
    assert balances(added)[("Assets:Broker", "BRK.B")] == Decimal("3")
    await app.wait_for_text(money("3", "BRK.B"))

    await app.navigate("transactions")
    await app.wait_for_text(NEW)
    if app.phone:
        await app.tap_text(NEW)
        await app.tap_option(label("crud_edit"))
    else:
        # The new entry has the current time: it follows the later rows and leads today's.
        await app.tap_tooltip(label("crud_edit"), index=ROWS.index(CRUMBS))
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "2.00")
    await app.tap_text(label("crud_save"))

    edited = await app.wait_for_journal(lambda text: text != added, "the edited share expense")
    await app.wait_for_gone(label("crud_save"))
    assert_kept(edited)
    assert balances(edited)[("Assets:Broker", "BRK.B")] == Decimal("2")
    assert edited == added.replace("1.00 BRK.B", "2.00 BRK.B")


async def test_editing_an_ordinary_expense_keeps_options_queries_and_fractions(
    app: Driver,
) -> None:
    await opened(app)
    await row_action(app, BAKERY, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "130.00")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != JOURNAL, "the edited expense")
    await app.wait_for_gone(label("crud_save"))
    assert after == JOURNAL.replace("120.00 EUR", "130.00 EUR")
    assert_kept(after)
    transactions(after)


async def test_renaming_an_account_with_a_small_opening_balance_keeps_every_decimal(
    app: Driver,
) -> None:
    await opened(app)
    await app.navigate("accounts")
    await choose_action(app, "Coins", "crud_edit", index=FIRST_ACCOUNT_ROWS.index("Coins"))
    await app.wait_for_text("Assets:Coins")
    await retype(app, "Coins", "Savings coins")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != JOURNAL, "the renamed account")
    await app.wait_for_gone(label("crud_save"))
    assert after == JOURNAL.replace('name: "Coins"', 'name: "Savings coins"')
    await app.wait_for_text(money("0.00012345", "BTC"))


async def test_cancelling_a_share_expense_writes_nothing(app: Driver) -> None:
    await opened(app)
    await open_share_expense(app, "1.00")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app)


async def test_the_form_refuses_an_amount_with_three_decimals(app: Driver) -> None:
    await opened(app)
    await open_share_expense(app, "1.005")
    await app.tap_text(label("crud_save"))
    await app.wait_for_text(label("action_failed"))
    await assert_untouched(app)
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))
    assert await app.count(label("crud_save")) == 1


@pytest.mark.parametrize(
    ("typed", "saved"), [("EUR VT BRK.B", True), ("EUR.", False)], ids=["codes", "refused"]
)
async def test_journal_display_currencies_take_any_code(
    app: Driver, typed: str, saved: bool
) -> None:
    await opened(app)
    # The section has no key to scroll to: the field gets one before it is first drawn.
    app.view.operating_currencies.key = ft.ScrollKey("home-currencies")
    await app.navigate("settings")
    await app.wait_for_text(label("home_currencies_help"))
    await app.reveal("home-currencies")
    await retype(app, "EUR BTC", typed)
    # The first "Save changes" in Settings is the time zone's, above this section.
    await app.tap_text(label("crud_save"), index=1)

    if not saved:
        await app.wait_for_text_containing(label("error_currency_code"))
        await assert_untouched(app)
        return
    after = await app.wait_for_journal(lambda text: text != JOURNAL, "the display currencies")
    # The second code replaces the second line; a third one is appended to the file.
    changed = JOURNAL.replace('"operating_currency" "BTC"', '"operating_currency" "VT"')
    assert after == changed + '\noption "operating_currency" "BRK.B"\n'
    transactions(after)


# Refusals


@pytest.mark.parametrize("journal_opens", [False], ids=["refused"])
@pytest.mark.parametrize(
    ("journal_text", "option"),
    [
        (JOURNAL + f'\noption "{name}" "{value}"\n', name)
        for name, value in (("name_assets", "Actifs"), ("inferred_tolerance_default", "*:0.001"))
    ],
    ids=["renamed-group", "tolerance"],
)
async def test_any_other_option_is_refused_with_its_line_and_name(
    app: Driver, journal_text: str, option: str
) -> None:
    line = JOURNAL.count("\n") + 2
    await wait_for_refused_view(app, line, f'The option "{option}" is not supported.')
    await assert_untouched(app, journal_text)

    # Taken out outside the app: Reload data opens the journal.
    app.journal.write_text(JOURNAL, encoding="utf-8", newline="")
    await app.tap_text(label("reload"))
    await app.wait_for_text(WALLET, timeout=20)
    assert await app.count(label("refused_title")) == 0


@pytest.mark.parametrize(
    ("extra_preferences", "journal_opens"), [({NEW_ENGINE_KEY: "off"}, False)], ids=["switch-off"]
)
async def test_the_journal_opens_only_with_the_new_engine(app: Driver) -> None:
    await app.wait_for_text(label("refused_title"))
    refusal = app.view.journal.refusal.error
    line, reason = refusal.line, refusal.reason

    await set_new_engine(app, True)
    await app.navigate("home")
    await app.wait_for_text(WALLET)
    assert await app.count(label("refused_title")) == 0

    await set_new_engine(app, False)
    await wait_for_refused_view(app, line, reason)
    await assert_untouched(app)


# An exchange that differs from its total price only by Beancount's rounding

EXCHANGE = "\n".join(
    [
        'option "operating_currency" "UAH"\n',
        f"{OPENED} open Assets:Dollars USD\n"
        '  name: "Dollars"\n'
        f"{OPENED} open Assets:Hryvnia UAH\n"
        '  name: "Hryvnia"\n'
        f"{OPENED} open Equity:Opening-Balances\n",
        opening("Assets:Dollars", "40000", "USD"),
        entry(
            DAY, "Synthetic exchange", "Assets:Dollars -39151 USD @@ 490.56 UAH", "Assets:Hryvnia"
        ),
    ]
)


@pytest.mark.parametrize("journal_text", [EXCHANGE], ids=["exchange"])
async def test_an_exchange_that_differs_only_by_rounding_opens(app: Driver) -> None:
    received = balances(EXCHANGE)[("Assets:Hryvnia", "UAH")]
    assert received == Decimal("490.5599999999999999999999998")
    await app.wait_for_text(money("849", "USD"))
    await app.wait_for_text(money(str(received), "UAH"))
    await assert_untouched(app, EXCHANGE)
