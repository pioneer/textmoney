"""#121: a refund that covers several expense categories, driven through a real window.

The journal is the synthetic one plus a split expense (groceries and household goods) and a
refund of part of it written by hand, with a comment and the metadata another tool might add.
"""

import re
from decimal import Decimal

import flet as ft
import pytest

from app.localization import format_date
from app.ui.expense_lines import split_amount_key
from app.ui.finance import TRANSACTION_AMOUNT_KEY, TRANSACTION_DESCRIPTION_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import BAKERY, BAKERY_AMOUNT, CURRENCY, synthetic_journal, today

pytestmark = pytest.mark.asyncio

MARKET = "Synthetic market"
RETURN = "Synthetic return"
REFUND = "Synthetic refund"
HOUSEHOLD = "Expenses:Household"


@pytest.fixture
def journal_text() -> str:
    opened = synthetic_journal().split("\n")[2].split()[0]
    return (
        synthetic_journal()
        + f'\n{opened} open {HOUSEHOLD}\n  name: "Household"\n'
        + f'\n{today()} * "{MARKET}"\n'
        + '  time: "10:00"\n'
        + f"  Assets:Card -65.00 {CURRENCY}\n"
        + f"  Expenses:Food 40.00 {CURRENCY}\n"
        + f"  {HOUSEHOLD} 25.00 {CURRENCY}\n"
        + f'\n{today()} * "{RETURN}"\n'
        + "  ; Written by hand.\n"
        + '  time: "11:00"\n'
        + '  source: "another tool"\n'
        + f"  Assets:Card                30.00 {CURRENCY}\n"
        + f"  Expenses:Food             -20.00 {CURRENCY}\n"
        + f"  {HOUSEHOLD}        -10.00 {CURRENCY}\n"
    )


def eur(amount: str) -> str:
    return money(amount, CURRENCY)


def postings(*lines: tuple[str, str]) -> list[tuple[str, Decimal, str]]:
    return [(account, Decimal(amount), CURRENCY) for account, amount in lines]


async def open_editor(app: Driver, title: str) -> None:
    if app.phone:
        # A tap on the row opens its menu.
        await app.tap_text(title)
    else:
        await app.tap_tooltip(f"Actions for {title}")
    await app.tap_option(label("crud_edit"))
    await app.wait_for_text(label("crud_save"))


