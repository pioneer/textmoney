"""#140: amounts a `pad` fills in, driven through a real window in both layouts.

The journal is the synthetic one plus a Cash account that a `pad` fills up to a later balance
check: 100.00 on the check's day and 10.00 spent before it make 110.00. Only the new engine
opens `pad`. Each amount the screen shows is compared with what official Beancount computes.

Tap feedback and closing Details with Escape or Enter cannot be checked here.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.domain.ledger import UNUSED_PAD_REASON
from app.localization import date_input, format_date
from app.ui.finance import NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import BAKERY, CURRENCY, synthetic_journal, today
from ui_tests.test_in_place_saves import choose_action, retype, transaction_action
from ui_tests.test_main_flows import turn_on_beancount_features

pytestmark = pytest.mark.asyncio

SNACK = "Synthetic snack"
TITLE = label("kind_padding")
CALCULATED = label("padding_badge")


def ago(days: int) -> date:
    return today() - timedelta(days=days)


def route(source: str, target: str) -> str:
    return f"{source} → {target}"


OPENING_LABEL = label("kind_opening")
ADJUSTMENT_LABEL = label("kind_adjustment")

CASH = f'{ago(40)} open Assets:Cash {CURRENCY}\n  name: "Cash"\n'
# The comment is the user's: a save must keep it.
PAD = f"{ago(30)} pad Assets:Cash Equity:Opening-Balances ; filled in\n"
SNACK_ENTRY = (
    f'{ago(10)} * "{SNACK}"\n  Expenses:Food 10.00 {CURRENCY}\n  Assets:Cash -10.00 {CURRENCY}\n'
)
# Checks Cash at the start of its day, so it covers everything before it.
CHECK = f"{ago(5)} balance Assets:Cash 100.00 {CURRENCY}\n"


def padded_journal(*, pad: str = PAD, check: str = CHECK) -> str:
    return synthetic_journal() + "\n" + CASH + pad + "\n" + SNACK_ENTRY + "\n" + check


def reversed_and_category_journal() -> str:
    """Card holds more than its check, and Savings is filled from a category."""
    return (
        synthetic_journal()
        + f"\n{ago(40)} open Equity:Balance-Adjustments\n"
        + f'{ago(40)} open Assets:Savings {CURRENCY}\n  name: "Savings"\n'
        + f"{ago(30)} pad Assets:Card Equity:Balance-Adjustments\n"
        + f"{ago(30)} pad Assets:Savings Expenses:Transport\n"
        + f'\n{ago(10)} * "Synthetic pay"\n  Assets:Card 50.00 {CURRENCY}\n'
        + f"  Income:Salary -50.00 {CURRENCY}\n"
        + f"\n{ago(5)} balance Assets:Card 20.00 {CURRENCY}\n"
        + f"{ago(5)} balance Assets:Savings 25.00 {CURRENCY}\n"
    )


@pytest.fixture
def journal_text() -> str:
    return padded_journal()


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def filled_in(journal: str, account: str) -> Decimal:
    """What official Beancount adds to `account` for its pad; any error in the journal fails."""
    (amount,) = [
        number
        for transaction in transactions(journal)
        if transaction.narration.startswith("(Padding inserted")
        # The padded account comes first; the source follows with the opposite amount.
        for padded, number, _ in transaction.postings[:1]
        if padded == account
    ]
    return amount


def balance(journal: str, account: str) -> str:
    total = sum(
        (
            number
            for transaction in transactions(journal)
            for posted, number, _ in transaction.postings
            if posted == account
        ),
        Decimal(0),
    )
    return money(str(total), CURRENCY)


def line_of(text: str, wanted: str) -> int:
    return text.split("\n").index(wanted.rstrip("\n")) + 1


async def assert_untouched(app: Driver, before: str) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    assert not list(app.folder.glob("backups/*"))


async def open_transactions(app: Driver) -> None:
    await app.navigate("transactions")
    await app.wait_for_text(TITLE)


async def open_details(app: Driver) -> None:
    """The row's tap menu on the phone, its info button on the desktop."""
    await open_transactions(app)
    if app.phone:
        await app.tap_text(TITLE)
        await app.tap_option(label("details"))
    else:
        await app.tap_tooltip(label("details"))
    await app.wait_for_text_containing("calculated, not written in the file")
    await app.pump(500)


