"""#105: balance checks, driven through a real window in both layouts.

The journal is the synthetic one plus a credit card, two older expenses and a passing check of
Wallet. Only the new engine opens a journal with `balance` lines.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.localization import date_input, format_date, format_signed_amount
from app.ui.balance_checks import BALANCE_CHECK_AMOUNT_KEY, BALANCE_CHECK_DAY_KEY
from app.ui.finance import NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import CURRENCY, synthetic_journal, today

pytestmark = pytest.mark.asyncio

GROCERIES = "Synthetic groceries"
CARD_SPEND = "Synthetic card spend"
# Accounts rows in screen order: one currency card, names sorted.
ROWS = ("Card", "Credit", "Wallet")
# Wallet holds 1500.00 from its opening, 1470.00 after the groceries and 1350.00 after today.
NOW = "1350.00"


def ago(days: int) -> date:
    return today() - timedelta(days=days)


def check_line(days_ago: int, amount: str, account: str = "Assets:Wallet") -> str:
    return f"{ago(days_ago)} balance {account} {amount} {CURRENCY}\n"


# Dated five days ago, so it checks the end of the day before that.
PASSING = check_line(5, "1470.00")
OLDER = check_line(20, "1500.00")


def journal_with(*checks: str) -> str:
    return (
        synthetic_journal()
        + f'\n{ago(40)} open Liabilities:Credit {CURRENCY}\n  name: "Credit"\n'
        + f'\n{ago(10)} * "{GROCERIES}"\n  Expenses:Food 30.00 {CURRENCY}\n'
        + f"  Assets:Wallet -30.00 {CURRENCY}\n"
        + f'\n{ago(9)} * "{CARD_SPEND}"\n  Expenses:Food 50.00 {CURRENCY}\n'
        + f"  Liabilities:Credit -50.00 {CURRENCY}\n\n"
        + "".join(checks)
    )


@pytest.fixture
def journal_text() -> str:
    return journal_with(PASSING)


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def day_text(day: date) -> str:
    return format_date(day, "en")


def signed(difference: str) -> str:
    return format_signed_amount(Decimal(difference), "en", CURRENCY)


def differs(difference: str) -> str:
    return label("balance_check_difference", difference=signed(difference))


def passed_caption(end_of: date) -> str:
    return label("balance_check_passed_caption", date=day_text(end_of))


def failed_caption(end_of: date, difference: str) -> str:
    return label(
        "balance_check_failed_caption", date=day_text(end_of), difference=signed(difference)
    )


def failing_one(name: str, end_of: date, difference: str) -> str:
    return label(
        "balance_check_failing_one",
        name=name,
        date=day_text(end_of),
        difference=signed(difference),
    )


def calculated(amount: str) -> str:
    return label("balance_check_calculated", amount=money(amount, CURRENCY))


async def open_accounts(app: Driver) -> None:
    await app.navigate("accounts")
    await app.wait_for_text("Wallet")


async def open_check(app: Driver, name: str = "Wallet") -> None:
    """Open Check balance: the row's own button on desktop, its tap menu on the phone."""
    await open_accounts(app)
    if app.phone:
        await app.tap_text(name)
        await app.tap_option(label("balance_check_action"))
    else:
        await app.tap_tooltip(label("balance_check_action"), index=ROWS.index(name))
    await app.wait_for_text(label("balance_check_save"))
    # A dialog needs several frames to open.
    await app.pump(500)


async def type_day(app: Driver, day: date) -> None:
    await app.enter_text(BALANCE_CHECK_DAY_KEY, date_input(day, "en"))


async def type_amount(app: Driver, amount: str) -> None:
    await app.enter_text(BALANCE_CHECK_AMOUNT_KEY, amount)


async def cancel_dialog(app: Driver) -> None:
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("balance_check_save"))


