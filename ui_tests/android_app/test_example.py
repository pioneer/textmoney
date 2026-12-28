"""The example for Android UI tests: add an expense in the real app and keep it.

Copy it for a ticket's own tests. Each test starts from a new install and drives the
app only through what Android shows; the journal file says what was saved.
"""

import time
from decimal import Decimal

from app.ui.finance import (
    TRANSACTION_ACCOUNT_IDENTIFIER,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CATEGORY_IDENTIFIER,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.android import Android, Journal
from ui_tests.driver import label, money, transactions
from ui_tests.journal import BAKERY_AMOUNT, CURRENCY, OPENING_BALANCE, today

DESCRIPTION = "Synthetic coffee"
AMOUNT = "45.50"
# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


def fill_expense(android: Android) -> None:
    android.tap_until(label("add_transaction"), label("crud_save"))
    android.fill(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    android.fill(TRANSACTION_AMOUNT_KEY, AMOUNT)
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    android.choose(TRANSACTION_CATEGORY_IDENTIFIER, "Groceries")


def test_add_expense_and_keep_it_after_a_restart(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.text()

    fill_expense(android)
    android.save()
    after = opened_journal.wait_for(lambda text: DESCRIPTION in text, "the new expense")

    # Home shows the new row and the lower balance.
    row = label("item_actions", name=DESCRIPTION)
    balance = Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT) - Decimal(AMOUNT)
    assert money(f"-{AMOUNT}", CURRENCY) in android.wait_for(row).description
    android.wait_for(money(str(balance), CURRENCY))

    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    entries = transactions(after)
    assert len(entries) == len(transactions(before)) + 1
    added = entries[-1]
    assert (added.date, added.narration) == (today().isoformat(), DESCRIPTION)
    assert sorted(added.postings) == [
        ("Assets:Wallet", -Decimal(AMOUNT), CURRENCY),
        ("Expenses:Food", Decimal(AMOUNT), CURRENCY),
    ]

    # System Back closes the More menu and leaves the app in front.
    android.tap_until(label("nav_more"), label("nav_settings"))
    android.back()
    android.wait_for_gone(label("nav_settings"))
    android.wait_for(row)

    android.restart()
    android.wait_for(row)
    assert opened_journal.text() == after


def test_cancel_writes_nothing(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.read_bytes()

    fill_expense(android)
    android.cancel()
    android.wait_for_home()

    time.sleep(QUIET_SECONDS)
    assert opened_journal.read_bytes() == before
