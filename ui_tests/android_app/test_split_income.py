"""#113: one income split between two income categories, on Android."""

import time
from decimal import Decimal

import pytest

from app.ui.expense_lines import split_amount_key, split_category_identifier
from app.ui.finance import (
    TRANSACTION_ACCOUNT_IDENTIFIER,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CATEGORY_IDENTIFIER,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.android import Android, Journal
from ui_tests.driver import label, transactions
from ui_tests.journal import CURRENCY, synthetic_journal, today

DESCRIPTION = "Synthetic pay"
# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


@pytest.fixture
def journal_text() -> str:
    opened = synthetic_journal().split("\n")[2].split()[0]
    return synthetic_journal() + f'\n{opened} open Income:Bonus\n  name: "Bonus"\n'


def fill_split_income(android: Android) -> None:
    android.tap_until(label("add_transaction"), label("crud_save"))
    android.tap("+")
    android.fill(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    android.fill(TRANSACTION_AMOUNT_KEY, "3000.00")
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    android.choose(TRANSACTION_CATEGORY_IDENTIFIER, "Salary")
    android.scroll_to(label("split_between_categories"))
    android.tap_until(label("split_between_categories"), label("split_add_category"))
    android.scroll_to_field(split_amount_key(1))
    android.choose(split_category_identifier(1), "Bonus")
    # The first line takes what this one leaves.
    android.fill(split_amount_key(1), "500.00")
    android.scroll_to(label("split_assigned"))


def test_add_a_split_income(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.text()

    fill_split_income(android)
    android.save()

    after = opened_journal.wait_for(lambda text: DESCRIPTION in text, "the split income")
    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    added = transactions(after)[-1]
    assert (added.date, added.narration) == (today().isoformat(), DESCRIPTION)
    assert list(added.postings) == [
        ("Assets:Wallet", Decimal("3000.00"), CURRENCY),
        ("Income:Salary", Decimal("-2500.00"), CURRENCY),
        ("Income:Bonus", Decimal("-500.00"), CURRENCY),
    ]
    android.wait_for(label("item_actions", name=DESCRIPTION))

    android.restart()
    android.wait_for(label("item_actions", name=DESCRIPTION))
    assert opened_journal.text() == after


def test_back_from_a_split_income_writes_nothing(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.read_bytes()

    fill_split_income(android)
    android.back()
    android.wait_for_gone(label("crud_save"))

    android.wait_for_home()
    time.sleep(QUIET_SECONDS)
    assert opened_journal.read_bytes() == before