async def show_account_transactions(app: Driver, name: str, *, index: int) -> None:
    await app.navigate("accounts")
    await app.wait_for_text(name)
    if app.phone:
        await app.tap_text(name)
        await app.tap_option(label("show_operations"))
    else:
        await app.tap_tooltip(label("show_operations"), index=index)


# What the screens show


async def test_the_filled_in_amount_is_shown_as_calculated(app: Driver) -> None:
    before = app.journal_text()
    amount = filled_in(before, "Assets:Cash")
    assert amount == Decimal("110.00")
    shown = money(str(amount), CURRENCY)

    # Home's recent list, without a sign.
    for text in (TITLE, route(OPENING_LABEL, "Cash"), CALCULATED, shown):
        await app.wait_for_text(text)
    assert await app.count(CALCULATED) == 1

    await app.navigate("accounts")
    await app.wait_for_text(balance(before, "Assets:Cash"))
    await app.wait_for_text(balance(before, "Assets:Wallet"))

    # The account's own history lists it beside what was written.
    await show_account_transactions(app, "Cash", index=1)
    await app.wait_for_text(SNACK)
    await app.wait_for_gone(BAKERY)
    for text in (TITLE, CALCULATED, shown):
        await app.wait_for_text(text)
    await assert_untouched(app, before)


@pytest.mark.parametrize(
    "journal_text", [reversed_and_category_journal()], ids=["negative-and-category"]
)
async def test_a_negative_amount_and_a_category_source(app: Driver) -> None:
    before = app.journal_text()
    assert filled_in(before, "Assets:Card") == Decimal("-30.00")
    assert filled_in(before, "Assets:Savings") == Decimal("25.00")

    await open_transactions(app)
    # A negative amount reads from the account, again without a sign.
    await app.wait_for_text(route("Card", ADJUSTMENT_LABEL))
    await app.wait_for_text(money("30.00", CURRENCY))
    await app.wait_for_text(route("Transport", "Savings"))
    await app.wait_for_text(money("25.00", CURRENCY))
    assert await app.count(CALCULATED) == 2

    await app.navigate("accounts")
    await app.wait_for_text(balance(before, "Assets:Card"))
    await app.wait_for_text(balance(before, "Assets:Savings"))
    await assert_untouched(app, before)


# It cannot be edited or deleted


async def test_a_filled_in_amount_offers_only_details(app: Driver) -> None:
    before = app.journal_text()
    await app.wait_for_text(TITLE)
    if app.phone:
        await app.tap_text(TITLE)
    else:
        # Home rows keep their actions in an overflow menu.
        await app.tap_tooltip(f"Actions for {TITLE}")
    await app.wait_for_text(label("details"))
    assert await app.count(label("crud_edit")) == 0
    assert await app.count(label("crud_delete")) == 0
    await app.tap_option(label("details"))
    await app.wait_for_text_containing("calculated, not written in the file")
    await app.pump(500)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_cancel"))

    if not app.phone:
        # The Transactions screen has inline buttons: three written entries have both, and
        # the filled-in one has only the info button.
        await open_transactions(app)
        assert (await app.tester.find_by_tooltip(label("details"))).count == 1
        assert (await app.tester.find_by_tooltip(label("crud_edit"))).count == 3
        assert (await app.tester.find_by_tooltip(label("crud_delete"))).count == 3
    await assert_untouched(app, before)


async def test_details_say_where_the_amount_comes_from(app: Driver) -> None:
    # With Beancount features on, a written read-only entry would offer to edit its text.
    await turn_on_beancount_features(app)
    before = app.journal_text()
    explanation = label(
        "padding_details",
        pad_line=line_of(before, PAD),
        account="Cash",
        amount=money("100.00", CURRENCY),
        date=format_date(ago(5), "en"),
        balance_line=line_of(before, CHECK),
    )

    await open_details(app)

    await app.wait_for_text(explanation)
    await app.wait_for_text(f"{label('date')}: {format_date(ago(30), 'en')}")
    await app.wait_for_text(f"Cash: {money('110.00', CURRENCY)}")
    await app.wait_for_text(f"{OPENING_LABEL}: {money('-110.00', CURRENCY)}")
    assert await app.count(label("source_edit")) == 0
    assert await app.count(label("crud_save")) == 0
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(explanation)
    await assert_untouched(app, before)


