"""#113: one income split between several income categories, driven through a real window.

The journal is the synthetic one plus a second income category, the default fee category and a
split payment written by hand in plain Beancount: 2950 arrives after a 50 fee, as salary 2500
and a bonus of 500. The form tests enter the same figures as a new payment.
"""

from decimal import Decimal

import flet as ft
import pytest

from app.domain.ledger import BANK_FEES
from app.ui.expense_lines import split_amount_key
from app.ui.finance import (
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
    TRANSACTION_FEE_KEY,
)
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import (
    BAKERY,
    BAKERY_AMOUNT,
    CURRENCY,
    OPENING_BALANCE,
    synthetic_journal,
    today,
)

pytestmark = pytest.mark.asyncio

PAY = "Synthetic pay"
NEW_PAY = "Synthetic new pay"
SALARY = "Income:Salary"
BONUS = "Income:Bonus"
POLL_SECONDS = 6


@pytest.fixture
def journal_text() -> str:
    opened = synthetic_journal().split("\n")[2].split()[0]
    return (
        synthetic_journal()
        + f'\n{opened} open {BONUS}\n  name: "Bonus"\n'
        + f'{opened} open {BANK_FEES}\n  name: "Bank fees"\n'
        + f'\n{today()} * "{PAY}"\n'
        + '  time: "10:15"\n'
        + f"  Assets:Wallet 2950.00 {CURRENCY}\n"
        + f"  {SALARY} -2500.00 {CURRENCY}\n"
        + f"  {BONUS} -500.00 {CURRENCY}\n"
        + f"  {BANK_FEES} 50.00 {CURRENCY}\n"
    )


def eur(amount: str) -> str:
    return money(amount, CURRENCY)


def income(amount: str) -> str:
    """An amount as a list shows money that came in."""
    return f"+{eur(amount)}"


def postings(*lines: tuple[str, str]) -> list[tuple[str, Decimal, str]]:
    return [(account, Decimal(amount), CURRENCY) for account, amount in lines]


def split_route() -> str:
    """The route of the unfiltered Salary and Bonus payment."""
    return f"{label('split_more', category='Salary', count=1)} → Wallet"