async def open_new_refund(app: Driver, amount: str) -> None:
    """A new expense reimbursement into Wallet, with no category picked yet."""
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.tap_text("+")
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, REFUND)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    await app.tap_text(label("destination_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    # The receipt type and the original expense live under Advanced.
    await app.tap_text(label("transaction_advanced"))
    await app.wait_for_text(label("special_receipt"))
    await app.pump(500)
    await app.tap_text(label("special_receipt"))
    await app.tap_option(label("kind_reimbursement"))
    await app.wait_for_text(label("incoming_reference_label"))


async def split_in_two(app: Driver) -> None:
    """Groceries 20 and household 10 of a refund of 30, typed by hand."""
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("split_between_categories"))
    await app.wait_for_text(label("split_add_category"))
    await app.enter_text(split_amount_key(0), "20.00")
    await app.tap_text(label("expense_category"), index=1)
    await app.tap_option("Household")
    await app.enter_text(split_amount_key(1), "10.00")
    await app.wait_for_text(label("split_assigned"))


async def link_expense(app: Driver, title: str, amount: str) -> None:
    await app.tap_text(label("incoming_reference_label"))
    await app.tap_option(f"{format_date(today(), 'en')} · {title} · {eur(amount)}")


async def offered(app: Driver, menu: str, name: str, *, index: int | None = None) -> bool:
    """Whether the open category menu lists `name`; the menu is closed by picking `menu`."""
    await app.tap_text(label("expense_category"), index=index)
    await app.pump(500)
    found = await app.count(name) > 0
    await app.tap_option(menu)
    return found


async def can_create_category(app: Driver) -> bool:
    finder = await app.tester.find_by_tooltip(label("create_category"))
    return finder.count > 0


async def test_a_hand_written_refund_opens_as_an_editable_reimbursement(app: Driver) -> None:
    before = app.journal_bytes()
    await app.wait_for_text(RETURN)
    await open_editor(app, RETURN)

    await app.wait_for_text(label("split_add_category"))
    await app.wait_for_text(label("split_assigned"))
    for name in ("Groceries", "Household"):
        assert await app.count(name) > 0

    # Saving what was opened leaves the hand-written entry exactly as it was.
    await app.tap_text(label("crud_save"))
    await app.wait_for_gone(label("crud_save"))
    await app.pump(1000)
    assert app.journal_bytes() == before


async def test_editing_the_lines_of_a_hand_written_refund(app: Driver) -> None:
    before = app.journal_text()
    await app.wait_for_text(RETURN)
    await open_editor(app, RETURN)
    await app.wait_for_text(label("split_assigned"))

    await app.enter_text(split_amount_key(0), "15.00")
    await app.wait_for_text(label("split_left", amount=eur("5")))
    await app.tap_text(label("crud_save"))
    await app.pump(1000)
    assert app.journal_text() == before

    await app.enter_text(split_amount_key(1), "15.00")
    await app.wait_for_text(label("split_assigned"))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited refund")
    await app.wait_for_gone(label("crud_save"))
    # Only the two amounts changed: the comment, the metadata and the layout stay.
    assert after == before.replace(f"-20.00 {CURRENCY}", f"-15.00 {CURRENCY}").replace(
        f"-10.00 {CURRENCY}", f"-15.00 {CURRENCY}"
    )


async def test_a_split_refund_is_saved_only_when_its_lines_add_up(app: Driver) -> None:
    before = app.journal_text()
    await open_new_refund(app, "30.00")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("split_between_categories"))
    await app.wait_for_text(label("split_add_category"))

    await app.enter_text(split_amount_key(0), "20.00")
    await app.wait_for_text(label("split_left", amount=eur("10")))
    await app.tap_text(label("expense_category"), index=1)
    await app.tap_option("Household")
    await app.enter_text(split_amount_key(1), "15.00")
    await app.wait_for_text(label("split_over", amount=eur("5")))
    await app.tap_text(label("crud_save"))
    await app.pump(1000)
    assert app.journal_text() == before
    assert await app.count(label("crud_save")) == 1

    await app.enter_text(split_amount_key(1), "10.00")
    await app.wait_for_text(label("split_assigned"))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: REFUND in text, "the split refund")
    await app.wait_for_gone(label("crud_save"))
    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    added = transactions(after)[-1]
    assert (added.date, added.narration) == (today().isoformat(), REFUND)
    # The account, then the categories in form order, and no fee.
    assert list(added.postings) == postings(
        ("Assets:Wallet", "30.00"), ("Expenses:Food", "-20.00"), (HOUSEHOLD, "-10.00")
    )
    assert "textmoney" not in after.removeprefix(before).lower()
    await app.wait_for_text(REFUND)


async def test_cancelling_a_split_refund_writes_nothing(app: Driver) -> None:
    before = app.journal_bytes()
    await open_new_refund(app, "30.00")
    await split_in_two(app)

    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await app.pump(1000)
    assert app.journal_bytes() == before


async def test_removing_a_line_saves_a_one_category_refund(app: Driver) -> None:
    before = app.journal_text()
    await open_new_refund(app, "30.00")
    await split_in_two(app)

    await app.tap_tooltip(label("split_remove_line"), index=1)
    await app.wait_for_text(label("split_between_categories"))
    assert await app.count(label("split_add_category")) == 0
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: REFUND in text, "the refund")
    await app.wait_for_gone(label("crud_save"))
    assert list(transactions(after)[-1].postings) == postings(
        ("Assets:Wallet", "30.00"), ("Expenses:Food", "-30.00")
    )
    assert after.startswith(before.rstrip("\n"))


