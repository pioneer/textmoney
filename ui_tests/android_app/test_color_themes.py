"""#167: color themes, the add button in the bottom bar and More at the top, on Android."""

import time

from app.ui.finance import (
    COLOR_THEME_IDENTIFIER,
    TRANSACTION_ACCOUNT_IDENTIFIER,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CATEGORY_IDENTIFIER,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.android import Android, Journal
from ui_tests.driver import label
from ui_tests.journal import CURRENCY

DESCRIPTION = "Synthetic coffee"
# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


def open_screen(android: Android, title: str) -> None:
    android.tap_until(label("nav_more"), label(title))
    android.tap(label(title))


def test_a_chosen_theme_is_still_chosen_after_a_restart(
    android: Android, opened_journal: Journal
) -> None:
    before = opened_journal.read_bytes()

    open_screen(android, "nav_settings")
    android.scroll_to(label("appearance"))
    android.choose(COLOR_THEME_IDENTIFIER, label("color_theme_berry"))
    android.wait_for(label("color_theme_berry"))
    android.restart()

    open_screen(android, "nav_settings")
    android.scroll_to(label("appearance"))
    android.wait_for(label("color_theme_berry"))
    assert opened_journal.read_bytes() == before


def test_add_from_accounts_and_find_it_in_the_journal(
    android: Android, opened_journal: Journal
) -> None:
    open_screen(android, "accounts_title")
    android.tap_until(label("add_transaction"), label("crud_save"))
    android.fill(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    android.fill(TRANSACTION_AMOUNT_KEY, "45.50")
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    android.choose(TRANSACTION_CATEGORY_IDENTIFIER, "Groceries")
    android.save()

    opened_journal.wait_for(lambda text: DESCRIPTION in text, "the new expense")


def test_back_closes_more_and_writes_nothing(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.read_bytes()

    android.tap_until(label("nav_more"), label("categories_title"))
    android.back()
    android.wait_for_gone(label("categories_title"))

    # Still on Home, with the app in front.
    android.wait_for(label("add_transaction"))
    time.sleep(QUIET_SECONDS)
    assert opened_journal.read_bytes() == before
