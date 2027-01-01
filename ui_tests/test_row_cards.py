"""Budgets and their history stand in cards, and their actions still work there."""

import pytest

from app.ui.layout import HoverRow
from ui_tests.driver import Driver, label
from ui_tests.journal import CURRENCY, synthetic_journal, today

pytestmark = pytest.mark.asyncio


@pytest.fixture
def journal_text() -> str:
    day = today()
    month = day.replace(day=1)
    return synthetic_journal(day) + "\n".join(
        [
            f"{month} open Expenses:Food:Cafe",
            '  name: "Cafes"',
            f'{month} custom "budget" Expenses:Food:Cafe "monthly" 200 {CURRENCY}',
            f'{month} custom "budget" Expenses:Transport "monthly" 100 {CURRENCY}',
            "",
        ]
    )


def rows_per_card(controls: list) -> list[int]:
    for card in controls:
        assert card.border_radius == 12
        assert all(isinstance(row, HoverRow) for row in card.content.controls)
    return [len(card.content.controls) for card in controls]


async def test_a_category_shares_its_card_with_its_subcategory(app: Driver) -> None:
    before = app.journal_bytes()
    await app.navigate("budgets")
    await app.wait_for_text("Transport")
    assert rows_per_card(app.view.budgets.results.controls) == [2, 1]

    if app.phone:
        # The phone keeps a budget's actions in the menu its card opens.
        await app.tap_text("Groceries")
        await app.tap_option(label("budget_change"))
    else:
        await app.tap_text(label("budget_change"), index=0)
    await app.wait_for_text(label("crud_cancel"))
    await app.tap_option(label("crud_cancel"))
    await app.wait_for_gone(label("crud_cancel"))

    await app.tap_text_until(label("budget_limit_history"), label("daily_report_close"))
    assert rows_per_card(app.view.budgets.definitions.controls) == [1, 1, 1]
    await app.tap_text(label("daily_report_close"))
    await app.wait_for_gone(label("daily_report_close"))
    assert app.journal_bytes() == before
