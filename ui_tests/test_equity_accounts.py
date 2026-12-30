"""#142: other equity accounts, driven through a real window in both layouts.

The journal is the synthetic one plus `Equity:Retained` and `Equity:Transfers`: money moved in
and out of Wallet, a closing entry against Salary, one entry with three postings, a `pad` from
an equity account and a `close`. TextMoney's own two equity accounts declare EUR. Only the new
engine opens it.

Tap feedback, closing Details with Escape or Enter and Android Back cannot be checked here.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.domain.ledger import CLOSED_REASON
from app.localization import format_date, format_signed_amount
from app.ui.finance import (
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CURRENCY_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import BAKERY, BAKERY_AMOUNT, CURRENCY, synthetic_journal, today
from ui_tests.test_in_place_saves import retype, transaction_action
from ui_tests.test_padding import balance, line_of, route

pytestmark = pytest.mark.asyncio

DEPOSIT = "Synthetic deposit"
WITHDRAWAL = "Synthetic withdrawal"
SALARY = "Synthetic salary"
CLOSING = "Synthetic closing"
SPLIT = "Synthetic owner share"
NEW = "Synthetic coffee"
ADJUSTED = "Synthetic correction"
RETAINED = "Retained earnings"

OPENED = today() - timedelta(days=40)
RETAINED_OPEN = f'{OPENED} open Equity:Retained\n  name: "{RETAINED}"\n  note: "kept by the user"\n'
TRANSFERS_OPEN = f"{OPENED} open Equity:Transfers {CURRENCY} ; between own books\n"
OPENING_OPEN = f"{OPENED} open Equity:Opening-Balances {CURRENCY}\n"
ADJUSTMENTS_OPEN = f"{OPENED} open Equity:Balance-Adjustments {CURRENCY}\n"
# The closing day itself still counts as open, so today's closing entry is allowed.
RETAINED_CLOSE = f"{today()} close Equity:Retained\n"
# Accounts rows in screen order: a card per currency, names inside a card.
ACCOUNT_ROWS = (
    ("Bank", "EUR"),
    ("Card", "EUR"),
    ("Cash", "EUR"),
    ("Savings", "EUR"),
    ("Wallet", "EUR"),
    ("Bank", "USD"),
    ("Dollars", "USD"),
)


def ago(days: int) -> date:
    return today() - timedelta(days=days)


def entry(day: date, narration: str, *postings: tuple[str, str]) -> str:
    lines = "".join(f"  {account} {amount} {CURRENCY}\n" for account, amount in postings)
    return f'{day} * "{narration}"\n  time: "10:00"\n{lines}'


DEPOSIT_ENTRY = entry(ago(3), DEPOSIT, ("Assets:Wallet", "100.00"), ("Equity:Transfers", "-100.00"))
WITHDRAWAL_ENTRY = entry(
    ago(2), WITHDRAWAL, ("Assets:Wallet", "-40.00"), ("Equity:Retained", "40.00")
)
CLOSING_ENTRY = entry(today(), CLOSING, ("Income:Salary", "200.00"), ("Equity:Retained", "-200.00"))
SPLIT_ENTRY = entry(
    today(),
    SPLIT,
    ("Assets:Wallet", "-100.00"),
    ("Expenses:Food", "60.00"),
    ("Equity:Transfers", "40.00"),
)
# What no save may rewrite.
EQUITY_BLOCKS = (
    RETAINED_OPEN,
    TRANSFERS_OPEN,
    OPENING_OPEN,
    ADJUSTMENTS_OPEN,
    DEPOSIT_ENTRY,
    WITHDRAWAL_ENTRY,
    CLOSING_ENTRY,
    SPLIT_ENTRY,
    RETAINED_CLOSE,
)


def equity_journal() -> str:
    accounts = "".join(
        f'{OPENED} open {account}\n  name: "{name}"\n'
        for account, name in (
            (f"Assets:Bank {CURRENCY},USD", "Bank"),
            (f"Assets:Cash {CURRENCY}", "Cash"),
            (f"Assets:Savings {CURRENCY}", "Savings"),
            ("Assets:Dollars USD", "Dollars"),
        )
    )
    entries = "\n".join(
        [
            DEPOSIT_ENTRY,
            WITHDRAWAL_ENTRY,
            entry(today(), SALARY, ("Assets:Card", "500.00"), ("Income:Salary", "-500.00")),
            CLOSING_ENTRY,
            SPLIT_ENTRY,
        ]
    )
    base = synthetic_journal().replace(
        f"{OPENED} open Equity:Opening-Balances\n", OPENING_OPEN + ADJUSTMENTS_OPEN
    )
    return (
        base
        + "\n"
        + accounts
        + RETAINED_OPEN
        + TRANSFERS_OPEN
        + f"\n{entries}\n"
        + f"{ago(30)} pad Assets:Savings Equity:Transfers\n"
        + f"{ago(5)} balance Assets:Savings 25.00 {CURRENCY}\n"
        + RETAINED_CLOSE
    )


@pytest.fixture
def journal_text() -> str:
    return equity_journal()


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def assert_equity_kept(journal: str) -> None:
    for block in EQUITY_BLOCKS:
        assert journal.count(block) == 1, block


async def assert_untouched(app: Driver, before: str) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    assert not list(app.folder.glob("backups/*"))


async def open_transactions(app: Driver) -> None:
    await app.navigate("transactions")
    await app.wait_for_text(DEPOSIT)


async def entry_action(app: Driver, narration: str, action: str) -> None:
    """Edit or delete a row: from Home on desktop, from Transactions on the phone."""
    if app.phone:
        # Seven accounts push Home's recent list below the fold, where taps miss.
        await app.navigate("transactions")
    await transaction_action(app, narration, action)


async def account_row_action(app: Driver, name: str, currency: str, action: str) -> None:
    """Use one Accounts row's action: its own button on desktop, its tap menu on the phone."""
    await app.navigate("accounts")
    await app.wait_for_text(name)
    if app.phone:
        listed = [code for row, code in ACCOUNT_ROWS if row == name]
        await app.tap_text(name, index=listed.index(currency))
        await app.tap_option(label(action))
    else:
        await app.tap_tooltip(label(action), index=ACCOUNT_ROWS.index((name, currency)))


