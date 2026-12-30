"""#138: journals that leave amounts out for Beancount to work out, driven through a real window.

The journal leaves an amount out in every way a form can then edit: the account line, the
category line, a currency, a number, a line worked out as zero, a transfer's source and an
opening balance's equity line. It also has an exchange whose price has no number. Official
Beancount is the oracle for the figures, and each save is compared with the whole file.
"""

from decimal import Decimal

import pytest

from app.ui.finance import (
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import today
from ui_tests.test_in_place_saves import choose_action, retype
from ui_tests.test_new_engine import UNBALANCED_REASON, set_new_engine, wait_for_refused_view

pytestmark = pytest.mark.asyncio

DAY = today()
MONTH = DAY.replace(day=1)
# Fixed days, so that neither the journal nor a line number depends on when the test runs.
OPENED = "2020-01-01"

HEADER = (
    'option "operating_currency" "EUR"\n'
    "\n"
    f"{OPENED} open Assets:Card EUR\n"
    '  name: "Card"\n'
    f"{OPENED} open Assets:Wallet EUR\n"
    '  name: "Wallet"\n'
    f"{OPENED} open Assets:Dollars USD\n"
    '  name: "Dollars"\n'
    f"{OPENED} open Equity:Opening-Balances\n"
    f"{OPENED} open Expenses:Food\n"
    '  name: "Groceries"\n'
    f"{OPENED} open Expenses:Transport\n"
    '  name: "Transport"\n'
    "\n"
    f'{MONTH} custom "budget" Expenses:Food "monthly" 1000.00 EUR\n'
)

PHARMACY = "Synthetic pharmacy"
BAKERY = "Synthetic bakery"
BUS = "Synthetic bus"
BEANS = "Synthetic beans"
SNACK = "Synthetic snack"
PICNIC = "Synthetic picnic"
TOP_UP = "Synthetic top up"
EXCHANGE = "Synthetic exchange"


def entry(narration: str, time: str, *lines: str) -> str:
    posted = "".join(f"  {line}\n" for line in lines)
    return f'{DAY} * "{narration}"\n  time: "{time}"\n{posted}'


OPENING = f'{OPENED} * "Opening balances"\n  Assets:Wallet 1500.00 EUR\n  Equity:Opening-Balances\n'
DOLLAR_OPENING = (
    f'{OPENED} * "Opening dollars"\n  Assets:Dollars 50.00 USD\n  Equity:Opening-Balances\n'
)
ENTRIES = {
    # Every amount written, to change beside the others.
    PHARMACY: entry(PHARMACY, "08:00", "Expenses:Food 30.00 EUR", "Assets:Wallet -30.00 EUR"),
    BAKERY: entry(BAKERY, "09:00", "Expenses:Food 120.00 EUR", "Assets:Wallet ; paid in cash"),
    BUS: entry(BUS, "10:00", "Expenses:Transport", "Assets:Wallet -15.00 EUR"),
    BEANS: entry(BEANS, "11:00", "Expenses:Food 4.50", "Assets:Wallet -4.50 EUR"),
    SNACK: entry(SNACK, "12:00", "Expenses:Food 6.00 EUR", "Assets:Wallet EUR"),
    PICNIC: entry(
        PICNIC, "13:00", "Expenses:Food 10.00 EUR", "Expenses:Transport", "Assets:Wallet -10.00 EUR"
    ),
    TOP_UP: entry(TOP_UP, "14:00", "Assets:Card 200.00 EUR", "Assets:Wallet"),
    EXCHANGE: entry(EXCHANGE, "15:00", "Assets:Dollars -10.00 USD @ EUR", "Assets:Card 9.20 EUR"),
}
JOURNAL = "\n".join([HEADER, OPENING, DOLLAR_OPENING, *ENTRIES.values()])

# The order of the day's rows on the Transactions screen.
NEWEST_FIRST = tuple(reversed(ENTRIES))

# Lines that leave something out, and how often the journal holds each.
LEFT_OUT_LINES = {
    "  Equity:Opening-Balances\n": 2,
    "  Assets:Wallet ; paid in cash\n": 1,
    "  Expenses:Transport\n": 2,
    "  Expenses:Food 4.50\n": 1,
    "  Assets:Wallet EUR\n": 1,
    "  Assets:Wallet\n": 1,
    "  Assets:Dollars -10.00 USD @ EUR\n": 1,
}

# What Beancount works out; `test_the_figures_match_beancounts` holds these to it.
BALANCES = {
    ("Assets:Card", "EUR"): Decimal("209.20"),
    ("Assets:Dollars", "USD"): Decimal("40.00"),
    ("Assets:Wallet", "EUR"): Decimal("1114.50"),
    ("Expenses:Food", "EUR"): Decimal("170.50"),
    ("Expenses:Transport", "EUR"): Decimal("15.00"),
}
WALLET = money("1114.50", "EUR")

# Accounts rows in screen order: cards by currency, names inside a card.
ACCOUNT_ROWS = ("Card", "Wallet", "Dollars")


@pytest.fixture
def journal_text() -> str:
    return JOURNAL


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def assert_left_out_lines(journal: str, *written: str) -> None:
    """Each line still left out is as written; each of `written` has one occurrence fewer."""
    text = "\n" + journal
    for line, expected in LEFT_OUT_LINES.items():
        assert text.count("\n" + line) == expected - written.count(line), line


def beancount_balances(journal: str) -> dict[tuple[str, str], Decimal]:
    """Each account's balance per currency; any error in the journal fails the test."""
    totals: dict[tuple[str, str], Decimal] = {}
    for transaction in transactions(journal):
        for account, number, currency in transaction.postings:
            key = (account, currency)
            totals[key] = totals.get(key, Decimal()) + number
    return totals


def backups(app: Driver) -> list[bytes]:
    return [path.read_bytes() for path in app.folder.glob("backups/*")]


async def assert_untouched(app: Driver, before: str = JOURNAL) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    assert backups(app) == []


async def saved(app: Driver, before: str) -> str:
    """Wait for a save to reach the file and close its form."""
    after = await app.wait_for_journal(lambda text: text != before, "the save")
    await app.wait_for_gone(label("crud_cancel"))
    assert backups(app) == [before.encode()]
    return after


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
        await app.tap_tooltip(label(action), index=NEWEST_FIRST.index(narration))


async def edit(app: Driver, narration: str) -> None:
    await row_action(app, narration, "crud_edit")
    await app.wait_for_text(label("crud_save"))


async def test_the_figures_match_beancounts(app: Driver) -> None:
    computed = beancount_balances(JOURNAL)
    assert {key: computed[key] for key in BALANCES} == BALANCES

    await opened(app)
    await app.wait_for_text(money("209.20", "EUR"))
    await app.wait_for_text(money("40.00", "USD"))

    await app.navigate("accounts")
    for balance in (WALLET, money("209.20", "EUR"), money("40.00", "USD")):
        await app.wait_for_text(balance)

    await app.navigate("transactions")
    for narration in ENTRIES:
        await app.wait_for_text(narration)
    for amount in ("-30.00", "-120.00", "-15.00", "-4.50", "-6.00", "-10.00"):
        await app.wait_for_text(money(amount, "EUR"))

    await app.navigate("budgets")
    await app.wait_for_text(f"{label('budget_actual')}: 170.50 EUR")
    await app.wait_for_text(f"{label('budget_remaining')}: 829.50 EUR")

    await app.navigate("reports")
    await app.wait_for_text_containing(money("170.50", "EUR"))
    await app.wait_for_text_containing(money("15.00", "EUR"))

    # The journal poll runs every five seconds; looking must never write.
    await app.pump(6000)
    await assert_untouched(app)


async def test_adding_an_expense_keeps_the_amounts_left_out(app: Driver) -> None:
    await opened(app)
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic coffee")
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "4.00")
    await app.tap_text(label("source_account"))
    await app.tap_option("Wallet (EUR)")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))

    after = await saved(app, JOURNAL)
    assert after.startswith(JOURNAL), "existing lines were changed"
    assert_left_out_lines(after)
    assert beancount_balances(after)[("Assets:Wallet", "EUR")] == Decimal("1110.50")
    await app.wait_for_text(money("1110.50", "EUR"))


