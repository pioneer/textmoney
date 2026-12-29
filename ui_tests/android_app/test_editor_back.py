"""#103: system Back with the transaction editor open closes the editor and nothing else."""

import time

from app.ui.finance import TRANSACTION_DESCRIPTION_KEY
from ui_tests.android import Android, Journal
from ui_tests.driver import label

# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


def test_back_closes_only_the_editor_and_writes_nothing(
    android: Android, opened_journal: Journal
) -> None:
    before = opened_journal.read_bytes()
    # From a screen other than Home: a Back that also reached the screen would leave it.
    android.tap_until(label("nav_transactions"), label("operations_filters"))
    android.tap_until(label("add_transaction"), label("crud_save"))
    # Also closes the on-screen keyboard, which would otherwise take the first Back.
    android.fill(TRANSACTION_DESCRIPTION_KEY, "Synthetic coffee")

    android.back()

    android.wait_for_gone(label("crud_save"))
    android.wait_for(label("operations_filters"))
    time.sleep(QUIET_SECONDS)
    android.wait_for(label("operations_filters"))
    assert opened_journal.read_bytes() == before