async def fill_income(app: Driver, amount: str, *, fee: str | None = None) -> None:
    """A new salary of `amount` arriving in Wallet, still with a single category."""
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.tap_text("+")
    if fee is not None:
        # The fee lives under Advanced. `amount` is what arrives, so the fee came off before.
        await app.tap_text(label("transaction_advanced"))
        await app.wait_for_text(label("transfer_fee_enabled"))
        await app.pump(500)
        await app.tap_text(label("transfer_fee_enabled"))
        await app.enter_text(TRANSACTION_FEE_KEY, fee)
        await app.tap_text(label("transfer_mode"))
        await app.tap_option(label("transfer_added"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW_PAY)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    # The menus come last: after typing, a first tap on the Split button may only take the
    # focus off the field.
    await app.tap_text(label("destination_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("income_category"))
    await app.tap_option("Salary")


async def start_split(app: Driver) -> None:
    await app.tap_text(label("split_between_categories"))
    await app.wait_for_text(label("split_add_category"))


async def pick_second_category(app: Driver, name: str) -> None:
    # Both lines carry the label; the second is the empty one. In the phone layout the
    # first tap after typing a line's amount does not open the menu, so it takes two.
    for _attempt in range(2 if app.phone else 1):
        await app.tap_text(label("income_category"), index=1)
        await app.pump(500)
        if await app.count(name):
            break
    await app.tap_option(name)


async def open_pay_editor(app: Driver) -> None:
    await app.wait_for_text(PAY)
    if app.phone:
        # A tap on the row opens its menu.
        await app.tap_text(PAY)
    else:
        await app.tap_tooltip(f"Actions for {PAY}")
    await app.tap_option(label("crud_edit"))
    await app.wait_for_text(label("split_add_category"))


async def filter_by_category(app: Driver, name: str) -> None:
    await app.navigate("transactions")
    await app.wait_for_text(PAY)
    await app.tap_tooltip(label("operations_filters"))
    await app.tap_text(label("budget_category"))
    await app.tap_option(name)


async def test_add_a_split_income_with_a_fee(app: Driver) -> None:
    before = app.journal_text()
    await fill_income(app, "2950.00", fee="50.00")
    await start_split(app)
    await app.wait_for_text(label("split_fee_taken_off", total=eur("2950.00")))

    # Too little assigned: the counter shows what is left and Save writes nothing.
    await app.enter_text(split_amount_key(0), "2000.00")
    await app.wait_for_text(label("split_left", amount=eur("1000.00")))
    await app.tap_text(label("crud_save"))
    await app.pump(1000)
    assert app.journal_text() == before

    await pick_second_category(app, "Bonus")
    await app.enter_text(split_amount_key(1), "500.00")
    await app.wait_for_text(label("split_left", amount=eur("500.00")))
    await app.enter_text(split_amount_key(0), "2600.00")
    await app.wait_for_text(label("split_over", amount=eur("100.00")))
    await app.enter_text(split_amount_key(0), "2500.00")
    await app.wait_for_text(label("split_assigned_after_fee", fee=eur("50.00")))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: NEW_PAY in text, "the split income")
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(NEW_PAY)
    # Plain Beancount: the account, the lines in form order, then the fee, and no metadata
    # of the app's own.
    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    assert "textmoney" not in after.lower()
    added = transactions(after)[-1]
    assert (added.date, added.narration) == (today().isoformat(), NEW_PAY)
    assert list(added.postings) == postings(
        ("Assets:Wallet", "2950.00"),
        (SALARY, "-2500.00"),
        (BONUS, "-500.00"),
        (BANK_FEES, "50.00"),
    )


async def test_add_a_split_income_without_a_fee(app: Driver) -> None:
    before = app.journal_text()
    await fill_income(app, "3000.00")
    await start_split(app)
    # No fee, so no "taken off" note, and the lines add up to the total itself.
    assert await app.count(label("split_fee_taken_off", total=eur("3000.00"))) == 0
    await pick_second_category(app, "Bonus")
    await app.enter_text(split_amount_key(1), "500.00")
    await app.wait_for_text(label("split_assigned"))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: NEW_PAY in text, "the split income")
    await app.wait_for_gone(label("crud_save"))
    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    assert list(transactions(after)[-1].postings) == postings(
        ("Assets:Wallet", "3000.00"), (SALARY, "-2500.00"), (BONUS, "-500.00")
    )


async def test_cancelling_a_split_income_writes_nothing(app: Driver) -> None:
    before = app.journal_bytes()
    await fill_income(app, "3000.00")
    await start_split(app)
    await pick_second_category(app, "Bonus")
    await app.enter_text(split_amount_key(1), "500.00")
    await app.wait_for_text(label("split_assigned"))

    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await app.pump(1000)
    assert app.journal_bytes() == before


async def test_editing_the_lines_saves_only_what_changed(app: Driver) -> None:
    before = app.journal_text()
    await open_pay_editor(app)
    await app.wait_for_text(label("split_assigned_after_fee", fee=eur("50.00")))
    # The fee and its note are under Advanced.
    await app.tap_text(label("transaction_advanced"))
    await app.wait_for_text(label("split_fee_taken_off", total=eur("2950.00")))

    await app.enter_text(split_amount_key(1), "600.00")
    await app.wait_for_text(label("split_over", amount=eur("100.00")))
    await app.enter_text(split_amount_key(0), "2400.00")
    await app.wait_for_text(label("split_assigned_after_fee", fee=eur("50.00")))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited lines")
    await app.wait_for_gone(label("crud_save"))
    # Only the two amounts changed: the date, the time and the fee are as they were.
    assert after == before.replace("-2500.00", "-2400.00").replace("-500.00", "-600.00")


async def test_dragging_a_line_changes_the_order_written(app: Driver) -> None:
    before = app.journal_text()
    await open_pay_editor(app)
    handles = await app.tester.find_by_icon(ft.Icons.DRAG_INDICATOR)
    assert handles.count == 2
    # Well past the second line; a drag of little more than one line height did not move it.
    await app.tester.drag(handles.at(0), ft.Offset(0, 200))
    await app.pump(1000)
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the new order")
    await app.wait_for_gone(label("crud_save"))
    # Each amount moved with its category, and the fee stayed last.
    assert list(transactions(after)[-1].postings) == postings(
        ("Assets:Wallet", "2950.00"),
        (BONUS, "-500.00"),
        (SALARY, "-2500.00"),
        (BANK_FEES, "50.00"),
    )


async def test_removing_a_line_leaves_a_one_category_income(app: Driver) -> None:
    before = app.journal_text()
    await open_pay_editor(app)
    await app.tap_tooltip(label("split_remove_line"), index=1)
    await app.wait_for_text(label("split_between_categories"))
    assert await app.count(label("split_add_category")) == 0
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the one-category income")
    await app.wait_for_gone(label("crud_save"))
    # What arrived is still 2950 and the one category holds the 3000 it came from.
    assert list(transactions(after)[-1].postings) == postings(
        ("Assets:Wallet", "2950.00"), (SALARY, "-3000.00"), (BANK_FEES, "50.00")
    )


async def test_home_lists_one_income_with_its_first_category(app: Driver) -> None:
    before = app.journal_bytes()
    wallet = Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT) + Decimal("2950.00")
    await app.wait_for_text(PAY)
    # What arrived with the income sign, the fee, and like a split expense the first
    # category and how many more the payment covers.
    await app.wait_for_text(income("2950.00"))
    await app.wait_for_text(f"{label('transfer_fee')}: {eur('50.00')}")
    await app.wait_for_text(split_route())
    await app.wait_for_text(eur(str(wallet)))
    await app.pump(POLL_SECONDS * 1000)
    assert app.journal_bytes() == before