async def test_a_linked_split_expense_fills_the_refund_and_limits_its_categories(
    app: Driver,
) -> None:
    before = app.journal_text()
    await open_new_refund(app, "30.00")
    # Without a link every expense category is offered.
    assert await offered(app, "Groceries", "Transport")

    await link_expense(app, MARKET, "65.00")
    # The expense's two lines arrive, and the total is their sum.
    await app.wait_for_text(label("split_add_category"))
    await app.wait_for_text(label("split_assigned"))
    assert not await offered(app, "Groceries", "Transport", index=0)

    # A partial refund: trim the lines, then the total.
    await app.enter_text(split_amount_key(0), "20.00")
    await app.enter_text(split_amount_key(1), "10.00")
    await app.wait_for_text(label("split_left", amount=eur("35")))
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "30.00")
    await app.wait_for_text(label("split_assigned"))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: REFUND in text, "the linked refund")
    await app.wait_for_gone(label("crud_save"))
    assert list(transactions(after)[-1].postings) == postings(
        ("Assets:Wallet", "30.00"), ("Expenses:Food", "-20.00"), (HOUSEHOLD, "-10.00")
    )
    # One native link, on the expense and on the refund.
    headers = {
        title: next(line for line in after.split("\n") if f'"{title}"' in line)
        for title in (MARKET, REFUND, RETURN, BAKERY)
    }
    links = re.findall(r"\^\S+", headers[MARKET])
    assert len(links) == 1
    assert re.findall(r"\^\S+", headers[REFUND]) == links
    assert "^" not in headers[RETURN] + headers[BAKERY]

    # Opened again, the saved refund is still limited to the expense's categories.
    await app.wait_for_text(REFUND)
    await open_editor(app, REFUND)
    await app.wait_for_text(label("split_assigned"))
    assert not await offered(app, "Groceries", "Transport", index=0)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    assert app.journal_text() == after
    assert after != before


async def test_a_linked_one_category_expense_offers_only_that_category(app: Driver) -> None:
    before = app.journal_bytes()
    await open_new_refund(app, "30.00")
    assert await can_create_category(app)

    await link_expense(app, BAKERY, BAKERY_AMOUNT)

    async def cannot_create() -> bool:
        return not await can_create_category(app)

    await app.wait_until(cannot_create, "the create-category button to hide")
    # The single form stays, filled from the expense.
    assert await app.count(label("split_add_category")) == 0
    assert not await offered(app, "Groceries", "Transport")

    # Without the link the choice widens again.
    await app.tap_text(label("incoming_reference_label"))
    await app.tap_option(label("incoming_no_reference"))
    await app.wait_until(
        lambda: can_create_category(app), "the create-category button to come back"
    )
    assert await offered(app, "Groceries", "Transport")

    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    assert app.journal_bytes() == before


async def test_a_category_filter_shows_only_its_part_of_each_entry(app: Driver) -> None:
    before = app.journal_bytes()
    # Unfiltered, the refund reads as its first category and one more.
    await app.wait_for_text(RETURN)
    await app.wait_for_text_containing(
        re.escape(label("split_more", category="Groceries", count=1))
    )

    await app.navigate("transactions")
    await app.wait_for_text(RETURN)
    finder = await app.tester.find_by_icon(ft.Icons.FILTER_LIST)
    await app.tester.tap(finder)
    await app.wait_for_text(label("operations_all_categories"))
    await app.tap_text(label("operations_all_categories"))
    await app.tap_option("Household")

    # The refund's part, unsigned as refunds are, above the whole amount.
    await app.wait_for_text(label("split_of_total", amount=eur("30")))
    await app.wait_for_text(eur("10"))
    assert await app.count(eur("30")) == 0
    # The expense shows its own part the same way; other entries are not listed.
    await app.wait_for_text(label("split_of_total", amount=eur("-65")))
    await app.wait_for_text(eur("-25"))
    assert await app.count(BAKERY) == 0
    assert app.journal_bytes() == before


async def test_reports_take_each_part_off_its_category(app: Driver) -> None:
    before = app.journal_bytes()
    await app.navigate("reports")
    # Groceries: 120 and 40 spent, 20 refunded. Household: 25 spent, 10 refunded.
    await app.wait_for_text("Household")
    await app.wait_for_text(eur("140"))
    await app.wait_for_text(eur("15"))
    assert app.journal_bytes() == before
