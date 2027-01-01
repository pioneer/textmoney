"""#121: a refund that covers two expense categories, on Android."""

import time
from decimal import Decimal

import pytest

from app.ui.expense_lines import split_amount_key, split_category_identifier
from app.ui.finance import (
    SPECIAL_RECEIPT_IDENTIFIER,
    TRANSACTION_ACCOUNT_IDENTIFIER,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CATEGORY_IDENTIFIER,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.android import Android, Journal
from ui_tests.driver import label, transactions
from ui_tests.journal import CURRENCY, synthetic_journal, today

DESCRIPTION = "Synthetic refund"
# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


@pytest.fixture
def journal_text() -> str:
    opened = synthetic_journal().split("\n")[2].split()[0]
    return synthetic_journal() + f'\n{opened} open Expenses:Household\n  name: "Household"\n'


def fill_split_refund(android: Android) -> None:
    android.tap_until(label("add_transaction"), label("crud_save"))
    android.tap("+")
    android.fill(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    android.fill(TRANSACTION_AMOUNT_KEY, "30.00")
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    # The receipt type is under Advanced, at the end of the form.
    android.scroll_to(label("transaction_advanced"))
    android.tap(label("transaction_advanced"))
    android.scroll_to_field(SPECIAL_RECEIPT_IDENTIFIER)
    android.choose(SPECIAL_RECEIPT_IDENTIFIER, label("kind_reimbursement"))
    android.scroll_to_field(TRANSACTION_CATEGORY_IDENTIFIER, up=True)
    android.choose(TRANSACTION_CATEGORY_IDENTIFIER, "Groceries")
    android.scroll_to(label("split_between_categories"))
    android.tap_until(label("split_between_categories"), label("split_add_category"))
    android.scroll_to_field(split_amount_key(1))
    android.choose(split_category_identifier(1), "Household")
    # The first line takes what this one leaves.
    android.fill(split_amount_key(1), "10.00")
    android.scroll_to(label("split_assigned"))


def test_add_a_split_refund(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.text()

    fill_split_refund(android)
    android.save()

    after = opened_journal.wait_for(lambda text: DESCRIPTION in text, "the split refund")
    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    added = transactions(after)[-1]
    assert (added.date, added.narration) == (today().isoformat(), DESCRIPTION)
    assert list(added.postings) == [
        ("Assets:Wallet", Decimal("30.00"), CURRENCY),
        ("Expenses:Food", Decimal("-20.00"), CURRENCY),
        ("Expenses:Household", Decimal("-10.00"), CURRENCY),
    ]
    android.wait_for(label("item_actions", name=DESCRIPTION))

    android.restart()
    android.wait_for(label("item_actions", name=DESCRIPTION))
    assert opened_journal.text() == after


def test_back_from_a_split_refund_writes_nothing(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.read_bytes()

    fill_split_refund(android)
    android.back()
    android.wait_for_gone(label("crud_save"))

    android.wait_for_home()
    time.sleep(QUIET_SECONDS)
    assert opened_journal.read_bytes() == before