async def save_check(app: Driver, before: str) -> str:
    await app.tap_text(label("balance_check_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the balance check")
    await app.wait_for_gone(label("balance_check_save"))
    return after


async def assert_untouched(app: Driver, before: str) -> None:
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()


async def assert_save_does_nothing(app: Driver, before: str) -> None:
    """Save check is disabled: tapping it neither writes nor closes the dialog."""
    await app.tap_text(label("balance_check_save"))
    await assert_untouched(app, before)
    assert await app.count(label("balance_check_save")) == 1


def appended(before: str, after: str) -> str:
    """The one line added to the journal; nothing before it may change."""
    assert after.startswith(before), "existing lines were changed"
    return after[len(before) :].strip() + "\n"


async def tap_earlier(app: Driver, action: str, *, row: int, rows: int) -> None:
    """Tap a button of an earlier check, newest first.

    The dialog is over the Accounts rows, which have Delete buttons too: its own are the last.
    """
    found = (await app.tester.find_by_tooltip(action)).count
    await app.tap_tooltip(action, index=found - rows + row)


# --- looking ------------------------------------------------------------------------------


async def test_the_account_and_the_dialog_show_the_last_check(app: Driver) -> None:
    before = app.journal_text()
    await open_accounts(app)
    await app.wait_for_text(passed_caption(ago(6)))
    await open_check(app)
    # Today is preselected, with the note about entries added later.
    await app.wait_for_text(calculated(NOW))
    await app.wait_for_text(label("balance_check_today_note"))
    await app.wait_for_text(label("balance_check_earlier"))
    await app.wait_for_text(label("balance_check_end_of", date=day_text(ago(6))))
    await app.wait_for_text(money("1470.00", CURRENCY))
    await cancel_dialog(app)
    await assert_untouched(app, before)


@pytest.mark.parametrize(
    "journal_text",
    [journal_with(*(check_line(days, "1500.00") for days in range(17, 24)))],
    ids=["seven-checks"],
)
async def test_earlier_checks_are_listed_five_at_a_time(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)

    def row(days: int) -> str:
        # A line dated `days` ago checks the end of the day before it.
        return label("balance_check_end_of", date=day_text(ago(days + 1)))

    await app.wait_for_text(row(17))
    await app.wait_for_text(row(21))
    assert await app.count(row(22)) == 0
    await app.tap_text(label("balance_check_more"))
    await app.wait_for_text(row(23))
    await app.wait_for_gone(label("balance_check_more"))
    await cancel_dialog(app)
    await assert_untouched(app, before)


# --- checking -----------------------------------------------------------------------------


async def test_a_matching_amount_saves_one_line_dated_the_next_day(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await type_amount(app, "1350")
    await app.wait_for_text(label("balance_check_matches"))
    after = await save_check(app, before)
    assert appended(before, after) == check_line(-1, NOW)
    # Official Beancount reads the file, so the new check holds there too.
    transactions(after)
    await app.wait_for_text(passed_caption(today()))


async def test_the_picked_day_sets_the_balance_and_the_line(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await app.wait_for_text(calculated(NOW))
    # The end of the day before the groceries.
    await type_day(app, ago(11))
    await app.wait_for_text(calculated("1500.00"))
    await app.wait_for_gone(label("balance_check_today_note"))
    await type_amount(app, "1500.00")
    await app.wait_for_text(label("balance_check_matches"))
    after = await save_check(app, before)
    assert appended(before, after) == check_line(10, "1500.00")
    transactions(after)


async def test_a_difference_blocks_saving_and_leads_to_the_transactions(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await type_amount(app, "1300.00")
    await app.wait_for_text(differs("-50.00"))
    await app.wait_for_text(label("balance_check_find"))
    await assert_save_does_nothing(app, before)

    await app.tap_text(label("balance_check_show_transactions"))
    await app.wait_for_gone(label("balance_check_save"))
    await app.wait_for_text(GROCERIES)
    # Only Wallet's transactions are listed.
    await app.wait_for_gone(CARD_SPEND)
    await assert_untouched(app, before)


async def test_a_day_or_amount_that_cannot_be_checked_is_explained(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await type_amount(app, "not a number")
    await app.wait_for_text(label("balance_check_amount"))
    await assert_save_does_nothing(app, before)

    await type_amount(app, NOW)
    await app.wait_for_gone(label("balance_check_amount"))
    # The day before the account opened.
    await type_day(app, ago(41))
    await app.wait_for_text(label("balance_check_date"))
    await assert_save_does_nothing(app, before)
    await cancel_dialog(app)


async def test_a_debt_is_typed_as_owed_and_written_below_zero(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app, "Credit")
    await app.wait_for_text(label("balance_check_actual_debt"))
    await app.wait_for_text(label("balance_check_calculated_debt", amount=money("50.00", CURRENCY)))
    await type_amount(app, "50")
    await app.wait_for_text(label("balance_check_matches"))
    after = await save_check(app, before)
    assert appended(before, after) == check_line(-1, "-50.00", "Liabilities:Credit")
    transactions(after)


# --- correcting and removing --------------------------------------------------------------


@pytest.mark.parametrize(
    "journal_text", [journal_with(check_line(5, "1400.00"))], ids=["a-wrong-check"]
)
async def test_checking_a_day_again_replaces_its_line(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await type_day(app, ago(6))
    await app.wait_for_text(label("balance_check_replaces", date=day_text(ago(6))))
    await type_amount(app, "1470.00")
    await app.wait_for_text(label("balance_check_matches"))
    after = await save_check(app, before)
    assert after == before.replace(check_line(5, "1400.00"), PASSING)
    transactions(after)
    await app.wait_for_text(passed_caption(ago(6)))
    await app.wait_for_gone(failing_one("Wallet", ago(6), "-70.00"))


@pytest.mark.parametrize("journal_text", [journal_with(OLDER, PASSING)], ids=["two-checks"])
async def test_changing_an_earlier_check_changes_only_its_line(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await tap_earlier(app, label("balance_check_change"), row=1, rows=2)
    await app.wait_for_text(label("balance_check_change_title", account="Wallet"))
    # The fields are filled from the check, so its day's balance shows.
    await app.wait_for_text(calculated("1500.00"))
    await app.wait_for_text(label("balance_check_matches"))
    await type_day(app, ago(25))
    after = await save_check(app, before)
    assert after == before.replace(OLDER, check_line(24, "1500.00"))
    transactions(after)


@pytest.mark.parametrize("journal_text", [journal_with(OLDER, PASSING)], ids=["two-checks"])
async def test_a_check_cannot_be_moved_onto_another_checks_day(app: Driver) -> None:
    before = app.journal_text()
    await open_check(app)
    await tap_earlier(app, label("balance_check_change"), row=1, rows=2)
    await app.wait_for_text(label("balance_check_change_title", account="Wallet"))
    await type_day(app, ago(6))
    await type_amount(app, "1470.00")
    await app.wait_for_text(label("balance_check_taken"))
    await assert_save_does_nothing(app, before)
    await cancel_dialog(app)


@pytest.mark.parametrize("journal_text", [journal_with(OLDER, PASSING)], ids=["two-checks"])
async def test_deleting_a_check_asks_first(app: Driver) -> None:
    before = app.journal_text()
    question = label("balance_check_delete", date=day_text(ago(6)))
    await open_check(app)

    await tap_earlier(app, label("crud_delete"), row=0, rows=2)
    await app.wait_for_text(question)
    await app.pump(500)
    # The confirmation's Cancel is above the dialog's.
    await app.tap_text(label("crud_cancel"), index=1)
    await app.wait_for_gone(question)
    await assert_untouched(app, before)

    await tap_earlier(app, label("crud_delete"), row=0, rows=2)
    await app.wait_for_text(question)
    await app.pump(500)
    await app.tap_text(label("crud_delete"))
    after = await app.wait_for_journal(lambda text: text != before, "the deleted check")
    # Deleting the last line leaves an empty one in its place.
    assert after.rstrip("\n") == before.replace(PASSING, "").rstrip("\n")
    transactions(after)
    # The confirmation closes; the dialog stays open and lists what is left.
    await app.wait_for_gone(question)
    await app.wait_for_gone(label("balance_check_end_of", date=day_text(ago(6))))
    await app.wait_for_text(label("balance_check_end_of", date=day_text(ago(21))))
    await cancel_dialog(app)
    await app.wait_for_text(passed_caption(ago(21)))


# --- failing checks -----------------------------------------------------------------------


async def edit_groceries(app: Driver, amount: str) -> str:
    """Change the older expense's amount on Home and return the saved journal."""
    before = app.journal_text()
    await app.navigate("home")
    await app.wait_for_text(GROCERIES)
    if app.phone:
        await app.tap_text(GROCERIES)
    else:
        await app.tap_tooltip(f"Actions for {GROCERIES}")
    await app.tap_option(label("crud_edit"))
    await app.wait_for_text(label("crud_save"))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    await app.tap_text(label("crud_save"))
    after = await app.wait_for_journal(lambda text: text != before, "the edited expense")
    await app.wait_for_gone(label("crud_save"))
    return after


async def test_an_edit_that_breaks_a_check_is_saved_and_reported_until_undone(
    app: Driver,
) -> None:
    before = app.journal_text()
    warning = failing_one("Wallet", ago(6), "+5.00")

    after = await edit_groceries(app, "35.00")
    # The expense changed; the check is kept as written.
    assert after == before.replace("30.00 EUR", "35.00 EUR")
    await app.wait_for_text(
        label(
            "saved_check_failed_one", name="Wallet", date=day_text(ago(6)), difference=signed("5")
        )
    )
    for screen in ("home", "accounts", "transactions", "settings"):
        await app.navigate(screen)
        await app.wait_for_text(warning)
    await app.navigate("accounts")
    await app.wait_for_text(failed_caption(ago(6), "+5.00"))

    assert await edit_groceries(app, "30.00") == before
    await app.wait_for_gone(warning)
    await app.navigate("accounts")
    await app.wait_for_text(passed_caption(ago(6)))


async def test_a_check_changed_elsewhere_shows_as_failing(app: Driver) -> None:
    await open_accounts(app)
    await app.wait_for_text(passed_caption(ago(6)))
    changed = app.journal_text().replace(PASSING, check_line(5, "1480.00"))
    app.journal.write_text(changed, encoding="utf-8", newline="")

    # The journal poll notices the change.
    await app.wait_for_text(failing_one("Wallet", ago(6), "+10.00"), timeout=30)
    await app.wait_for_text(failed_caption(ago(6), "+10.00"))
    assert app.journal_bytes() == changed.encode()


@pytest.mark.parametrize(
    "journal_text",
    [journal_with(check_line(5, "1480.00"), check_line(5, "1.00", "Expenses:Food"))],
    ids=["an-account-and-a-category"],
)
async def test_several_failing_checks_are_named_together(app: Driver) -> None:
    before = app.journal_text()
    await app.wait_for_text(label("balance_check_failing_many", names="Wallet, Groceries"))
    await assert_untouched(app, before)


@pytest.mark.parametrize("journal_opens", [False])
@pytest.mark.parametrize(
    "journal_text",
    [journal_with(check_line(50, "0.00"))],
    ids=["a-check-before-the-account-opens"],
)
async def test_a_malformed_check_keeps_the_journal_closed(app: Driver) -> None:
    before = app.journal_text()
    line = before.split("\n").index(check_line(50, "0.00").rstrip("\n")) + 1
    assert app.view.journal.refusal.error.line == line
    await assert_untouched(app, before)


@pytest.mark.parametrize("journal_text", [journal_with()], ids=["no-checks"])
@pytest.mark.parametrize("extra_preferences", [{NEW_ENGINE_KEY: "off"}], ids=["established-engine"])
async def test_without_the_new_engine_there_is_no_check_balance(app: Driver) -> None:
    before = app.journal_text()
    await open_accounts(app)
    if app.phone:
        await app.tap_text("Wallet")
        await app.wait_for_text(label("crud_edit"))
        assert await app.count(label("balance_check_action")) == 0
    else:
        assert (await app.tester.find_by_tooltip(label("show_operations"))).count == len(ROWS)
        assert (await app.tester.find_by_tooltip(label("balance_check_action"))).count == 0
    await assert_untouched(app, before)