async def open_money_received(app: Driver, account: str) -> None:
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.tap_text("+")
    await app.wait_for_text(label("income_category"))
    await app.tap_text(label("destination_account"))
    await app.tap_option(account)


async def choose_adjustment(app: Driver) -> None:
    await app.tap_text(label("transaction_advanced"))
    await app.wait_for_text(label("special_receipt"))
    await app.pump(500)
    await app.tap_text(label("special_receipt"))
    await app.tap_option(label("kind_adjustment"))
    await app.wait_for_gone(label("income_category"))


async def assert_refused_currency(app: Driver, before: str) -> None:
    """The dialog explains the refusal, the editor stays for a correction, nothing is written."""
    await app.tap_text(label("crud_save"))
    await app.wait_for_text(label("action_failed"))
    await app.wait_for_text_containing(label("error_currency_mismatch"))
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))
    assert await app.count(label("crud_save")) == 1
    await assert_untouched(app, before)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


# What the screens show


async def test_balances_match_beancount(app: Driver) -> None:
    before = app.journal_text()
    # Official Beancount reads it without errors; the figures are its balances.
    assert balance(before, "Assets:Wallet") == money("1340.00", CURRENCY)
    await app.wait_for_text(balance(before, "Assets:Wallet"))

    await app.navigate("accounts")
    for account in ("Assets:Wallet", "Assets:Card", "Assets:Savings"):
        await app.wait_for_text(balance(before, account))
    # Equity accounts are no items of their own.
    for name in (RETAINED, "Transfers"):
        assert await app.count(name) == 0
    await assert_untouched(app, before)


async def test_the_list_names_the_equity_account_in_each_route(app: Driver) -> None:
    before = app.journal_text()
    await open_transactions(app)
    for text in (
        route("Transfers", "Wallet"),
        route("Wallet", RETAINED),
        route(RETAINED, "Salary"),
        # The amount a `pad` from an equity account fills in.
        route("Transfers", "Savings"),
        label("multiple_postings"),
    ):
        await app.wait_for_text(text)
    # Only TextMoney's own entry reads as an opening balance.
    assert await app.count(route(label("kind_opening"), "Wallet")) == 1
    assert await app.count_containing(label("kind_opening")) == 1
    # Shown like transfers, without a sign.
    for amount in ("100.00", "40.00", "200.00", "25.00"):
        assert await app.count(money(amount, CURRENCY)) >= 1, amount
    for amount in ("-40.00", "-200.00"):
        assert await app.count(money(amount, CURRENCY)) == 0, amount
    await assert_untouched(app, before)