async def test_editing_another_transaction_keeps_the_amounts_left_out(app: Driver) -> None:
    await opened(app)
    await edit(app, PHARMACY)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "35.00")
    await app.tap_text(label("crud_save"))

    after = await saved(app, JOURNAL)
    changed = ENTRIES[PHARMACY].replace("30.00", "35.00")
    assert after == JOURNAL.replace(ENTRIES[PHARMACY], changed)
    assert_left_out_lines(after)
    await app.wait_for_text(money("-35.00", "EUR"))


# Each left-out shape: the amount typed, the entry as saved and the lines that got written.
EDITS = {
    "account-line": (
        BAKERY,
        "125.00",
        entry(
            BAKERY,
            "09:00",
            "Expenses:Food 125.00 EUR",
            "Assets:Wallet -125.00 EUR ; paid in cash",
        ),
        ("  Assets:Wallet ; paid in cash\n",),
    ),
    "category-line": (
        BUS,
        "18.00",
        entry(BUS, "10:00", "Expenses:Transport 18.00 EUR", "Assets:Wallet -18.00 EUR"),
        ("  Expenses:Transport\n",),
    ),
    "currency": (
        BEANS,
        "5.50",
        entry(BEANS, "11:00", "Expenses:Food 5.50 EUR", "Assets:Wallet -5.50 EUR"),
        ("  Expenses:Food 4.50\n",),
    ),
    "number": (
        SNACK,
        "7.00",
        entry(SNACK, "12:00", "Expenses:Food 7.00 EUR", "Assets:Wallet -7.00 EUR"),
        ("  Assets:Wallet EUR\n",),
    ),
    # The line worked out as zero is not one the form knows, so it stays as written.
    "zero-line": (
        PICNIC,
        "11.00",
        entry(
            PICNIC,
            "13:00",
            "Expenses:Food 11.00 EUR",
            "Expenses:Transport",
            "Assets:Wallet -11.00 EUR",
        ),
        (),
    ),
    "transfer-source": (
        TOP_UP,
        "210.00",
        entry(TOP_UP, "14:00", "Assets:Card 210.00 EUR", "Assets:Wallet -210.00 EUR"),
        ("  Assets:Wallet\n",),
    ),
}


