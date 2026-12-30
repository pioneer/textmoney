"""#106: a journal of several files, read and written through Android's folder access."""

import re
import time
from decimal import Decimal

import pytest

from app.journal import FILENAME
from app.localization import format_date
from app.ui.finance import (
    TRANSACTION_ACCOUNT_IDENTIFIER,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CATEGORY_IDENTIFIER,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.android import DOCUMENTS, TEST_FOLDER, Android, Journal, Node
from ui_tests.driver import label, money
from ui_tests.journal import BAKERY, BAKERY_AMOUNT, CURRENCY, OPENING_BALANCE, today
from ui_tests.test_multi_file_journal import (
    ACCOUNTS_FILE,
    EARLIER_FILE,
    LATEST_FILE,
    WALLET,
    accounts,
    earlier,
    latest,
    main_file,
)

# adb types printable ASCII only.
NEW = "Synthetic coffee"
AMOUNT = "45.50"
SUFFIX = " edited"
REFUND = "Synthetic refund"
# A file the pattern include only matches once it exists.
ADDED_FILE = "parts/added.beancount"
# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


@pytest.fixture
def journal_text() -> str:
    return main_file(ACCOUNTS_FILE, "parts/*.beancount")


@pytest.fixture
def journal_files() -> dict[str, str]:
    return {ACCOUNTS_FILE: accounts(), EARLIER_FILE: earlier(), LATEST_FILE: latest()}


def balance_after(*amounts: str) -> str:
    spent = sum((Decimal(amount) for amount in (BAKERY_AMOUNT, *amounts)), Decimal())
    return money(str(Decimal(OPENING_BALANCE) - spent), CURRENCY)


def files(journal: Journal) -> dict[str, bytes]:
    """Every file of the journal folder except the backups and the app's own records."""
    return {
        name: journal.read_bytes(name)
        for name in journal.android.list_files(journal.folder)
        if name.endswith(".beancount") and "backups" not in name.split("/")
    }


def changed(journal: Journal, before: dict[str, bytes]) -> set[str]:
    after = files(journal)
    return {name for name in before | after if before.get(name) != after.get(name)}


def fill_expense(android: Android) -> None:
    android.tap_until(label("add_transaction"), label("crud_save"))
    android.fill(TRANSACTION_DESCRIPTION_KEY, NEW)
    android.fill(TRANSACTION_AMOUNT_KEY, AMOUNT)
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    android.choose(TRANSACTION_CATEGORY_IDENTIFIER, "Groceries")


def reach(android: Android, text: str) -> None:
    """Bring `text`, low on the open form, into view.

    The keyboard comes back when a dropdown closes, and a swipe across it types into the field.
    """
    android.wait_for(label("crud_save"))
    android.hide_keyboard()
    android.scroll_to(text)


def choose_file(android: Android, shown: str, wanted: str) -> None:
    """Pick another file under "Save to"; the dropdown is found by the file it shows."""
    reach(android, shown)
    android.tap_until(shown, wanted)
    android.tap(wanted, index=-1)
    android.wait_for_gone(shown)
    android.wait_for(wanted)


def wait_for_text_containing(android: Android, text: str) -> None:
    def containing(nodes: list[Node]) -> bool:
        return any(text in node.text or text in node.description for node in nodes)

    android.wait_until(containing, f"text containing {text!r}", timeout=60)


def assert_no_balances(android: Android) -> None:
    shown = android.screen()
    assert shown, "the screen could not be read"
    for figure in (WALLET, money(OPENING_BALANCE, CURRENCY)):
        assert not any(figure in node.text or figure in node.description for node in shown)


def test_entries_are_written_only_to_their_own_file(
    android: Android, opened_journal: Journal
) -> None:
    # The balance counts the files in the subfolder, which the include finds by pattern.
    android.wait_for(WALLET)
    before = files(opened_journal)

    fill_expense(android)
    # Before any choice: the file of the newest transaction.
    choose_file(android, LATEST_FILE, EARLIER_FILE)
    android.save()

    after = opened_journal.wait_for(lambda text: NEW in text, "the new expense", name=EARLIER_FILE)
    assert after.encode().startswith(before[EARLIER_FILE]), "existing lines were changed"
    assert changed(opened_journal, before) == {EARLIER_FILE}
    assert any(
        name.startswith("parts/backups/earlier-") and name.endswith("-committed.beancount")
        for name in android.list_files(opened_journal.folder)
    )
    android.wait_for(balance_after(AMOUNT))

    # An existing entry names its file and is saved there.
    before = files(opened_journal)
    android.tap_until(label("item_actions", name=BAKERY), label("crud_edit"))
    android.tap_until(label("crud_edit"), label("crud_save"))
    field = android.wait_for_field(TRANSACTION_DESCRIPTION_KEY)
    android.tap_node(field)
    android.wait_until(lambda _nodes: android.keyboard_shown(), "the on-screen keyboard")
    android.adb.shell("input", "keyevent", "KEYCODE_MOVE_END")
    android.type_text(SUFFIX)
    android.wait_until(
        lambda nodes: any(node.text == BAKERY + SUFFIX for node in nodes), "the edited text"
    )
    reach(android, label("entry_file", file=LATEST_FILE))
    android.save()

    opened_journal.wait_for(
        lambda text: BAKERY + SUFFIX in text, "the edited expense", name=LATEST_FILE
    )
    assert changed(opened_journal, before) == {LATEST_FILE}

    # Both files and the chosen destination are still there after a restart.
    android.restart()
    android.wait_for(balance_after(AMOUNT))
    android.wait_for(label("item_actions", name=NEW))
    android.wait_for(label("item_actions", name=BAKERY + SUFFIX))
    android.tap_until(label("add_transaction"), label("crud_save"))
    reach(android, EARLIER_FILE)
    android.cancel()


def test_a_refund_of_an_expense_in_another_file_needs_no_review_after_a_restart(
    android: Android, opened_journal: Journal
) -> None:
    before = files(opened_journal)

    android.tap_until(label("add_transaction"), label("crud_save"))
    android.tap("+")
    android.fill(TRANSACTION_DESCRIPTION_KEY, REFUND)
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    # Linking the expense fills the amount and the category; both pickers are under Advanced.
    reach(android, label("transaction_advanced"))
    android.tap_until(label("transaction_advanced"), label("kind_income"))
    android.tap_until(label("kind_income"), label("kind_reimbursement"))
    android.tap(label("kind_reimbursement"), index=-1)
    reach(android, label("incoming_no_reference"))
    expense = f"{format_date(today(), 'en')} · {BAKERY} · {money(BAKERY_AMOUNT, CURRENCY)}"
    android.tap_until(label("incoming_no_reference"), expense)
    android.tap(expense, index=-1)
    android.wait_for_gone(label("incoming_no_reference"))
    choose_file(android, LATEST_FILE, EARLIER_FILE)
    android.save()

    refunded = opened_journal.wait_for(lambda text: REFUND in text, "the refund", name=EARLIER_FILE)
    # The link is written on the expense, in its own file, and on the refund.
    assert changed(opened_journal, before) == {EARLIER_FILE, LATEST_FILE}
    (link,) = re.findall(r"\^\S+", opened_journal.text(LATEST_FILE))
    assert re.findall(r"\^\S+", refunded) == [link]

    after = files(opened_journal)
    android.restart()
    android.wait_for(balance_after(f"-{BAKERY_AMOUNT}"))
    android.wait_for(label("item_actions", name=REFUND))
    assert files(opened_journal) == after


def test_back_writes_and_remembers_nothing(android: Android, opened_journal: Journal) -> None:
    before = files(opened_journal)

    fill_expense(android)
    choose_file(android, LATEST_FILE, ACCOUNTS_FILE)
    # Back closes the open list of files first, the next one the form.
    android.tap_until(ACCOUNTS_FILE, LATEST_FILE)
    android.back()
    android.wait_for_gone(LATEST_FILE)
    android.wait_for(label("crud_save"))
    android.back()
    android.wait_for_gone(label("crud_save"))

    time.sleep(QUIET_SECONDS)
    assert files(opened_journal) == before
    android.tap_until(label("add_transaction"), label("crud_save"))
    reach(android, LATEST_FILE)
    android.cancel()


def test_changes_made_to_included_files_outside_the_app_are_read(
    android: Android, opened_journal: Journal
) -> None:
    android.wait_for(WALLET)
    raised = str(Decimal(OPENING_BALANCE) + 100)

    changed_file = earlier().replace(OPENING_BALANCE, raised)
    android.push_text(f"{opened_journal.folder}/{EARLIER_FILE}", changed_file)

    wait_for_text_containing(android, label("external_notice"))
    spent = Decimal(BAKERY_AMOUNT)
    android.wait_for(money(str(Decimal(raised) - spent), CURRENCY))

    android.push_text(f"{opened_journal.folder}/{ADDED_FILE}", latest())

    android.wait_for(money(str(Decimal(raised) - 2 * spent), CURRENCY), timeout=60)


class TestNamedFiles:
    """Includes that name each file, so that a missing one is an error."""

    @pytest.fixture
    def journal_text(self) -> str:
        return main_file(ACCOUNTS_FILE, EARLIER_FILE, LATEST_FILE)

    def test_a_deleted_file_is_named_and_no_balance_shows(
        self, android: Android, opened_journal: Journal
    ) -> None:
        android.wait_for(WALLET)

        android.adb.shell("rm", f"{opened_journal.folder}/{LATEST_FILE}")

        wait_for_text_containing(android, label("include_missing", name=LATEST_FILE))
        android.wait_for(label("refused_title"))
        assert_no_balances(android)

        android.push_text(f"{opened_journal.folder}/{LATEST_FILE}", latest())
        android.tap_until(label("reload"), WALLET, wait=30)

    def test_an_include_outside_the_chosen_folder_is_refused(
        self, android: Android, opened_journal: Journal
    ) -> None:
        """Android grants the chosen folder only, though the file is there, one level up."""
        outside = "../outside.beancount"
        android.wait_for(WALLET)
        android.push_text(f"{DOCUMENTS}/{TEST_FOLDER}/outside.beancount", latest())
        main = main_file(ACCOUNTS_FILE, EARLIER_FILE, outside)

        android.push_text(f"{opened_journal.folder}/{FILENAME}", main)

        wait_for_text_containing(android, label("include_outside", name=outside))
        android.wait_for(label("refused_title"))
        assert_no_balances(android)
        assert opened_journal.text() == main
        assert opened_journal.text(EARLIER_FILE) == earlier()