async def test_the_history_of_an_account_has_its_equity_transactions(app: Driver) -> None:
    before = app.journal_text()
    await account_row_action(app, "Wallet", CURRENCY, "show_operations")
    for text in (DEPOSIT, WITHDRAWAL, SPLIT, route("Transfers", "Wallet")):
        await app.wait_for_text(text)
    # The closing entry and the salary never touch Wallet.
    await app.wait_for_gone(SALARY)
    assert await app.count(CLOSING) == 0
    await assert_untouched(app, before)


async def test_details_name_both_sides_of_a_read_only_transaction(app: Driver) -> None:
    before = app.journal_text()
    await open_transactions(app)
    if app.phone:
        await app.tap_text(CLOSING)
        await app.tap_option(label("details"))
    else:
        # Today's three entries lead the list, the closing entry in the middle of them.
        await app.tap_tooltip(label("crud_edit"), index=1)
    await app.wait_for_text(label("crud_transaction_readonly"))
    await app.wait_for_text(f"{RETAINED}: {money('-200.00', CURRENCY)}")
    await app.wait_for_text(f"Salary: {money('200.00', CURRENCY)}")
    assert await app.count(label("crud_save")) == 0
    await app.pump(500)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_transaction_readonly"))
    await assert_untouched(app, before)


async def test_deleting_a_transaction_with_an_equity_account_is_not_possible(
    app: Driver,
) -> None:
    before = app.journal_text()
    await open_transactions(app)
    if app.phone:
        # The menu lists Delete switched off, so tapping it does nothing.
        await app.tap_text(CLOSING)
        await app.tap_option(label("crud_delete"))
        await app.pump(500)
        assert await app.count(label("details")) == 1
        assert await app.count(label("crud_confirm_body")) == 0
    else:
        # Wide list rows keep the button on every read-only transaction: it explains why not.
        await app.tap_tooltip(label("crud_delete"), index=1)
        await app.wait_for_text(label("action_failed"))
        await app.wait_for_text_containing("remain read-only")
        assert await app.count(label("crud_confirm_body")) == 0
        await app.tap_text(label("keep_editing"))
        await app.wait_for_gone(label("action_failed"))
    await assert_untouched(app, before)


async def test_reports_and_budgets_count_categories_and_not_equity(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("reports")
    await app.wait_for_text(label("report_balances"))
    # 500.00 of salary less the closing entry's 200.00; 120.00 and 60.00 spent. The equity
    # lines of those entries are in neither.
    await app.wait_for_text(money("300.00", CURRENCY))
    await app.wait_for_text(money("180.00", CURRENCY))
    for amount in ("220.00", "-220.00"):
        assert await app.count(money(amount, CURRENCY)) == 0

    await app.navigate("budgets")
    await app.wait_for_text(f"{label('budget_actual')}: 180.00 {CURRENCY}")
    await assert_untouched(app, before)


def failing_check_journal() -> str:
    # At the start of yesterday only the withdrawal's 40.00 was on the account.
    return equity_journal() + f"{ago(1)} balance Equity:Retained 7.00 {CURRENCY}\n"


@pytest.mark.parametrize("journal_text", [failing_check_journal()], ids=["failing-check"])
async def test_a_failing_check_on_an_equity_account_names_it(app: Driver) -> None:
    before = app.journal_text()
    warning = label(
        "balance_check_failing_one",
        name=RETAINED,
        date=format_date(ago(2), "en"),
        difference=format_signed_amount(Decimal("-33.00"), "en", CURRENCY),
    )
    await app.wait_for_text(warning)
    await assert_untouched(app, before)


# Saving other entries


async def test_new_edited_and_deleted_entries_leave_equity_lines_alone(app: Driver) -> None:
    before = app.journal_text()
    await entry_action(app, BAKERY, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "130.00")
    await app.tap_text(label("crud_save"))
    edited = await app.wait_for_journal(lambda text: text != before, "the edited expense")
    await app.wait_for_gone(label("crud_save"))
    assert edited == before.replace(BAKERY_AMOUNT, "130.00")

    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "4.00")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Card ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))
    added = await app.wait_for_journal(lambda text: NEW in text, "the new expense")
    await app.wait_for_gone(label("crud_save"))
    assert_equity_kept(added)
    assert len(transactions(added)) == len(transactions(edited)) + 1

    await entry_action(app, NEW, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_delete"))
    deleted = await app.wait_for_journal(lambda text: NEW not in text, "the deletion")
    await app.wait_for_gone(label("crud_cancel"))
    assert_equity_kept(deleted)
    transactions(deleted)


# TextMoney's own two equity accounts, declaring a currency


async def test_an_opening_balance_in_the_declared_currency_is_saved(app: Driver) -> None:
    before = app.journal_text()
    await account_row_action(app, "Cash", CURRENCY, "crud_edit")
    await app.wait_for_text("Assets:Cash")
    await retype(app, "0", "50.00")
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the opening balance")
    await app.wait_for_gone(label("crud_save"))

    assert_equity_kept(after)
    assert len(transactions(after)) == len(transactions(before)) + 1
    assert balance(after, "Assets:Cash") == money("50.00", CURRENCY)


async def test_an_opening_balance_in_another_currency_is_refused(app: Driver) -> None:
    before = app.journal_text()
    await account_row_action(app, "Dollars", "USD", "crud_edit")
    await app.wait_for_text("Assets:Dollars")
    await retype(app, "0", "10.00")
    await assert_refused_currency(app, before)


async def test_a_balance_adjustment_in_the_declared_currency_is_saved(app: Driver) -> None:
    before = app.journal_text()
    await open_money_received(app, f"Card ({CURRENCY})")
    await choose_adjustment(app)
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, ADJUSTED)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "5.00")
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: ADJUSTED in text, "the adjustment")
    await app.wait_for_gone(label("crud_save"))

    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    assert_equity_kept(after)
    added = next(item for item in transactions(after) if item.narration == ADJUSTED)
    assert {(account, currency) for account, _, currency in added.postings} == {
        ("Assets:Card", CURRENCY),
        ("Equity:Balance-Adjustments", CURRENCY),
    }