async def test_reports_count_each_income_category(app: Driver) -> None:
    before = app.journal_bytes()
    await app.navigate("reports")
    # Each category has its own part of the 3000 the lines add up to.
    for text in ("Salary", "Bonus", eur("2500.00"), eur("500.00"), "83.33%", "16.67%"):
        await app.wait_for_text(text)
    # The fee is spending, not a part of the income.
    await app.wait_for_text("Bank fees")
    await app.wait_for_text(eur("50.00"))
    assert app.journal_bytes() == before


@pytest.mark.parametrize(
    ("category", "part", "other", "other_part"),
    [("Bonus", "500.00", "Salary", "2500.00"), ("Salary", "2500.00", "Bonus", "500.00")],
)
async def test_a_category_filter_shows_only_its_part(
    app: Driver, category: str, part: str, other: str, other_part: str
) -> None:
    await filter_by_category(app, category)
    # The part, with what arrived beneath it.
    await app.wait_for_text(income(part))
    await app.wait_for_text(label("split_of_total", amount=income("2950.00")))
    await app.wait_for_text(f"{category} → Wallet")
    assert await app.count(income(other_part)) == 0
    assert await app.count(income("2950.00")) == 0
    assert await app.count(f"{other} → Wallet") == 0
    # Other transactions are not listed.
    assert await app.count(BAKERY) == 0


async def test_the_fee_filter_reads_as_the_account_paying(app: Driver) -> None:
    await filter_by_category(app, "Bank fees")
    # Only the fee is spending, so it is shown with the expense sign.
    await app.wait_for_text(f"−{eur('50.00')}")
    await app.wait_for_text("Wallet → Bank fees")
    await app.wait_for_text(label("split_of_total", amount=income("2950.00")))
    assert await app.count(income("2500.00")) == 0