@pytest.mark.parametrize(("narration", "amount", "changed", "written"), EDITS.values(), ids=EDITS)
async def test_editing_a_left_out_transaction_writes_its_amounts(
    app: Driver, narration: str, amount: str, changed: str, written: tuple[str, ...]
) -> None:
    await opened(app)
    await edit(app, narration)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    await app.tap_text(label("crud_save"))

    after = await saved(app, JOURNAL)
    assert after == JOURNAL.replace(ENTRIES[narration], changed)
    assert_left_out_lines(after, *written)
    transactions(after)  # Official Beancount accepts the whole file.
    sign = "" if narration == TOP_UP else "-"
    await app.wait_for_text(money(f"{sign}{amount}", "EUR"))


async def test_changing_only_the_description_still_writes_the_amounts(app: Driver) -> None:
    await opened(app)
    await edit(app, BAKERY)
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic pastry")
    await app.tap_text(label("crud_save"))

    after = await saved(app, JOURNAL)
    changed = (
        ENTRIES[BAKERY]
        .replace(BAKERY, "Synthetic pastry")
        .replace("Assets:Wallet ;", "Assets:Wallet -120.00 EUR ;")
    )
    assert after == JOURNAL.replace(ENTRIES[BAKERY], changed)
    assert beancount_balances(after) == beancount_balances(JOURNAL)
    await app.wait_for_text("Synthetic pastry")