async def test_a_balance_adjustment_in_another_currency_is_refused(app: Driver) -> None:
    before = app.journal_text()
    await open_money_received(app, "Dollars (USD)")
    await choose_adjustment(app)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "5.00")
    await assert_refused_currency(app, before)


async def test_an_adjustment_offers_only_the_currencies_its_account_takes(app: Driver) -> None:
    before = app.journal_text()
    await open_money_received(app, f"Bank ({CURRENCY}, USD)")

    async def offered(code: str) -> int:
        await app.tap_text(label("currency"))
        await app.pump(500)
        found = await app.count(code)
        await app.tap_option(CURRENCY)
        return found

    # A salary can arrive in either currency of the account.
    assert await offered("USD")
    await choose_adjustment(app)
    assert (await app.tester.find_by_key(TRANSACTION_CURRENCY_KEY)).count == 1
    assert not await offered("USD")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


# Journals that stay refused


def foreign_currency_journal() -> str:
    return equity_journal() + (
        f'{today()} * "{NEW}"\n  Assets:Bank 1.00 USD\n  Equity:Transfers -1.00 USD\n'
    )


def closed_equity_journal() -> str:
    tomorrow = today() + timedelta(days=1)
    return equity_journal() + entry(
        tomorrow, NEW, ("Assets:Wallet", "1.00"), ("Equity:Retained", "-1.00")
    )


REFUSED = {
    "currency-not-declared": (foreign_currency_journal(), label("error_currency_mismatch")),
    "transaction-after-close": (closed_equity_journal(), CLOSED_REASON),
}


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize(("journal_text", "reason"), list(REFUSED.values()), ids=list(REFUSED))
async def test_a_refused_journal_names_the_line_and_the_reason(
    app: Driver, journal_text: str, reason: str
) -> None:
    faulty = next(line for line in journal_text.split("\n") if line.endswith(f'* "{NEW}"'))
    await app.wait_for_text_containing(reason)
    await app.wait_for_text_containing(f"Line {line_of(journal_text, faulty)}")
    await app.wait_for_text(faulty)
    await assert_untouched(app, journal_text)


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize("extra_preferences", [{NEW_ENGINE_KEY: "off"}], ids=["established"])
async def test_without_the_new_engine_these_accounts_are_still_refused(app: Driver) -> None:
    # The established reader stops at the first equity account that declares a currency.
    await app.wait_for_text_containing(f"Line {line_of(equity_journal(), OPENING_OPEN)}")
    await assert_untouched(app, equity_journal())