# Saving other entries


async def test_other_entries_change_the_amount_but_not_the_pad_lines(app: Driver) -> None:
    before = app.journal_text()
    await app.wait_for_text(SNACK)

    await transaction_action(app, SNACK, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "35.00")
    await app.tap_text(label("crud_save"))
    edited = await app.wait_for_journal(lambda text: text != before, "the edited expense")
    await app.wait_for_gone(label("crud_save"))

    # Only the expense changed: the padding is recalculated, not written.
    assert edited == before.replace(SNACK_ENTRY, SNACK_ENTRY.replace("10.00", "35.00"))
    assert filled_in(edited, "Assets:Cash") == Decimal("135.00")
    await app.wait_for_text(money("135.00", CURRENCY))

    await transaction_action(app, SNACK, "crud_delete")
    await app.wait_for_text(label("crud_confirm_body"))
    await app.tap_text(label("crud_delete"))
    deleted = await app.wait_for_journal(lambda text: SNACK not in text, "the deletion")
    await app.wait_for_gone(label("crud_cancel"))

    assert deleted.count(PAD) == 1
    assert deleted.count(CHECK) == 1
    assert filled_in(deleted, "Assets:Cash") == Decimal("100.00")
    await app.wait_for_gone(money("135.00", CURRENCY))
    assert "135.00" not in deleted and "110.00" not in deleted


async def test_cancelling_an_edit_keeps_the_amount(app: Driver) -> None:
    before = app.journal_text()
    await transaction_action(app, SNACK, "crud_edit")
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "35.00")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))

    await app.wait_for_text(money("110.00", CURRENCY))
    await assert_untouched(app, before)


async def test_a_change_that_leaves_the_pad_with_nothing_to_fill_is_refused(app: Driver) -> None:
    before = app.journal_text()
    refusal = label("error_pad_unused", line=line_of(before, PAD))
    await app.navigate("accounts")
    await choose_action(app, "Cash", "crud_edit", index=1)
    await app.wait_for_text("Assets:Cash")
    # An opening balance of exactly what the check needs, dated before it.
    await retype(app, "0", "110.00")
    await retype(app, date_input(today(), "en"), date_input(ago(20), "en"))

    await app.tap_text(label("crud_save"))

    await app.wait_for_text(label("action_failed"))
    # A hint about reloading follows the message.
    await app.wait_for_text_containing(refusal)
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))
    # The form keeps what was typed.
    assert await app.count("110.00") == 1
    await assert_untouched(app, before)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await assert_untouched(app, before)


# Journals that stay refused


def two_pads_journal() -> str:
    second = f"{ago(20)} pad Assets:Cash Equity:Opening-Balances\n"
    return padded_journal(pad=PAD + second)


REFUSED = {
    # The fault is always at the first `pad` line.
    "no-later-check": padded_journal(check=""),
    "check-already-holds": padded_journal(check=CHECK.replace("100.00", "-10.00")),
    "second-pad-before-the-check": two_pads_journal(),
}


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize("journal_text", list(REFUSED.values()), ids=list(REFUSED))
async def test_a_pad_that_fills_nothing_is_refused_at_its_line(
    app: Driver, journal_text: str
) -> None:
    await app.wait_for_text_containing(UNUSED_PAD_REASON)
    await app.wait_for_text_containing(f"Line {line_of(journal_text, PAD)}")
    await app.wait_for_text(PAD.rstrip("\n"))
    await assert_untouched(app, journal_text)


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize("extra_preferences", [{NEW_ENGINE_KEY: "off"}], ids=["established"])
async def test_without_the_new_engine_a_pad_is_still_refused(app: Driver) -> None:
    before = padded_journal()
    await app.wait_for_text_containing(f"Line {line_of(before, PAD)}")
    await assert_untouched(app, before)
