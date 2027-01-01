"""#186: budgets in cards keep their actions on Android."""

import time
from datetime import timedelta

import pytest

from app.ui.budgets import BUDGET_AMOUNT_IDENTIFIER
from ui_tests.android import Android, Journal
from ui_tests.driver import label
from ui_tests.journal import CURRENCY, synthetic_journal, today

# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


@pytest.fixture
def journal_text() -> str:
    day = today()
    month = day.replace(day=1)
    # Set last month, so that a change dated this month adds a second definition.
    earlier = (month - timedelta(days=1)).replace(day=1)
    return synthetic_journal(day) + "\n".join(
        [
            f"{earlier} open Expenses:Food:Cafe",
            '  name: "Cafes"',
            f'{month} custom "budget" Expenses:Food:Cafe "monthly" 200 {CURRENCY}',
            f"{earlier} open Expenses:Leisure",
            '  name: "Leisure"',
            f'{earlier} custom "budget" Expenses:Leisure "monthly" 100 {CURRENCY}',
            "",
        ]
    )


def open_change_form(android: Android) -> None:
    android.tap_until(label("budget_title"), label("budget_limit_history"), index=-1)
    # A tap on a budget in its card opens the menu with its actions.
    row = label("item_actions", name="Leisure")
    android.scroll_to(row)
    android.tap_until(row, label("budget_change"))
    android.tap_until(label("budget_change"), label("crud_cancel"))


def test_change_a_budget_from_its_card(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.text()

    open_change_form(android)
    android.fill(BUDGET_AMOUNT_IDENTIFIER, "150", replacing="100")
    android.save()

    line = f'{today().replace(day=1)} custom "budget" Expenses:Leisure "monthly" 150 {CURRENCY}'
    after = opened_journal.wait_for(lambda text: line in text, "the new limit")
    added = [added for added in after.splitlines() if added not in before.splitlines()]
    assert [added_line for added_line in added if added_line] == [line]
    # The earlier definition is history, not replaced.
    assert f'"monthly" 100 {CURRENCY}' in after

    # The history button is at the top, scrolled away while reaching the card.
    android.scroll_to(label("budget_limit_history"), up=True)
    android.tap_until(label("budget_limit_history"), label("daily_report_close"))
    android.tap(label("daily_report_close"))
    android.wait_for_gone(label("daily_report_close"))
    assert opened_journal.text() == after


def test_back_from_a_card_action_writes_nothing(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.read_bytes()

    open_change_form(android)
    android.back()
    android.wait_for_gone(label("crud_cancel"))

    # Still on Budgets, scrolled to the card the form was opened from.
    android.wait_for(label("item_actions", name="Leisure"))
    time.sleep(QUIET_SECONDS)
    assert opened_journal.read_bytes() == before