async def test_editing_a_left_out_opening_balance_writes_its_equity_line(app: Driver) -> None:
    await opened(app)
    await app.navigate("accounts")
    await choose_action(app, "Wallet", "crud_edit", index=ACCOUNT_ROWS.index("Wallet"))
    await app.wait_for_text("Assets:Wallet")
    await retype(app, "1500.00", "1600.00")
    await app.tap_text(label("crud_save"))

    after = await saved(app, JOURNAL)
    changed = OPENING.replace("1500.00", "1600.00").replace(
        "Equity:Opening-Balances\n", "Equity:Opening-Balances -1600.00 EUR\n"
    )
    assert after == JOURNAL.replace(OPENING, changed)
    assert beancount_balances(after)[("Assets:Wallet", "EUR")] == Decimal("1214.50")
    await app.wait_for_text(money("1214.50", "EUR"))


async def test_cancelling_an_edit_leaves_the_amounts_left_out(app: Driver) -> None:
    await opened(app)
    await edit(app, BAKERY)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "125.00")
    await app.tap_text(label("crud_cancel"))

    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app)
    await app.wait_for_text(money("-120.00", "EUR"))


async def test_deleting_a_left_out_transaction_can_be_cancelled_or_confirmed(app: Driver) -> None:
    await opened(app)
    await row_action(app, BUS, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_confirm_body"))
    await assert_untouched(app)

    await row_action(app, BUS, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_delete"))
    after = await app.wait_for_journal(lambda text: BUS not in text, "the deletion")
    await app.wait_for_gone(BUS)

    assert after == JOURNAL.replace(ENTRIES[BUS], "\n")
    assert_left_out_lines(after, "  Expenses:Transport\n")
    transactions(after)
    assert backups(app) == [JOURNAL.encode()]


@pytest.mark.parametrize(
    ("extra_preferences", "journal_opens"), [({NEW_ENGINE_KEY: "off"}, False)], ids=["switch-off"]
)
async def test_the_journal_opens_only_with_the_new_engine(app: Driver) -> None:
    await app.wait_for_text(label("refused_title"))
    refusal = app.view.journal.refusal.error
    line, reason = refusal.line, refusal.reason

    # Settings is refreshed by the five-second journal check; the switch must still work after.
    await app.navigate("settings")
    await app.pump(6000)
    await set_new_engine(app, True)
    await app.navigate("home")
    await app.wait_for_text(WALLET)
    assert await app.count(label("refused_title")) == 0

    await set_new_engine(app, False)
    await wait_for_refused_view(app, line, reason)
    await assert_untouched(app)


UNWORKABLE = "A left-out amount cannot be worked out from the other postings."
REFUSED = {
    "two-lines-without-an-amount": (("Expenses:Food", "Assets:Wallet"), UNWORKABLE),
    "price-and-line-without-a-number": (("Assets:Dollars 10 USD @ EUR", "Assets:Card"), UNWORKABLE),
    "cost": (
        ("Expenses:Food 1 EUR {2 USD}", "Assets:Wallet"),
        "Posting inference and cost lots require the official engine.",
    ),
    "several-currencies": (
        ("Expenses:Food", "Assets:Wallet -1.00 EUR", "Assets:Dollars -2.00 USD"),
        UNBALANCED_REASON,
    ),
}


def with_faulty_entry(lines: tuple[str, ...]) -> tuple[str, int]:
    """The journal with one more transaction, and the line that transaction starts on."""
    return JOURNAL + "\n" + entry("Synthetic fault", "16:00", *lines), JOURNAL.count("\n") + 2


@pytest.mark.parametrize("journal_opens", [False], ids=["refused"])
@pytest.mark.parametrize(
    ("journal_text", "line", "reason"),
    [(*with_faulty_entry(lines), reason) for lines, reason in REFUSED.values()],
    ids=REFUSED,
)
async def test_an_amount_that_cannot_be_worked_out_is_refused_at_its_line(
    app: Driver, journal_text: str, line: int, reason: str
) -> None:
    assert app.view._new_engine_used()
    await wait_for_refused_view(app, line, reason)
    await app.wait_for_text(f'{DAY} * "Synthetic fault"')
    await assert_untouched(app, journal_text)
